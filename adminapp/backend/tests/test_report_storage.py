import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from uuid import uuid4
from unittest.mock import patch

from backend.services.report_private_files import PrivateFiles, StorageError


class ArtifactValidationTests(unittest.TestCase):
    def test_pdf_validation_rejects_active_content_and_invalid_packages(self):
        from io import BytesIO
        from pypdf import PdfWriter
        from pypdf.generic import DictionaryObject, NameObject, TextStringObject
        from backend.services.report_pdf import validate_pdf

        for active in (False, True):
            writer = PdfWriter()
            writer.add_blank_page(width=600, height=400)
            if active:
                writer._root_object[NameObject('/OpenAction')] = DictionaryObject({
                    NameObject('/S'): NameObject('/JavaScript'), NameObject('/JS'): TextStringObject('app.alert(1)')})
            stream = BytesIO()
            writer.write(stream)
            if active:
                with self.assertRaisesRegex(StorageError, 'invalid_pdf'):
                    validate_pdf(stream.getvalue())
            else:
                self.assertEqual(validate_pdf(stream.getvalue()), 1)
        for content in (b'%PDF-invalid\n%%EOF', b'<html>not PDF</html>'):
            with self.assertRaisesRegex(StorageError, 'invalid_pdf'):
                validate_pdf(content)

    def test_validation_does_not_build_python_pptx_object_graph(self):
        from backend.core.report_presentation_generator import generate_presentation
        from backend.services.report_storage import validate_artifact
        from backend.tests.test_report_presentation_generator import synthetic_report

        content = generate_presentation(synthetic_report()).content
        with patch('pptx.Presentation', side_effect=AssertionError('Object graph must not be loaded')):
            for _ in range(3):
                validate_artifact(content)

    def test_missing_duplicate_and_wrong_slide_relationships_rejected(self):
        from io import BytesIO
        from zipfile import ZipFile, ZIP_DEFLATED
        from lxml import etree
        from backend.core.report_presentation_generator import generate_presentation, PresentationGenerationError
        from backend.services.report_storage import validate_artifact
        from backend.tests.test_report_presentation_generator import synthetic_report

        content = generate_presentation(synthetic_report()).content
        for failure in ('missing', 'duplicate', 'wrong_relationship', 'missing_root'):
            with self.subTest(failure=failure), ZipFile(BytesIO(content)) as original:
                parts = {name: original.read(name) for name in original.namelist()}
                root = etree.fromstring(parts['ppt/presentation.xml'])
                slides = root.find('{http://schemas.openxmlformats.org/presentationml/2006/main}sldIdLst')
                if failure == 'missing':
                    slides[0].set('{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id', 'absent')
                elif failure == 'duplicate':
                    slides.append(etree.fromstring(etree.tostring(slides[0])))
                elif failure == 'wrong_relationship':
                    relations = etree.fromstring(parts['ppt/_rels/presentation.xml.rels'])
                    identifier = slides[0].get('{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id')
                    next(node for node in relations if node.get('Id') == identifier).set('Type', 'wrong')
                    parts['ppt/_rels/presentation.xml.rels'] = etree.tostring(relations)
                else:
                    parts.pop('_rels/.rels')
                parts['ppt/presentation.xml'] = etree.tostring(root)
                stream = BytesIO()
                with ZipFile(stream, 'w', ZIP_DEFLATED) as archive:
                    for name, payload in parts.items():
                        archive.writestr(name, payload)
                with self.assertRaises(PresentationGenerationError):
                    validate_artifact(stream.getvalue())


class RendererExchangeTests(unittest.TestCase):
    def test_partial_outputs_recovered_and_input_integrity_checked(self):
        import hashlib
        import json
        from backend.scripts.report_render_worker import process_request
        with tempfile.TemporaryDirectory() as root:
            directory = Path(root) / str(uuid4())
            directory.mkdir(mode=0o700)
            content = b'synthetic docx'
            for name, payload in {
                'request.json': json.dumps({'kind': 'docx', 'size': len(content), 'sha256': hashlib.sha256(content).hexdigest()}).encode(),
                'input.docx': content, 'result.pdf.part': b'interrupted', 'result.json.part': b'interrupted',
            }.items():
                directory.joinpath(name).write_bytes(payload)
                directory.joinpath(name).chmod(0o600)
            descriptor = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
            try:
                with patch('backend.scripts.report_render_worker.convert', return_value=b'%PDF-test\n%%EOF') as converter:
                    process_request(descriptor, directory.name)
                    converter.assert_called_once()
                self.assertEqual(json.loads(directory.joinpath('result.json').read_bytes())['state'], 'ready')
                self.assertFalse(directory.joinpath('result.pdf.part').exists())
                self.assertFalse(directory.joinpath('result.json.part').exists())
                directory.joinpath('result.json').unlink()
                directory.joinpath('input.docx').write_bytes(b'tampered')
                with patch('backend.scripts.report_render_worker.convert') as converter:
                    process_request(descriptor, directory.name)
                    converter.assert_not_called()
                self.assertEqual(json.loads(directory.joinpath('result.json').read_bytes())['code'], 'pdf_source_integrity')
            finally:
                os.close(descriptor)


class PrivateFileTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name) / 'reports'
        self.files = PrivateFiles(self.root)
        self.identifier = str(uuid4())
        self.files.create(self.identifier)

    def tearDown(self):
        self.files.close()
        self.temp.cleanup()

    def test_private_atomic_write_and_hash(self):
        lease = self.files.lock(self.identifier)
        try:
            lease.write('artifact.part', b'private')
            self.assertFalse((self.root / self.identifier / 'artifact.pptx').exists())
            lease.publish()
            self.assertEqual(lease.digest('artifact.pptx')[0], 7)
            self.assertEqual((self.root / self.identifier / 'artifact.pptx').stat().st_mode & 0o777, 0o600)
            self.assertEqual(self.files.usage(), 7)
        finally:
            lease.close()

    def test_reader_lock_prevents_cleanup(self):
        lease = self.files.lock(self.identifier, shared=True)
        try:
            with self.assertRaises(BlockingIOError):
                self.files.lock(self.identifier)
        finally:
            lease.close()
        lease = self.files.lock(self.identifier)
        lease.remove()
        lease.close()
        self.assertFalse((self.root / self.identifier).exists())

    def test_paths_and_symlinks_rejected(self):
        with self.assertRaises(StorageError):
            self.files.lock('../other')
        outside = Path(self.temp.name) / 'outside'
        outside.write_bytes(b'secret')
        (self.root / self.identifier / 'source.docx').symlink_to(outside)
        lease = self.files.lock(self.identifier)
        try:
            with self.assertRaises(OSError):
                lease.open('source.docx')
            with self.assertRaises(StorageError):
                lease.remove()
        finally:
            lease.close()
        self.assertEqual(outside.read_bytes(), b'secret')

    def test_root_symlink_rejected(self):
        alias = Path(self.temp.name) / 'alias'
        alias.symlink_to(self.root)
        with self.assertRaises(OSError):
            PrivateFiles(alias)

    def test_insecure_root_and_unknown_files_rejected(self):
        unsafe = Path(self.temp.name) / 'unsafe'
        unsafe.mkdir(mode=0o755)
        with self.assertRaises(StorageError):
            PrivateFiles(unsafe)
        (self.root / self.identifier / 'unexpected').write_bytes(b'keep')
        with self.assertRaises(StorageError):
            self.files.usage()

    def test_shared_lock_is_enforced_between_processes(self):
        handle = self.files.lock(self.identifier, shared=True)
        try:
            code = (
                'import fcntl,os,sys; '
                'descriptor=os.open(sys.argv[1],os.O_RDWR); '
                'fcntl.flock(descriptor,fcntl.LOCK_EX|fcntl.LOCK_NB)'
            )
            result = subprocess.run([sys.executable, '-c', code,
                                     str(self.root / self.identifier / '.lease.lock')], capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(b'BlockingIOError', result.stderr)
        finally:
            handle.close()

    def test_hardlink_and_insecure_lock_rejected(self):
        outside = Path(self.temp.name) / 'outside'
        outside.write_bytes(b'private')
        os.link(outside, self.root / self.identifier / 'source.docx')
        handle = self.files.lock(self.identifier)
        try:
            with self.assertRaises(StorageError):
                handle.open('source.docx')
        finally:
            handle.close()
        (self.root / self.identifier / '.lease.lock').chmod(0o644)
        with self.assertRaises(StorageError):
            self.files.lock(self.identifier)

    def test_fifo_rejected_without_waiting_for_writer(self):
        os.mkfifo(self.root / self.identifier / 'source.docx', mode=0o600)
        handle = self.files.lock(self.identifier)
        try:
            with self.assertRaises(StorageError):
                handle.open('source.docx')
        finally:
            handle.close()

    def test_closed_lease_cannot_fall_back_to_current_directory(self):
        handle = self.files.lock(self.identifier)
        handle.close()
        for operation in (lambda: handle.open('source.docx'),
                          lambda: handle.write('source.docx', b'content'),
                          handle.publish, lambda: handle.unlink('source.docx'), handle.remove):
            with self.assertRaisesRegex(StorageError, 'storage_lease_closed'):
                operation()