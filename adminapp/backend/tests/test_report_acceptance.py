from datetime import timedelta
import os
import unittest
from unittest.mock import patch

import httpx
from fastapi import FastAPI
from sqlalchemy import insert, text, update

from backend.api.report_presentation_api import get_router
from backend.core.report_presentation_generator import generate_presentation
from backend.core.report_runtime_contract import ReportRuntimeConfig
from backend.services.report_runtime import ReportRuntime
from backend.tests import test_report_runtime_postgres as runtime_tests
from backend.tests.test_report_presentation_generator import synthetic_report


@unittest.skipUnless(runtime_tests.TEST_URL, 'requires isolated dpt_storage_test PostgreSQL')
class ReportAcceptanceTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = runtime_tests.RuntimePostgresTests.asyncSetUp
    asyncTearDown = runtime_tests.RuntimePostgresTests.asyncTearDown

    @classmethod
    def setUpClass(cls):
        runtime_tests.RuntimePostgresTests.setUpClass.__func__(cls)

    async def test_real_login_jwt_owner_isolation_and_revocation(self):
        from backend.api import user_api
        from backend.core import security
        from backend.repository import db_controller
        from backend.repository.models import Acct, User, CustomerAcct, SystemConfig, LoginLog
        from backend.services.db_user import DBUser

        async with self.engine.begin() as connection:
            for model in (Acct, User, CustomerAcct, SystemConfig, LoginLog):
                await connection.run_sync(model.__table__.create)
        password = 'synthetic-report-password'
        password_hash = security.hash_password(password)
        async with self.sessions.begin() as session:
            await session.execute(insert(Acct).values(acct_uuid='internal', acct_id='internal@example.invalid',
                acct_full_name='Synthetic Internal', acct_email='internal@example.invalid', is_active=True,
                admin_role=False, orgs=[]))
            await session.execute(insert(User).values(acct_uuid='internal', username='internal@example.invalid',
                                                     password_hash=password_hash))
            for identifier in ('customer-a', 'customer-b'):
                await session.execute(insert(CustomerAcct).values(customer_uuid=identifier,
                    customer_name=identifier, customer_full_name=identifier, acct_uuid='shared-parent',
                    password_hash=password_hash, is_active=True, sendtasks=[]))
        service = ReportRuntime(self.store, ReportRuntimeConfig())
        app = FastAPI()
        app.state.report_runtime = service
        app.include_router(user_api.get_router(DBUser()), prefix='/api')
        app.include_router(get_router(), prefix='/api')
        with patch.object(db_controller, 'async_session', self.sessions), \
                patch.object(user_api, 'ADMIN_EMAIL', 'admin@example.invalid'), \
                patch.object(user_api, 'ADMIN_PASSWORD', password), \
                patch.object(user_api, 'PLATFORM_ADMIN_EMAIL', 'platform@example.invalid'), \
                patch.object(user_api, 'PLATFORM_ADMIN_PASSWORD', password), \
                patch.object(user_api, 'SECRET_KEY', 'isolated-report-acceptance-key'), \
                patch.object(security, 'SECRET_KEY', 'isolated-report-acceptance-key'):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
                tokens = {}
                for username in ('customer-a', 'customer-b', 'internal@example.invalid', 'admin@example.invalid', 'platform@example.invalid'):
                    response = await client.post('/api/auth/login', json={'username': username, 'password': password})
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.json()['status'], 'success')
                    tokens[username] = {'Authorization': 'Bearer ' + response.json()['accessToken']}
                owner = tokens['customer-a']
                response = await client.post('/api/report-presentations', headers=owner,
                                            files={'file': ('report.docx', b'queued synthetic source')})
                self.assertEqual(response.status_code, 202)
                job = response.json()['job_id']
                self.assertEqual((await client.get('/api/report-presentations/' + job, headers=owner)).status_code, 200)
                for username in ('customer-b', 'internal@example.invalid', 'admin@example.invalid'):
                    for suffix in ('', '/download'):
                        self.assertEqual((await client.get('/api/report-presentations/' + job + suffix,
                                                          headers=tokens[username])).status_code, 404)
                self.assertEqual((await client.get('/api/report-presentations/' + job,
                                                  headers=tokens['platform@example.invalid'])).status_code, 403)
                for username in ('internal@example.invalid', 'admin@example.invalid'):
                    response = await client.post('/api/report-presentations', headers=tokens[username],
                                                files={'file': ('report.docx', b'queued synthetic source')})
                    self.assertEqual(response.status_code, 202)
                async with self.sessions.begin() as session:
                    await session.execute(update(CustomerAcct).where(CustomerAcct.customer_uuid == 'customer-a').values(is_active=False))
                    await session.execute(update(Acct).where(Acct.acct_uuid == 'internal').values(is_active=False))
                for headers in (owner, tokens['internal@example.invalid']):
                    self.assertEqual((await client.get('/api/report-presentations/' + job, headers=headers)).status_code, 403)
                for token in ('invalid', security.create_access_token({'acct_uuid': 'admin', 'username': 'admin@example.invalid',
                        'user_type': 'admin'}, expires_delta=timedelta(seconds=-1))):
                    self.assertEqual((await client.get('/api/report-presentations/' + job,
                        headers={'Authorization': 'Bearer ' + token})).status_code, 401)
                self.assertEqual((await client.get('/api/report-presentations/' + job)).status_code, 401)
        async with self.sessions() as session:
            self.assertEqual(await session.scalar(text('SELECT count(*) FROM login_logs')), 5)