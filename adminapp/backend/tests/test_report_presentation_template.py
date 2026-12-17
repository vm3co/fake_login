import json
import hashlib
import tempfile
import unittest
from xml.etree import ElementTree as ET
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile
from io import BytesIO

from backend.core import report_presentation_template as template
from backend.scripts.build_report_presentation_template import build


def rewrite(data, updates=None, remove=()):
    with ZipFile(BytesIO(data)) as archive:
        parts = {name: archive.read(name) for name in archive.namelist() if name not in remove}
    parts.update(updates or {})
    stream = BytesIO()
    with ZipFile(stream, 'w') as archive:
        for name, payload in parts.items():
            archive.writestr(name, payload)
    return stream.getvalue()


class TemplateTests(unittest.TestCase):
    def test_packaged_template(self):
        data, manifest = template.load_template()
        self.assertEqual(manifest['template_version'], template.TEMPLATE_VERSION)
        self.assertEqual(len(manifest['roles']), 18)
        self.assertEqual(manifest['roles']['conclusion']['part'], 'ppt/slides/slide26.xml')
        with ZipFile(BytesIO(data)) as archive:
            names = archive.namelist()
            self.assertFalse(any(name.startswith('ppt/notes') for name in names))
            self.assertFalse(any(name.startswith(('ppt/changesInfos/', 'ppt/revisionInfo')) for name in names))
            self.assertNotIn(b'lastModifiedBy', archive.read('docProps/core.xml'))
            self.assertNotIn(b'creator', archive.read('docProps/core.xml'))
            self.assertNotIn(b'changesInfo', archive.read('ppt/_rels/presentation.xml.rels'))
            self.assertNotIn(b'revisionInfo', archive.read('[Content_Types].xml'))
            self.assertEqual(archive.read('ppt/slides/slide26.xml').count(b'[final]'), 1)

    def test_build_removes_change_tracking_and_editor(self):
        data, _ = template.load_template()
        with ZipFile(BytesIO(data)) as archive:
            rels = archive.read('ppt/_rels/presentation.xml.rels').decode()
            types = archive.read('[Content_Types].xml').decode()
            core = archive.read('docProps/core.xml').decode()
        rels = rels.replace('</Relationships>',
                            '<Relationship Id="rIdTrack1" Type="http://schemas.microsoft.com/office/2016/11/relationships/changesInfo" Target="changesInfos/changesInfo1.xml"/>'
                            '<Relationship Id="rIdTrack2" Type="http://schemas.microsoft.com/office/2015/10/relationships/revisionInfo" Target="revisionInfo.xml"/></Relationships>')
        types = types.replace('</Types>',
                              '<Override PartName="/ppt/changesInfos/changesInfo1.xml" ContentType="application/vnd.ms-powerpoint.changesinfo+xml"/>'
                              '<Override PartName="/ppt/revisionInfo.xml" ContentType="application/vnd.ms-powerpoint.revisioninfo+xml"/></Types>')
        core = core.replace('/>', '><dc:creator>Editor Name</dc:creator><cp:lastModifiedBy>Editor Name</cp:lastModifiedBy></cp:coreProperties>', 1) \
            if core.rstrip().endswith('/>') else core
        self.assertIn('Editor Name', core)
        tracked = rewrite(data, {
            'ppt/_rels/presentation.xml.rels': rels.encode(), '[Content_Types].xml': types.encode(),
            'docProps/core.xml': core.encode(),
            'ppt/changesInfos/changesInfo1.xml': b'<chgInfo author="Editor Name" userId="S::editor@example.invalid"/>',
            'ppt/revisionInfo.xml': b'<revInfo/>',
        })
        with tempfile.TemporaryDirectory() as directory:
            source, output = Path(directory) / 'source.pptx', Path(directory) / 'v9'
            source.write_bytes(tracked)
            build(source, output, 'v9')
            manifest = json.loads((output / 'manifest.json').read_text())
            self.assertEqual(manifest['template_version'], 'v9')
            self.assertIn('conclusion', manifest['roles'])
            with ZipFile(output / 'template.pptx') as archive:
                names = archive.namelist()
                self.assertFalse(any(name.startswith(('ppt/changesInfos/', 'ppt/revisionInfo')) for name in names))
                for name in names:
                    if name.endswith(('.xml', '.rels')):
                        payload = archive.read(name)
                        self.assertNotIn(b'Editor Name', payload, name)
                        self.assertNotIn(b'changesInfo', payload, name)
                        self.assertNotIn(b'revisionInfo', payload, name)

    def test_build_refuses_comments_for_review(self):
        data, _ = template.load_template()
        with tempfile.TemporaryDirectory() as directory:
            for part in ('ppt/comments/modernComment_1.xml', 'ppt/authors.xml', 'ppt/commentAuthors.xml'):
                with self.subTest(part=part):
                    source = Path(directory) / 'source.pptx'
                    source.write_bytes(rewrite(data, {part: b'<x/>'}))
                    with self.assertRaisesRegex(ValueError, 'comments_require_review'):
                        build(source, Path(directory) / 'out')

    def test_missing_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(template, 'RESOURCE_DIRECTORY', Path(directory)):
                with self.assertRaises(template.TemplateUnavailable):
                    template.load_template()

    def test_shadows_and_preserved_slides(self):
        data, manifest = template.load_template()
        namespace = {'a': 'http://schemas.openxmlformats.org/drawingml/2006/main'}
        with ZipFile(BytesIO(data)) as archive:
            shadows = 0
            for name in archive.namelist():
                if name.endswith('.xml'):
                    shadows += len(ET.fromstring(archive.read(name)).findall('.//a:outerShdw', namespace))
            self.assertGreater(shadows, 0)
            for page, expected_hash in manifest['preserved_slides'].items():
                self.assertEqual(hashlib.sha256(archive.read(f'ppt/slides/slide{page}.xml')).hexdigest(), expected_hash)

    def test_corruption_and_bad_roles(self):
        data, manifest = template.load_template()
        for mutation in ('hash', 'missing_role', 'duplicate', 'missing_shape', 'version'):
            with self.subTest(mutation=mutation), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                edited = json.loads(json.dumps(manifest))
                if mutation == 'hash':
                    edited['sha256'] = 'invalid'
                elif mutation == 'missing_role':
                    del edited['roles']['cover']
                elif mutation == 'duplicate':
                    edited['roles']['cover'] = edited['roles']['audience']
                elif mutation == 'missing_shape':
                    edited['roles']['cover']['shape_id'] = 'missing'
                else:
                    edited['contract_version'] = 999
                (root / 'manifest.json').write_text(json.dumps(edited))
                (root / 'template.pptx').write_bytes(data)
                with patch.object(template, 'RESOURCE_DIRECTORY', root):
                    with self.assertRaises(template.TemplateUnavailable):
                        template.load_template()