import hashlib
import json
from pathlib import Path
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile

from backend.core.report_presentation_contract import CONTRACT_VERSION, FIGURE_ORDER


TEMPLATE_VERSION = 'v2'
RESOURCE_DIRECTORY = Path(__file__).resolve().parent.parent / 'resources' / 'report_presentation' / TEMPLATE_VERSION
NS = {'p': 'http://schemas.openxmlformats.org/presentationml/2006/main'}


class TemplateUnavailable(ValueError):
    pass


def load_template() -> tuple[bytes, dict]:
    try:
        manifest = json.loads((RESOURCE_DIRECTORY / 'manifest.json').read_text())
        data = (RESOURCE_DIRECTORY / 'template.pptx').read_bytes()
        if (manifest['contract_version'] != CONTRACT_VERSION
                or manifest['template_version'] != TEMPLATE_VERSION
                or manifest['template_id'] != 'report_presentation'
                or manifest['slide_count'] != 29
                or hashlib.sha256(data).hexdigest() != manifest['sha256']):
            raise ValueError('invalid_template_version_or_hash')
        from io import BytesIO
        with ZipFile(BytesIO(data)) as archive:
            presentation = ET.fromstring(archive.read('ppt/presentation.xml'))
            slides = presentation.findall('p:sldIdLst/p:sldId', NS)
            if len(slides) != manifest['slide_count']:
                raise ValueError('invalid_slide_count')
            expected = {'cover', 'audience', 'method', 'mail_list', 'summary', 'conclusion'}
            expected.update(f'figure_{figure:02d}' for figure in FIGURE_ORDER)
            if set(manifest['roles']) != expected:
                raise ValueError('invalid_roles')
            targets = set()
            for role in manifest['roles'].values():
                target = (role['part'], role['shape_id'])
                if target in targets:
                    raise ValueError('duplicate_target')
                targets.add(target)
                root = ET.fromstring(archive.read(role['part']))
                shapes = root.findall(f"p:cSld/p:spTree/p:{role['kind']}", NS)
                matches = [shape for shape in shapes if shape.find('.//p:cNvPr', NS) is not None
                           and shape.find('.//p:cNvPr', NS).get('id') == role['shape_id']]
                if len(matches) != 1:
                    raise ValueError('missing_target')
        return data, manifest
    except (OSError, ValueError, KeyError, TypeError, BadZipFile, ET.ParseError) as error:
        raise TemplateUnavailable('template_unavailable') from error