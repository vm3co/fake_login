import base64
import ctypes
from dataclasses import asdict
import json
import os
import resource
import sys


def apply_limits():
    resource.setrlimit(resource.RLIMIT_CPU, (60, 60))
    resource.setrlimit(resource.RLIMIT_AS, (1024**3, 1024**3))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_NOFILE, (64, 64))
    os.nice(10)
    if ctypes.CDLL(None, use_errno=True).prctl(38, 1, 0, 0, 0) != 0:
        raise OSError('resource_limit')


def run():
    apply_limits()
    from backend.core.report_docx_parser import parse_report_docx, DocumentError
    from backend.core.report_presentation_generator import generate_presentation, PresentationGenerationError
    from backend.core.report_runtime_contract import bind_accepted_confirmation
    from backend.core.report_presentation_template import TemplateUnavailable

    print(json.dumps({'stage': 'parsing'}), flush=True)
    try:
        request = json.loads(sys.stdin.buffer.read(30 * 1024**2))
        source = base64.b64decode(request['source'], validate=True)
        report = parse_report_docx(source)
        saved = request.get('accepted')
        bound, confirmation = bind_accepted_confirmation(report, saved)
        if saved and saved.get('confirmation_accepted_at') and confirmation is None and not report.missing_items:
            response = {'state': 'failed', 'code': 'confirmation_changed'}
        elif report.missing_items and confirmation is None:
            response = {'state': 'awaiting_confirmation', 'revision': report.parse_revision,
                        'missing_items': [asdict(item) for item in report.missing_items]}
        else:
            print(json.dumps({'stage': 'generating'}), flush=True)
            generated = generate_presentation(bound, confirmation)
            response = {'state': 'generated', 'content': base64.b64encode(generated.content).decode('ascii'),
                        'warnings': [asdict(item) for item in generated.warnings],
                        'template_version': generated.template_version}
    except DocumentError as error:
        response = {'state': 'failed', 'code': str(error)}
    except PresentationGenerationError as error:
        response = {'state': 'failed', 'code': str(error)}
    except TemplateUnavailable:
        response = {'state': 'failed', 'code': 'template_unavailable'}
    except MemoryError:
        response = {'state': 'failed', 'code': 'resource_limit'}
    except Exception:
        response = {'state': 'failed', 'code': 'conversion_failed'}
    sys.stdout.write(json.dumps(response, ensure_ascii=True))


if __name__ == '__main__':
    run()