import argparse
import asyncio
import hashlib
import json
from pathlib import Path
import subprocess
import time

import httpx


APP = 'dpt011-app'
DATABASE = 'dpt_release_test'
VOLUME = 'dpt011-report-files'
IMAGE = 'fake-login-dpt011-admin:validation'


def docker(*arguments):
    return subprocess.check_output(['docker', *arguments], text=True).strip()


def inspect_app():
    value = json.loads(docker('inspect', APP))[0]
    assert set(value['NetworkSettings']['Networks']) == {'dpt011-tests'}
    assert value['HostConfig']['ReadonlyRootfs'] and value['Config']['User'] == 'appuser'
    assert not any(mount['Type'] == 'bind' for mount in value['Mounts'])
    assert [(mount['Name'], mount['Destination']) for mount in value['Mounts'] if mount['Type'] == 'volume'] == [
        (VOLUME, '/var/lib/report-presentations')]
    return value


def cli(*arguments, success=True):
    result = subprocess.run(['docker', 'exec', APP, 'python', '-m', 'backend.scripts.report_storage_admin',
                             *arguments, '--confirm-database', DATABASE], capture_output=True, text=True)
    if success:
        assert result.returncode == 0, result.stderr
    else:
        assert result.returncode != 0
    return result.stdout.strip()


def recreate(enabled):
    value = inspect_app()
    subprocess.run(['docker', 'stop', '--timeout', '20', APP], check=True, stdout=subprocess.DEVNULL)
    logs = subprocess.check_output(['docker', 'logs', APP], stderr=subprocess.STDOUT, text=True)
    assert 'Application shutdown complete.' in logs
    subprocess.run(['docker', 'rm', APP], check=True, stdout=subprocess.DEVNULL)
    environment = dict(entry.split('=', 1) for entry in value['Config']['Env'])
    environment['REPORT_PRESENTATION_ENABLED'] = 'true' if enabled else 'false'
    command = ['docker', 'run', '-d', '--name', APP, '--network', 'dpt011-tests', '--network-alias', 'admin-app',
               '--read-only', '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges',
               '--memory', '2g', '--cpus', '2', '--pids-limit', '128']
    for destination, options in value['HostConfig']['Tmpfs'].items():
        command.extend(['--tmpfs', destination + ':' + options])
    command.extend(['--mount', 'type=volume,src=' + VOLUME + ',dst=/var/lib/report-presentations'])
    for key in environment:
        command.extend(['--env', key])
    command.append(IMAGE)
    subprocess.run(command, env=environment, check=True, stdout=subprocess.DEVNULL)


def sql(statement):
    return docker('exec', 'dpt011-postgres', 'psql', '-U', 'dpt', '-d', DATABASE, '-Atc', statement)


