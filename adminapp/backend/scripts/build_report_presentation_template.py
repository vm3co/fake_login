import argparse
import hashlib
import json
from pathlib import Path
from xml.dom import minidom
from xml.etree import ElementTree as ET
from zipfile import ZIP_DEFLATED, ZipFile


NS = {
    "p": "http://schemas.openxmlformats.org/presentationml/2006/main",
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
}
REL = "http://schemas.openxmlformats.org/package/2006/relationships"
# PowerPoint 變更追蹤與修訂紀錄：含編輯者姓名與帳號 ID，不可隨範本發布。
TRACKING_PREFIXES = ("ppt/changesInfos/", "ppt/revisionInfo.xml")
TRACKING_RELATIONSHIPS = ("/changesInfo", "/revisionInfo")
# 註解與作者清單含人員資訊且可能是審閱內容，需人工處理後再建置。
REVIEW_PREFIXES = ("ppt/comments/", "ppt/commentAuthors.xml", "ppt/authors.xml")


def build(source: Path, destination: Path, template_version: str = 'v2') -> None:
    destination.mkdir(parents=True, exist_ok=True)
    removed = []
    with ZipFile(source) as archive:
        original = {name: archive.read(name) for name in archive.namelist()}
    if any(name.startswith(REVIEW_PREFIXES) for name in original):
        raise ValueError('comments_require_review')
    cleaned = {}
    for name, data in original.items():
        if name.startswith(("ppt/notesSlides/", "ppt/notesMasters/")):
            removed.append(name)
            continue
        if name.startswith(TRACKING_PREFIXES):
            continue
        if name.endswith((".xml", ".rels")):
            document = minidom.parseString(data)
            root = document.documentElement
            elements = [node for node in root.childNodes if node.nodeType == node.ELEMENT_NODE]
            changed = False
            if name.endswith('.rels'):
                for node in elements:
                    if node.getAttribute('TargetMode') == 'External':
                        raise ValueError('external_relationship_requires_review')
                    if node.getAttribute('Type').endswith(('/notesSlide', '/notesMaster') + TRACKING_RELATIONSHIPS):
                        root.removeChild(node)
                        changed = True
            elif name == '[Content_Types].xml':
                for node in elements:
                    if node.getAttribute('PartName').startswith(
                            ('/ppt/notesSlides/', '/ppt/notesMasters/') + tuple('/' + prefix for prefix in TRACKING_PREFIXES)):
                        root.removeChild(node)
                        changed = True
            elif name == 'docProps/core.xml':
                for node in elements:
                    if node.localName != 'language':
                        root.removeChild(node)
                        changed = True
            elif name == 'ppt/presentation.xml':
                for node in elements:
                    if node.localName == 'notesMasterIdLst':
                        root.removeChild(node)
                        changed = True
            if changed:
                data = document.toxml(encoding='utf-8')
        cleaned[name] = data
    template = destination / 'template.pptx'
    with ZipFile(template, 'w', ZIP_DEFLATED) as archive:
        for name, data in sorted(cleaned.items()):
            archive.writestr(name, data)
    roles = {}
    pages = [(1, 'cover', 'sp'), (4, 'audience', 'sp'),
             (5, 'method', 'sp'), (7, 'mail_list', 'graphicFrame'),
             (12, 'summary', 'graphicFrame'), (26, 'conclusion', 'sp')]
    pages += [(page, f'figure_{figure:02d}', 'pic') for page, figure in
              zip(range(13, 25), (7, 8, 9, 1, 2, 3, 4, 5, 6, 10, 11, 12))]
    for page, role, kind in pages:
        part = f'ppt/slides/slide{page}.xml'
        root = ET.fromstring(cleaned[part])
        candidates = root.findall(f'p:cSld/p:spTree/p:{kind}', NS)
        if role == 'cover':
            candidates = [shape for shape in candidates if '[customer_name]' in ''.join(shape.itertext())]
        elif role == 'audience':
            candidates = [shape for shape in candidates if '帳戶共' in ''.join(shape.itertext())]
        elif role == 'method':
            candidates = [shape for shape in candidates if '[start_date]' in ''.join(shape.itertext())]
        elif role == 'conclusion':
            candidates = [shape for shape in candidates if '[final]' in ''.join(shape.itertext())]
        if len(candidates) != 1:
            raise ValueError(f'ambiguous_role:{role}')
        shape = candidates[0]
        ident = shape.find('.//p:cNvPr', NS)
        region = shape.find('.//a:xfrm', NS)
        roles[role] = {'part': part, 'shape_id': ident.get('id'), 'kind': kind,
                       'region': ET.tostring(region, encoding='unicode') if region is not None else None}
    manifest = {
        'template_id': 'report_presentation', 'template_version': template_version,
        'contract_version': 1, 'slide_count': 29,
        'sha256': hashlib.sha256(template.read_bytes()).hexdigest(),
        'source_sha256': hashlib.sha256(source.read_bytes()).hexdigest(),
        'roles': roles,
        'preserved_slides': {str(page): hashlib.sha256(cleaned[f'ppt/slides/slide{page}.xml']).hexdigest()
                             for page in range(1, 30)},
        'removed_note_parts': len(removed),
    }
    (destination / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=True, indent=2) + '\n')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('source', type=Path)
    parser.add_argument('destination', type=Path)
    parser.add_argument('--template-version', default='v2')
    arguments = parser.parse_args()
    build(arguments.source, arguments.destination, arguments.template_version)