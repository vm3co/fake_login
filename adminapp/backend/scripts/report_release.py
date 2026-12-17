import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import shutil
import subprocess
import tarfile
from io import BytesIO


OVERLAY = (
    'adminapp/.dockerignore', 'adminapp/Dockerfile', 'adminapp/requirements.txt', 'Dockerfile.nginx.dockerignore',
    'nginx/nginx.conf',
    'adminapp/backend/repository/report_operations_schema.py',
    'adminapp/backend/repository/report_storage_schema.py',
    'adminapp/backend/core/report_runtime_contract.py',
    'adminapp/backend/core/report_presentation_generator.py',
    'adminapp/backend/services/report_queue.py', 'adminapp/backend/services/report_storage.py',
    'adminapp/backend/services/report_bootstrap.py', 'adminapp/backend/scripts/report_storage_admin.py',
    'adminapp/backend/services/report_private_files.py', 'adminapp/backend/services/report_runtime.py',
    'adminapp/backend/services/report_pdf.py', 'adminapp/backend/scripts/report_render_worker.py',
    'adminapp/backend/scripts/report_pdf_validate.py',
    'adminapp/backend/api/report_presentation_api.py',
    'adminapp/frontend/index.html', 'adminapp/frontend/src/main.jsx',
    'adminapp/frontend/package.json', 'adminapp/frontend/package-lock.json',
    'adminapp/frontend/src/app/views/report-presentations/ReportPdfPreview.jsx',
    'tools/report_renderer/Dockerfile', 'tools/report_renderer/Dockerfile.dockerignore', 'docker-compose.yaml',
    'adminapp/frontend/src/app/views/report-presentations/ReportPresentationPage.jsx',
    'adminapp/frontend/src/app/views/report-presentations/reportPresentation.js',
    'adminapp/frontend/src/app/views/report-presentations/useReportPresentation.js',
)


def excluded(name):
    path = PurePosixPath(name)
    forbidden = {'certs', 'Logger', 'ai_logs', 'uploads_for_trigger_app_templates',
                 'node_modules', '__pycache__', '.pytest_cache', 'tests'}
    return (any(part in forbidden for part in path.parts) or any(part.startswith('.env') for part in path.parts)
            or path.suffix in ('.pyc', '.pyo', '.log') or name.startswith('adminapp/frontend/dist/')
            or name == 'adminapp/backend/scripts/report_acceptance.py')


def main():
    parser = argparse.ArgumentParser(description='Export committed release source with explicit DPT-011 overlay; no service actions')
    parser.add_argument('--output', required=True)
    options = parser.parse_args()
    root = Path(subprocess.check_output(['git', 'rev-parse', '--show-toplevel'], text=True).strip())
    output = Path(options.output).resolve()
    if output.exists() or output == root or root in output.parents:
        raise ValueError('Output must be a new directory outside the workspace')
    output.mkdir(parents=True)
    archive = subprocess.check_output(['git', '-C', str(root), 'archive', 'HEAD', 'adminapp', 'nginx', 'Dockerfile.nginx'])
    with tarfile.open(fileobj=BytesIO(archive)) as bundle:
        for entry in bundle:
            if entry.isfile() and not excluded(entry.name):
                target = output / entry.name
                target.parent.mkdir(parents=True, exist_ok=True)
                with bundle.extractfile(entry) as source, target.open('wb') as destination:
                    shutil.copyfileobj(source, destination)
    for name in OVERLAY:
        source = root / name
        if not source.is_file() or source.is_symlink() or excluded(name):
            raise ValueError('Release overlay unavailable')
        target = output / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
    manifest = {'git_revision': subprocess.check_output(['git', '-C', str(root), 'rev-parse', 'HEAD'], text=True).strip(),
                'overlay': list(OVERLAY), 'files': {str(path.relative_to(output)): hashlib.sha256(path.read_bytes()).hexdigest()
                for path in sorted(output.rglob('*')) if path.is_file()}}
    (output / 'release-manifest.json').write_text(json.dumps(manifest, indent=2), encoding='utf-8')
    print(json.dumps({'output': str(output), 'git_revision': manifest['git_revision'], 'files': len(manifest['files'])}))


if __name__ == '__main__':
    main()