async def main(options):
    inspect_app()
    nginx = json.loads(docker('inspect', 'dpt011-nginx'))[0]
    assert set(nginx['NetworkSettings']['Networks']) == {'dpt011-tests'}
    base = 'http://' + nginx['NetworkSettings']['Networks']['dpt011-tests']['IPAddress']
    source = Path(options.source)
    normal = source.joinpath('normal.docx').read_bytes()
    missing = source.joinpath('missing.docx').read_bytes()
    large = source.joinpath('rows200.docx').read_bytes()
    result = {'checks': [], 'rebuilds': [], 'cycles': []}

    def passed(message):
        result['checks'].append(message)
        print('PASS RELEASE', message, flush=True)

    async with httpx.AsyncClient(base_url=base, headers={'Host': 'localhost'}, trust_env=False, timeout=150) as client:
        async def login():
            async with asyncio.timeout(40):
                while True:
                    try:
                        response = await client.post('/api/auth/login', json={'username': 'customer-a', 'password': 'synthetic-release-password'})
                        if response.status_code == 200 and response.json().get('status') == 'success':
                            return {'Authorization': 'Bearer ' + response.json()['accessToken']}
                    except httpx.TransportError:
                        pass
                    await asyncio.sleep(0.2)

        owner = await login()

        async def status(job):
            response = await client.get('/api/report-presentations/' + job, headers=owner)
            assert response.status_code == 200, response.text
            return response.json()

        async def submit(content):
            response = await client.post('/api/report-presentations', headers=owner, files={'file': ('synthetic.docx', content)})
            assert response.status_code == 202, response.text
            return response.json()['job_id']

        async def wait(job, expected):
            async with asyncio.timeout(130):
                while True:
                    value = await status(job)
                    if value['status'] == expected:
                        return value
                    assert value['status'] not in ('failed', 'cancelled', 'expired'), value
                    await asyncio.sleep(0.15)

        async def download(job):
            response = await client.get('/api/report-presentations/' + job + '/download', headers=owner)
            assert response.status_code == 200 and response.content.startswith(b'PK\x03\x04'), response.text[:100]
            return hashlib.sha256(response.content).hexdigest()

        assert sql('SELECT count(*) FROM job_runs') == '0'
        assert (await client.get('/')).status_code == 200
        for path in ('/backend/resources/report_presentation/v1/template.pptx', '/backend/resources/report_presentation/v2/template.pptx',
                     '/var/lib/report-presentations/source.docx'):
            response = await client.get(path)
            assert not response.content.startswith(b'PK\x03\x04')
        passed('image-contained frontend/main lifespan/login and private-file static isolation')
        assert json.loads(cli('status'))['mode'] == 'active'
        first = await submit(large)
        second = await submit(missing)
        cli('set-mode', '--mode', 'drain', '--apply')
        response = await client.post('/api/report-presentations', headers=owner, files={'file': ('synthetic.docx', normal)})
        assert response.status_code == 503 and response.json()['detail'] == 'report_not_accepting'
        ready = await wait(first, 'completed')
        waiting = await wait(second, 'awaiting_confirmation')
        confirmation = {key: waiting[key] for key in ('source_sha256', 'parse_revision', 'missing_items')}
        confirmation['accepted'] = True
        response = await client.post('/api/report-presentations/' + second + '/confirm', headers=owner, json=confirmation)
        assert response.status_code == 503
        assert (await status(second))['confirmation_expires_at'] == waiting['confirmation_expires_at']
        cli('set-mode', '--mode', 'readonly', '--apply')
        digest = await download(first)
        assert (await status(first))['service_mode'] == 'readonly'
        passed('drain rejects upload/confirmation, finishes accepted jobs, retains waiting deadline and readonly download')

        before = inspect_app()['Id']
        recreate(True)
        owner = await login()
        assert inspect_app()['Id'] != before
        assert await download(first) == digest
        assert (await status(second))['status'] == 'awaiting_confirmation'
        assert (await status(second))['confirmation_expires_at'] == waiting['confirmation_expires_at']
        permissions = docker('exec', APP, 'python', '-c', "from pathlib import Path;import os;root=Path('/var/lib/report-presentations');assert root.stat().st_uid==os.geteuid() and root.stat().st_mode&0o777==0o700;print('owner0700')")
        result['rebuilds'].append({'mode': 'readonly', 'download_sha256': digest, 'permissions': permissions})
        passed('container replacement retains named-volume bytes, owner0700, metadata, mode and waiting confirmation')

        recreate(False)
        owner = await login()
        response = await client.get('/api/report-presentations/' + first, headers=owner)
        assert response.status_code == 503 and response.json()['detail'] == 'report_feature_disabled'
        assert (await client.get('/api/auth/profile', headers=owner)).status_code == 200
        assert json.loads(cli('status'))['mode'] == 'readonly'
        cli('reconcile', '--apply')
        passed('enabled=false closes report API/runtime only; login/profile and explicit reconciliation remain available')
        recreate(True)
        owner = await login()
        assert await download(first) == digest
        cli('set-mode', '--mode', 'active', '--apply')
        response = await client.post('/api/report-presentations/' + second + '/confirm', headers=owner, json=confirmation)
        assert response.status_code == 200
        await wait(second, 'completed')
        await download(second)
        passed('resume restores owner download and explicitly accepted waiting job without extending confirmation')

        for index in range(8):
            start = time.monotonic()
            job = await submit(normal)
            await wait(job, 'completed')
            await download(job)
            memory = docker('exec', APP, 'python', '-c', "from pathlib import Path;print(next(line.split()[1] for line in Path('/proc/1/status').read_text().splitlines() if line.startswith('VmRSS:')))")
            result['cycles'].append({'cycle': index + 1, 'wall_seconds': time.monotonic() - start, 'rss_kib': int(memory)})
        assert sql('SELECT count(*) FROM report_download_leases') == '0'
        assert sql('SELECT count(*) FROM job_runs') == '0'
        passed('eight repeated real report cycles release download leases and never enqueue business jobs')

        cli('set-mode', '--mode', 'drain', '--apply')
        cli('set-mode', '--mode', 'readonly', '--apply')
        result['final_status'] = json.loads(cli('status'))
        result['image_id'] = inspect_app()['Image']
        result['volume'] = VOLUME
        Path(options.output).write_text(json.dumps(result, indent=2), encoding='utf-8')
        print(json.dumps(result, indent=2), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='DPT-011 isolated named-volume deployment rehearsal only')
    parser.add_argument('--source', required=True)
    parser.add_argument('--output', required=True)
    asyncio.run(main(parser.parse_args()))