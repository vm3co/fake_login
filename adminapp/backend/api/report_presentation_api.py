import anyio

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.background import BackgroundTask
from starlette.datastructures import UploadFile
from starlette.requests import Request as StarletteRequest

from backend.core.report_presentation_contract import DEFAULT_LIMITS, MissingConfirmation, MissingItem


async def report_user(request: Request):
    from backend.api.user_api import get_current_user
    from backend.repository.db_controller import db_controller
    from backend.repository.models import CustomerAcct
    from sqlalchemy import func, select

    user = await get_current_user(request)
    async def find_customer(parent, username):
        return await db_controller.execute_scalars(select(CustomerAcct).where(
            CustomerAcct.acct_uuid == parent,
            func.lower(CustomerAcct.customer_name) == username.lower(),
            CustomerAcct.is_active.is_(True)).limit(2))
    return await authenticated_report_owner(user, find_customer)


async def authenticated_report_owner(user, find_customer):
    from backend.core.report_presentation_contract import owner_from_authenticated_user
    try:
        owner_from_authenticated_user(user)
    except PermissionError:
        raise HTTPException(403, detail='report_presentation_forbidden') from None
    if user['user_type'] == 'customer':
        customers = await find_customer(user['acct_uuid'], user.get('username', ''))
        if len(customers) != 1 or customers[0].is_active is not True:
            raise HTTPException(403, detail='report_presentation_forbidden')
        user = {**user, 'acct_uuid': customers[0].customer_uuid}
        owner_from_authenticated_user(user)
    return user


class MissingInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    target: str = Field(max_length=100)
    reason: str = Field(max_length=64)


class ConfirmationInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    source_sha256: str = Field(min_length=64, max_length=64)
    parse_revision: str = Field(min_length=36, max_length=36)
    missing_items: list[MissingInput] = Field(max_length=1100)
    accepted: bool


class RenameInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    display_name: str = Field(min_length=1, max_length=200)


class OutputNameInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    output_filename: str = Field(min_length=1, max_length=200)


def report_error(error):
    code = str(error)
    if code in ('storage_unavailable', 'invalid_storage_id'):
        return HTTPException(404, detail='report_not_found')
    if isinstance(error, PermissionError):
        return HTTPException(403, detail='report_presentation_forbidden')
    if code == 'resource_limit':
        return HTTPException(413, detail=code)
    if code in ('pending_limit', 'storage_capacity'):
        return HTTPException(429, detail=code)
    if code in ('confirmation_expired', 'artifact_unavailable'):
        return HTTPException(410, detail=code)
    if code in ('unsupported_document', 'missing_confirmation_required', 'invalid_report_name', 'invalid_output_filename'):
        return HTTPException(422, detail=code)
    if code == 'report_not_accepting':
        return HTTPException(503, detail=code)
    return HTTPException(503, detail='report_temporarily_unavailable')


