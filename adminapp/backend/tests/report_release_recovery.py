import argparse
import asyncio
import hashlib
import json
from pathlib import Path
import subprocess
import time

import httpx


def docker(*arguments):
    return subprocess.check_output(['docker', *arguments], text=True).strip()


async def main(output):
    row = json.loads(docker('inspect', 'dpt011-app'))[0]
    assert set(row['NetworkSettings']['Networks']) == {'dpt011-tests'}
    assert not any(mount['Type'] == 'bind' for mount in row['Mounts'])
    previous = subprocess.check_output(['git', 'show', '56f5b36:adminapp/backend/services/report_queue.py'], text=True)
    probe = '''import asyncio,os
from sqlalchemy.ext.asyncio import async_sessionmaker,create_async_engine
from backend.services.report_storage import ReportStorage
from backend.services.report_private_files import StorageError
namespace={}
exec(SOURCE,namespace)
async def main():
 engine=create_async_engine(os.environ['REPORT_STORAGE_DATABASE_URL'])
 store=ReportStorage(async_sessionmaker(engine,expire_on_commit=False),'/var/lib/report-presentations')
 try:
  try: await namespace['ReportQueue'](store).initialize()
  except StorageError as error: assert str(error)=='runtime_configuration_mismatch'
  else: raise AssertionError('Old worker accepted upgraded schema')
 finally: store.close();await engine.dispose()
 print('PASS previous DPT010 worker refuses upgraded schema; no downgrade/drop')
asyncio.run(main())
'''.replace('SOURCE', repr(previous))
    subprocess.run(['docker', 'exec', '-i', 'dpt011-app', 'python', '-'], input=probe, text=True, check=True)
    nginx = json.loads(docker('inspect', 'dpt011-nginx'))[0]
    base = 'http://' + nginx['NetworkSettings']['Networks']['dpt011-tests']['IPAddress']
    status = json.loads(docker('exec', 'dpt011-app', 'python', '-m', 'backend.scripts.report_storage_admin',
                               'status', '--confirm-database', 'dpt_release_test'))
    assert status['mode'] == 'readonly'
    selected = docker('exec', 'dpt011-postgres', 'psql', '-U', 'dpt', '-d', 'dpt_release_test', '-Atc',
                      "SELECT j.job_id||'|'||f.storage_id FROM report_jobs j JOIN report_files f USING(storage_id) "
                      "WHERE f.state='ready' AND f.owner_type='customer' AND f.owner_id='customer-a' ORDER BY j.created_at LIMIT 1")
    job, storage = selected.split('|')
    async with httpx.AsyncClient(base_url=base, headers={'Host': 'localhost'}, trust_env=False, timeout=15) as client:
        login = await client.post('/api/auth/login', json={'username': 'customer-a', 'password': 'synthetic-release-password'})
        assert login.json()['status'] == 'success'
        headers = {'Authorization': 'Bearer ' + login.json()['accessToken']}
        docker('exec', 'dpt011-postgres', 'psql', '-U', 'dpt', '-d', 'dpt_release_test', '-c',
               f"UPDATE report_files SET expires_at=clock_timestamp()-interval '1 second' WHERE storage_id='{storage}'")
        response = await client.get('/api/report-presentations/' + job + '/download', headers=headers)
        assert response.status_code == 410
        start = time.monotonic()
        async with asyncio.timeout(315):
            while True:
                value = docker('exec', 'dpt011-postgres', 'psql', '-U', 'dpt', '-d', 'dpt_release_test', '-Atc',
                               f"SELECT state FROM report_files WHERE storage_id='{storage}'")
                if value == 'expired':
                    break
                await asyncio.sleep(1)
        elapsed = time.monotonic() - start
        check = docker('exec', 'dpt011-app', 'python', '-c',
                       f"from pathlib import Path;assert not Path('/var/lib/report-presentations/{storage}').exists();print('removed')")
        assert check == 'removed'
        result = {'previous_worker': 'runtime_configuration_mismatch',
                  'previous_worker_source_sha256': hashlib.sha256(previous.encode()).hexdigest(),
                  'readonly_cleanup': 'expired and removed by unchanged runtime interval',
                  'cleanup_interval_seconds': 300, 'observed_wait_seconds': elapsed,
                  'expired_new_download_status': response.status_code}
        Path(output).write_text(json.dumps(result, indent=2), encoding='utf-8')
        print('PASS REAL READONLY PERIODIC CLEANUP', json.dumps(result), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='DPT011-only previous-worker rejection and real periodic cleanup')
    parser.add_argument('--output', required=True)
    asyncio.run(main(parser.parse_args().output))