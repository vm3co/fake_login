import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import resource
import signal
import stat
import subprocess
import tempfile
import time
from uuid import UUID


MAX_INPUT = 200 * 1024**2
MAX_OUTPUT = 50 * 1024**2
RENDER_SECONDS = 180
RENDER_VERSION = 'libreoffice-pdf-v1'


def read_file(directory, name, maximum):
    descriptor = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    with os.fdopen(descriptor, 'rb') as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > maximum
            or info.st_uid != os.geteuid() or info.st_mode & 0o077):
            raise ValueError('unsafe_exchange_file')
        return stream.read(maximum + 1)


def atomic_file(directory, name, content):
    temporary = name + '.part'
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory)
    with os.fdopen(descriptor, 'wb') as stream:
        stream.write(content)
        stream.flush()
        os.fsync(stream.fileno())
    os.rename(temporary, name, src_dir_fd=directory, dst_dir_fd=directory)
    os.fsync(directory)


def limits():
    resource.setrlimit(resource.RLIMIT_CPU, (120, 120))
    resource.setrlimit(resource.RLIMIT_FSIZE, (MAX_OUTPUT, MAX_OUTPUT))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))


def convert(content, kind, cancelled):
    with tempfile.TemporaryDirectory(prefix='office-render-') as temporary:
        root = Path(temporary)
        source = root / ('input.' + kind)
        source.write_bytes(content)
        profile = root / 'profile'
        profile.mkdir(mode=0o700)
        profile.joinpath('registrymodifications.xcu').write_text(
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<oor:items xmlns:oor="http://openoffice.org/2001/registry">'
            '<item oor:path="/org.openoffice.Office.Common/Security/Scripting">'
            '<prop oor:name="MacroSecurityLevel" oor:op="fuse"><value>3</value></prop></item>'
            '<item oor:path="/org.openoffice.Office.Common/Save/Document">'
            '<prop oor:name="UpdateDocMode" oor:op="fuse"><value>0</value></prop></item>'
            '</oor:items>', encoding='utf-8')
        export = 'writer_pdf_Export' if kind == 'docx' else 'impress_pdf_Export'
        process = subprocess.Popen(
            ['libreoffice', '-env:UserInstallation=' + profile.as_uri(), '--headless', '--nologo',
             '--nodefault', '--norestore', '--convert-to', 'pdf:' + export, '--outdir', str(root), str(source)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
            env={'PATH': '/usr/local/bin:/usr/bin:/bin', 'HOME': temporary, 'LANG': 'C.UTF-8'}, preexec_fn=limits)
        started = time.monotonic()
        try:
            while process.poll() is None:
                if cancelled():
                    raise ValueError('pdf_cancelled')
                if time.monotonic() - started > RENDER_SECONDS:
                    raise ValueError('pdf_timeout')
                time.sleep(0.1)
            if process.returncode:
                raise ValueError('pdf_conversion_failed')
        finally:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()
        result = root / 'input.pdf'
        if not result.is_file() or not 8 <= result.stat().st_size <= MAX_OUTPUT:
            raise ValueError('pdf_output_limit')
        return result.read_bytes()


def process_request(root, identifier, stopping=lambda: False):
    if str(UUID(identifier)) != identifier:
        return
    directory = os.open(identifier, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=root)
    lock = None
    try:
        info = os.fstat(directory)
        if info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise ValueError('unsafe_exchange_file')
        lock = os.open('.lease.lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600, dir_fd=directory)
        info = os.fstat(lock)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise ValueError('unsafe_exchange_file')
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if 'request.json' not in os.listdir(directory) or 'result.json' in os.listdir(directory):
            return
        for filename in ('result.pdf.part', 'result.json.part', 'result.pdf'):
            try:
                os.unlink(filename, dir_fd=directory)
            except FileNotFoundError:
                pass
        result = {'state': 'failed', 'code': 'pdf_conversion_failed'}
        try:
            request = json.loads(read_file(directory, 'request.json', 4096))
            if request['kind'] not in ('docx', 'pptx') or set(request) != {'kind', 'sha256', 'size'}:
                raise ValueError('invalid_pdf_request')
            content = read_file(directory, 'input.' + request['kind'], MAX_INPUT)
            if len(content) != request['size'] or hashlib.sha256(content).hexdigest() != request['sha256']:
                raise ValueError('pdf_source_integrity')
            pdf = convert(content, request['kind'], lambda: stopping() or 'cancel' in os.listdir(directory))
            if not pdf.startswith(b'%PDF-') or b'%%EOF' not in pdf[-1024:]:
                raise ValueError('invalid_pdf')
            atomic_file(directory, 'result.pdf', pdf)
            result = {'state': 'ready', 'size': len(pdf), 'sha256': hashlib.sha256(pdf).hexdigest(),
                      'renderer': RENDER_VERSION}
        except Exception as error:
            code = str(error)
            result['code'] = code if code in ('pdf_cancelled', 'pdf_timeout', 'pdf_output_limit', 'pdf_source_integrity') else 'pdf_conversion_failed'
        atomic_file(directory, 'result.json', json.dumps(result).encode())
    except BlockingIOError:
        pass
    finally:
        if lock is not None:
            os.close(lock)
        os.close(directory)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', default='/var/lib/report-pdf-exchange')
    parser.add_argument('--once', action='store_true')
    options = parser.parse_args()
    if set(os.listdir('/sys/class/net')) != {'lo'}:
        raise RuntimeError('Renderer requires network_mode:none')
    path = Path(options.root)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise RuntimeError('Unsafe exchange root')
    root = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    global_lock = os.open('.renderer.lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600, dir_fd=root)
    fcntl.flock(global_lock, fcntl.LOCK_EX)
    stopping = False

    def stop(*arguments):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        while not stopping:
            for identifier in os.listdir(root):
                try:
                    process_request(root, identifier, lambda: stopping)
                except (OSError, ValueError):
                    continue
            if options.once:
                break
            time.sleep(0.2)
    finally:
        os.close(global_lock)
        os.close(root)


if __name__ == '__main__':
    main()