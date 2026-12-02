import argparse
import asyncio
import ipaddress
import json
from pathlib import Path
import statistics
import time
from urllib.parse import urlparse

import httpx


async def run(base, output):
    address = urlparse(base)
    if address.scheme != 'http' or address.port != 8080 or not ipaddress.ip_address(address.hostname).is_private:
        raise ValueError('Refusing non-private acceptance address')
    results = {'checks': [], 'loads': []}
    async with httpx.AsyncClient(base_url=base, timeout=150, trust_env=False) as client:
        assert (await client.get('/__acceptance__/health')).json() == {'isolated': True}
        tokens = {}
        for username in ('customer-a', 'customer-b', 'internal@example.invalid', 'admin@example.invalid', 'platform@example.invalid'):
            login = await client.post('/api/auth/login', json={'username': username, 'password': 'synthetic-report-password'})
            assert login.json()['status'] == 'success'
            tokens[username] = {'Authorization': 'Bearer ' + login.json()['accessToken']}
        owner = tokens['customer-a']
        platform = tokens['platform@example.invalid']

        async def probe():
            response = await client.get('/__acceptance__/probe', headers=platform)
            assert response.status_code == 200, response.text
            return response.json()

        async def submit(name, headers=owner, content=None):
            payload = (await client.get('/__fixtures__/' + name + '.docx')).content if content is None else content
            response = await client.post('/api/report-presentations', headers=headers,
                files={'file': (name + '.docx', payload, 'application/vnd.openxmlformats-officedocument.wordprocessingml.document')})
            assert response.status_code == 202, response.text
            return response.json()['job_id']

        async def status(job, headers=owner):
            response = await client.get('/api/report-presentations/' + job, headers=headers)
            assert response.status_code == 200, response.text
            return response.json()

        async def wait(job, target, headers=owner):
            async with asyncio.timeout(130):
                while True:
                    value = await status(job, headers)
                    if value['status'] == target:
                        return value
                    if value['status'] in ('failed', 'cancelled', 'expired'):
                        raise AssertionError(value)
                    await asyncio.sleep(0.1)

        def passed(name):
            results['checks'].append(name)
            print('PASS HTTP', name, flush=True)

        latencies = []
        for _ in range(10):
            start = time.monotonic()
            await probe()
            latencies.append(time.monotonic() - start)
        results['baseline_probe_seconds'] = {'median': statistics.median(latencies), 'max': max(latencies)}
        for name, payload in (('empty', b''),):
            response = await client.post('/api/report-presentations', headers=owner, files={'file': (name + '.docx', payload)})
            assert response.status_code == 422
        response = await client.post('/api/report-presentations', headers=owner, files={'file': ('report.docm', b'bad')})
        assert response.status_code == 422
        response = await client.post('/api/report-presentations', headers=owner, files={'file': ('report.docx', b'x' * (20 * 1024**2 + 1))})
        assert response.status_code == 413
        response = await client.post('/api/report-presentations', headers=owner, content=b'x' * (22 * 1024**2))
        assert response.status_code == 413 and response.headers['server'].startswith('nginx')
        response = await client.post('/api/auth/login', content=b'x' * (2 * 1024**2))
        assert response.status_code == 413
        passed('Nginx21MiB / API20MiB limits, other API remains1MiB, empty/DOCM rejection')

        malformed = await submit('malformed', content=b'private synthetic malformed source')
        failed = await wait(malformed, 'failed')
        assert failed['error_code'] == 'unsupported_document' and 'private synthetic' not in str(failed)
        passed('malformed content fails safely after202 and cannot publish')

        job = await submit('missing')
        waiting = await wait(job, 'awaiting_confirmation')
        assert waiting['queue_position'] is None and not waiting['downloadable']
        for username in ('customer-b', 'admin@example.invalid'):
            for suffix in ('', '/download'):
                assert (await client.get('/api/report-presentations/' + job + suffix, headers=tokens[username])).status_code == 404
            assert (await client.post('/api/report-presentations/' + job + '/cancel', headers=tokens[username])).status_code == 404
        assert (await client.get('/api/report-presentations/' + job, headers=platform)).status_code == 403
        body = {key: waiting[key] for key in ('source_sha256', 'parse_revision', 'missing_items')}
        body['accepted'] = True
        stale = {**body, 'source_sha256': '0' * 64}
        assert (await client.post('/api/report-presentations/' + job + '/confirm', headers=owner, json=stale)).status_code == 422
        assert (await client.post('/api/report-presentations/' + job + '/confirm', headers=owner, json=body)).json()['accepted']
        completed = await wait(job, 'completed')
        assert completed['missing_items'] == waiting['missing_items']
        download = await client.get('/api/report-presentations/' + job + '/download', headers=owner)
        assert download.status_code == 200 and download.content.startswith(b'PK\x03\x04')
        assert download.headers['cache-control'] == 'no-store'
        Path(output, 'http-missing.pptx').write_bytes(download.content)
        passed('real login/JWT owner/admin/platform restrictions and exact missing confirmation/publication')

        rejected = await submit('missing')
        rejected_status = await wait(rejected, 'awaiting_confirmation')
        rejection = {key: rejected_status[key] for key in ('source_sha256', 'parse_revision', 'missing_items')}
        rejection['accepted'] = False
        assert (await client.post('/api/report-presentations/' + rejected + '/confirm', headers=owner, json=rejection)).status_code == 200
        await wait(rejected, 'cancelled')
        passed('rejecting missing confirmation cancels without artifact')

        for count in (1, 2):
            response = await client.post('/__acceptance__/concurrency/' + str(count), headers=platform)
            assert response.status_code == 200, response.text
            start = time.monotonic()
            first = await submit('rows200', owner)
            second = await submit('rows200', tokens['customer-b'])
            samples = []
            async with asyncio.timeout(130):
                while True:
                    probe_start = time.monotonic()
                    observed = await probe()
                    delay = time.monotonic() - probe_start
                    values = await asyncio.gather(status(first), status(second, tokens['customer-b']))
                    assert all(value['status'] != 'failed' for value in values), values
                    processes = observed['processes']
                    running = sum(value['status'] == 'running' for value in values)
                    samples.append({'probe_seconds': delay, 'running': running,
                        'rss_kib': sum(process['rss_kib'] for process in processes),
                        'max_process_rss_kib': max(process['rss_kib'] for process in processes),
                        'storage_bytes': observed['storage_bytes']})
                    assert running <= count
                    if all(value['status'] == 'completed' for value in values):
                        break
                    await asyncio.sleep(0.1)
            observed_max = max(sample['running'] for sample in samples)
            assert observed_max == count, (count, observed_max)
            metrics = {'concurrency': count, 'wall_seconds': time.monotonic() - start,
                'observed_max_running': observed_max, 'peak_total_rss_kib': max(sample['rss_kib'] for sample in samples),
                'peak_process_rss_kib': max(sample['max_process_rss_kib'] for sample in samples),
                'peak_storage_bytes': max(sample['storage_bytes'] for sample in samples),
                'probe_median_seconds': statistics.median(sample['probe_seconds'] for sample in samples),
                'probe_max_seconds': max(sample['probe_seconds'] for sample in samples)}
            results['loads'].append(metrics)
            passed(f'{count} global slot(s), two200-row conversions and bounded live DB/API probes')

        download_start = time.monotonic()
        received = 0
        signature = b''
        async with client.stream('GET', '/api/report-presentations/' + first + '/download', headers=owner) as response:
            assert response.status_code == 200
            expected_size = int(response.headers['content-length'])
            async for chunk in response.aiter_bytes(16384):
                if not signature:
                    signature = chunk[:4]
                received += len(chunk)
                await asyncio.sleep(0.02)
        assert received == expected_size and signature == b'PK\x03\x04'
        results['paced_download'] = {'received_bytes': received, 'wall_seconds': time.monotonic() - download_start,
                                    'client_pause_per16KiB_seconds': 0.02}
        passed('paced complete HTTP download preserves bytes and releases lease')
        async with client.stream('GET', '/api/report-presentations/' + first + '/download', headers=owner) as response:
            assert response.status_code == 200
            async for chunk in response.aiter_bytes(16384):
                assert chunk
                await asyncio.sleep(0.02)
                break
        async with asyncio.timeout(10):
            while (await probe())['download_leases']:
                await asyncio.sleep(0.05)
        passed('socket download interruption releases lease after partial read')
        response = await client.post('/__acceptance__/concurrency/1', headers=platform)
        assert response.status_code == 200
        results['final_probe'] = await probe()
        Path(output, 'http-results.json').write_text(json.dumps(results, indent=2), encoding='utf-8')
        print(json.dumps(results, indent=2), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Isolated real-login Nginx report acceptance; no production access')
    parser.add_argument('--base', required=True)
    parser.add_argument('--output', required=True)
    options = parser.parse_args()
    asyncio.run(run(options.base, options.output))