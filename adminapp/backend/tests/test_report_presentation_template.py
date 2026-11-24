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


class TemplateTests(unittest.TestCase):
    def test_packaged_template(self):
        data, manifest = template.load_template()
        self.assertEqual(len(manifest['roles']), 17)
        with ZipFile(BytesIO(data)) as archive:
            self.assertFalse(any(name.startswith('ppt/notes') for name in archive.namelist()))
            self.assertNotIn(b'lastModifiedBy', archive.read('docProps/core.xml'))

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