def get_router(authenticate=report_user):
    router = APIRouter(prefix='/report-presentations', tags=['report-presentations'])

    async def runtime(request: Request):
        value = getattr(request.app.state, 'report_runtime', None)
        if value is None:
            raise HTTPException(503, detail='report_feature_disabled')
        return value

    async def call(operation):
        try:
            return await operation
        except HTTPException:
            raise
        except Exception as error:
            raise report_error(error) from None

    @router.post('', status_code=202)
    async def upload(request: Request, user=Depends(authenticate), service=Depends(runtime)):
        from backend.core.report_docx_parser import validate_docx_filename
        maximum = DEFAULT_LIMITS.upload_bytes + 1024**2
        if request.headers.get('content-length'):
            try:
                if int(request.headers['content-length']) > maximum:
                    raise HTTPException(413, detail='resource_limit')
            except ValueError:
                raise HTTPException(400, detail='invalid_upload') from None
        data = bytearray()
        async for chunk in request.stream():
            if len(data) + len(chunk) > maximum:
                raise HTTPException(413, detail='resource_limit')
            data.extend(chunk)
        sent = False

        async def receive():
            nonlocal sent
            if not sent:
                sent = True
                return {'type': 'http.request', 'body': bytes(data), 'more_body': False}
            return {'type': 'http.request', 'body': b'', 'more_body': False}

        replay = StarletteRequest(request.scope, receive)
        try:
            async with replay.form(max_files=1, max_fields=0, max_part_size=maximum) as form:
                fields = form.multi_items()
                if len(fields) != 1 or fields[0][0] != 'file' or not isinstance(fields[0][1], UploadFile):
                    raise HTTPException(422, detail='invalid_upload')
                file = fields[0][1]
                validate_docx_filename(file.filename)
                content = await file.read(DEFAULT_LIMITS.upload_bytes + 1)
                if not content:
                    raise HTTPException(422, detail='invalid_upload')
                if len(content) > DEFAULT_LIMITS.upload_bytes:
                    raise HTTPException(413, detail='resource_limit')
                job_id = await call(service.queue.submit(user, content, filename=file.filename))
        except HTTPException:
            raise
        except ValueError as error:
            raise report_error(error) from None
        service.wake()
        return {'job_id': job_id, 'status': 'queued'}

    @router.get('/{job_id}')
    async def status(job_id: str, user=Depends(authenticate), service=Depends(runtime)):
        result = await call(service.queue.status(user, job_id))
        result['pdf_enabled'] = getattr(service, 'pdf', None) is not None
        return result

    @router.patch('/{job_id}')
    async def rename(job_id: str, body: RenameInput, user=Depends(authenticate), service=Depends(runtime)):
        return await call(service.queue.rename(user, job_id, body.display_name))

    @router.patch('/{job_id}/output-name')
    async def rename_output(job_id: str, body: OutputNameInput, user=Depends(authenticate), service=Depends(runtime)):
        return await call(service.queue.rename_output(user, job_id, body.output_filename))

    @router.post('/{job_id}/confirm')
    async def confirm(job_id: str, body: ConfirmationInput, user=Depends(authenticate), service=Depends(runtime)):
        if not body.accepted:
            return {'status': await call(service.queue.cancel(user, job_id))}
        confirmation = MissingConfirmation(body.source_sha256, body.parse_revision,
            tuple(MissingItem(item.target, item.reason) for item in body.missing_items), True)
        accepted = await call(service.queue.confirm(user, job_id, confirmation))
        service.wake()
        return {'accepted': accepted, 'job_id': job_id}

    @router.post('/{job_id}/cancel')
    async def cancel(job_id: str, user=Depends(authenticate), service=Depends(runtime)):
        result = await call(service.queue.cancel(user, job_id))
        service.wake()
        return {'status': result}

    @router.get('/{job_id}/download')
    async def download(job_id: str, user=Depends(authenticate), service=Depends(runtime)):
        return await stream_download(job_id, user, service)

    @router.get('/{job_id}/source')
    async def download_source(job_id: str, user=Depends(authenticate), service=Depends(runtime)):
        return await stream_download(job_id, user, service, source=True)

    @router.get('/{job_id}/pdf/{kind}')
    async def download_pdf(job_id: str, kind: str, user=Depends(authenticate), service=Depends(runtime)):
        return await stream_download(job_id, user, service, pdf=kind)

    @router.post('/{job_id}/pdf/{kind}/retry')
    async def retry_pdf(job_id: str, kind: str, user=Depends(authenticate), service=Depends(runtime)):
        if getattr(service, 'pdf', None) is None:
            raise HTTPException(503, detail='report_pdf_disabled')
        return await call(service.queue.retry_pdf(user, job_id, kind))

    async def stream_download(job_id, user, service, source=False, pdf=None):
        identifier = await call(service.queue.identifier(user, job_id))
        context = service.store.download(user, identifier, pdf=pdf) if pdf is not None else service.store.download(user, identifier, source=True) if source else service.store.download(user, identifier)
        lease = await call(context.__aenter__())
        closed = False

        async def close():
            nonlocal closed
            if not closed:
                closed = True
                with anyio.CancelScope(shield=True):
                    await context.__aexit__(None, None, None)

        async def content():
            try:
                while True:
                    with anyio.CancelScope(shield=True):
                        chunk = await lease.read()
                    if not chunk:
                        break
                    yield chunk
            finally:
                await close()

        return StreamingResponse(content(), media_type=lease.content_type,
            headers={'Content-Disposition': lease.content_disposition, 'Content-Length': str(lease.size),
                     'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff'},
            background=BackgroundTask(close))

    return router