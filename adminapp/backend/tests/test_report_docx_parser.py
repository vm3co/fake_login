import unittest
import copy
import hashlib
import struct
import warnings
from dataclasses import replace
from io import BytesIO
from unittest.mock import patch
from zipfile import ZipFile, ZIP_DEFLATED, ZipInfo

from docx import Document
from docx.oxml import OxmlElement
from PIL import Image

from backend.core.report_docx_parser import (
    parse_docx, SUMMARY_HEADERS, MAIL_HEADERS, DocumentError, validate_docx_filename,
)
from backend.core.report_presentation_contract import DEFAULT_LIMITS


def synthetic_document():
    document = Document()
    cover = document.add_table(rows=1, cols=1).cell(0, 0)
    cover.text = 'Example Customer'
    cover.add_paragraph('Example Project')
    cover.add_paragraph('Example Report')
    document.add_paragraph('測試範圍與測試期間表')
    summary = document.add_table(rows=2, cols=5)
    for cell, text in zip(summary.rows[0].cells, SUMMARY_HEADERS):
        cell.text = text
    for cell, text in zip(summary.rows[1].cells, ('2027/99/99', '2020/01/01', '-5', '0', '99')):
        cell.text = text
    document.add_paragraph('測試信件種類與主題摘要表')
    mail = document.add_table(rows=2, cols=5)
    for cell, text in zip(mail.rows[0].cells, MAIL_HEADERS):
        cell.text = text
    for cell, text in zip(mail.rows[1].cells, ('Mail 1', 'Example', 'Subject', 'sender@example.invalid', '')):
        cell.text = text
    return document


def document_bytes(document):
    stream = BytesIO()
    document.save(stream)
    return stream.getvalue()


def rewrite_package(data, updates=None, remove=()):
    with ZipFile(BytesIO(data)) as archive:
        parts = {name: archive.read(name) for name in archive.namelist() if name not in remove}
    parts.update(updates or {})
    stream = BytesIO()
    with ZipFile(stream, 'w', ZIP_DEFLATED) as archive:
        for name, payload in parts.items():
            archive.writestr(name, payload)
    return stream.getvalue()


def with_relationship(data, kind, target, external=False, parts=None):
    from xml.etree import ElementTree as ET
    with ZipFile(BytesIO(data)) as archive:
        root = ET.fromstring(archive.read('word/_rels/document.xml.rels'))
    ET.SubElement(root, '{http://schemas.openxmlformats.org/package/2006/relationships}Relationship',
                  Id='rIdSynthetic', Type=f'http://schemas.openxmlformats.org/officeDocument/2006/relationships/{kind}',
                  Target=target, **({'TargetMode': 'External'} if external else {}))
    return rewrite_package(data, {**(parts or {}), 'word/_rels/document.xml.rels': ET.tostring(root)})


class DocxParserTests(unittest.TestCase):
    def test_normal_metadata_package_uri_is_not_embedded_package(self):
        report = parse_docx(document_bytes(synthetic_document()))
        self.assertEqual(report.values['customer_name'].text, 'Example Customer')
        self.assertEqual(report.values['mtmpl_count'].text, '-5')
        self.assertEqual(len(report.mail_rows), 1)
        self.assertEqual(report.missing_items, ())

    def test_source_text_runs_paragraphs_tabs_and_brackets_preserved(self):
        document = synthetic_document()
        cell = document.tables[2].cell(1, 2)
        cell.text = ''
        cell.paragraphs[0].add_run('  [normal_subject] ')
        cell.paragraphs[0].add_run('Part\tTwo\nThree  ')
        cell.add_paragraph(' Fourth ')
        data = document_bytes(document)
        digest = hashlib.sha256(data).hexdigest()
        report = parse_docx(data)
        self.assertEqual(report.mail_rows[0][2].text, '  [normal_subject] Part\tTwo\nThree  \n Fourth ')
        self.assertEqual(hashlib.sha256(data).hexdigest(), digest)
        self.assertEqual(report.source_sha256, digest)
        self.assertEqual(report.missing_items, ())

    def test_source_logic_not_checked(self):
        report = parse_docx(document_bytes(synthetic_document()))
        self.assertEqual(report.values['start_date'].text, '2027/99/99')
        self.assertEqual(report.values['person_count'].text, '0')
        self.assertEqual(report.values['mtmpl_count'].text, '-5')
        self.assertEqual(report.values['total_mail_count'].text, '99')

    def test_cover_trailing_empty_paragraph_and_missing_first_position(self):
        document = synthetic_document()
        cell = document.tables[0].cell(0, 0)
        cell.paragraphs[0].text = '  '
        cell.add_paragraph('  ')
        report = parse_docx(document_bytes(document))
        self.assertIsNone(report.values['customer_name'].text)
        self.assertEqual(report.values['project_name'].text, 'Example Project')
        self.assertEqual([item.target for item in report.missing_items], ['customer_name'])

    def test_extra_cover_text_is_ambiguous(self):
        document = synthetic_document()
        document.tables[0].cell(0, 0).add_paragraph('Unexpected')
        report = parse_docx(document_bytes(document))
        self.assertEqual(len(report.missing_items), 3)
        self.assertTrue(all(item.reason == 'ambiguous_structure' for item in report.missing_items))

    def test_known_placeholder_only(self):
        document = synthetic_document()
        document.tables[0].cell(0, 0).paragraphs[0].text = ' [customer_name] '
        document.tables[2].cell(1, 2).text = '[mtmpl_title]'
        report = parse_docx(document_bytes(document))
        self.assertEqual({item.target for item in report.missing_items}, {'customer_name', 'mail.0.2'})

    def test_partial_headers_only_missing_columns_blank(self):
        document = synthetic_document()
        document.tables[1].cell(0, 1).text = 'Renamed'
        document.tables[2].cell(0, 3).text = 'Renamed'
        report = parse_docx(document_bytes(document))
        self.assertEqual({item.target for item in report.missing_items}, {'end_date', 'mail.0.3'})
        self.assertEqual(report.values['start_date'].text, '2027/99/99')
        self.assertEqual(report.mail_rows[0][2].text, 'Subject')

    def test_changed_caption_does_not_hide_unique_table(self):
        document = synthetic_document()
        for paragraph in document.paragraphs:
            paragraph.text = 'Modified caption'
        self.assertEqual(parse_docx(document_bytes(document)).missing_items, ())

    def test_duplicate_tables_are_ambiguous_without_unique_context(self):
        document = synthetic_document()
        table = document.tables[1]
        document.add_paragraph('測試範圍與測試期間表')
        document._body._body.insert(-1, copy.deepcopy(table._tbl))
        report = parse_docx(document_bytes(document))
        self.assertEqual(len(report.missing_items), 5)
        self.assertTrue(all(item.reason == 'ambiguous' for item in report.missing_items))

    def test_context_can_disambiguate_unrelated_copy(self):
        document = synthetic_document()
        document.add_paragraph('Unrelated example')
        document._body._body.insert(-1, copy.deepcopy(document.tables[1]._tbl))
        self.assertEqual(parse_docx(document_bytes(document)).missing_items, ())

    def test_reordered_headers_follow_names(self):
        document = synthetic_document()
        table = document.tables[1]
        table.cell(0, 0).text, table.cell(0, 4).text = SUMMARY_HEADERS[4], SUMMARY_HEADERS[0]
        table.cell(1, 0).text, table.cell(1, 4).text = '99', '2027/99/99'
        report = parse_docx(document_bytes(document))
        self.assertEqual(report.values['start_date'].text, '2027/99/99')
        self.assertEqual(report.values['total_mail_count'].text, '99')

    def test_trailing_empty_rows_skipped_but_middle_row_is_missing(self):
        document = synthetic_document()
        table = document.tables[2]
        table.add_row()
        second = table.add_row()
        for cell, text in zip(second.cells, ('Mail 2', 'Example', 'Another', 'test@example.invalid', '')):
            cell.text = text
        table.add_row()
        report = parse_docx(document_bytes(document))
        self.assertEqual(len(report.mail_rows), 3)
        self.assertIn(('mail.1', 'empty_row'), [(item.target, item.reason) for item in report.missing_items])
        self.assertEqual(report.mail_rows[2][0].text, 'Mail 2')
        self.assertIn('.row.3.', report.source_locations['mail.2.0'])

    def test_tail_object_is_not_silently_skipped(self):
        document = synthetic_document()
        row = document.tables[2].add_row()
        row.cells[0].paragraphs[0]._p.append(OxmlElement('w:object'))
        report = parse_docx(document_bytes(document))
        self.assertEqual(len(report.mail_rows), 2)
        self.assertIn('mail.1.0', {item.target for item in report.missing_items})

    def test_merged_cell_does_not_duplicate_values(self):
        document = synthetic_document()
        document.tables[2].cell(1, 0).merge(document.tables[2].cell(1, 1))
        report = parse_docx(document_bytes(document))
        self.assertIsNone(report.mail_rows[0][0].text)
        self.assertIsNone(report.mail_rows[0][1].text)
        self.assertEqual(report.mail_rows[0][2].text, 'Subject')

    def test_empty_document_returns_missing_not_failure(self):
        report = parse_docx(document_bytes(Document()))
        self.assertEqual(len(report.missing_items), 9)

    def test_parse_revisions_unique(self):
        data = document_bytes(synthetic_document())
        first, second = parse_docx(data), parse_docx(data)
        self.assertEqual(first.source_sha256, second.source_sha256)
        self.assertNotEqual(first.parse_revision, second.parse_revision)

    def test_missing_cover_does_not_hide_first_summary_table(self):
        document = synthetic_document()
        cover = document.tables[0]._tbl
        cover.getparent().remove(cover)
        report = parse_docx(document_bytes(document))
        self.assertEqual(report.values['total_mail_count'].text, '99')
        self.assertEqual(len(report.mail_rows), 1)
        self.assertEqual({item.target for item in report.missing_items},
                         {'customer_name', 'project_name', 'doc_name'})

    def test_duplicate_header_only_affects_that_column(self):
        document = synthetic_document()
        document.tables[1].cell(0, 4).text = SUMMARY_HEADERS[0]
        report = parse_docx(document_bytes(document))
        self.assertEqual(report.values['end_date'].text, '2020/01/01')
        self.assertEqual({item.target for item in report.missing_items}, {'start_date', 'total_mail_count'})

    def test_raw_blank_rows_still_count_against_limit(self):
        document = synthetic_document()
        document.tables[2].add_row()
        with self.assertRaisesRegex(DocumentError, '^resource_limit$'):
            parse_docx(document_bytes(document), replace(DEFAULT_LIMITS, mail_rows=1))

    def test_known_placeholder_tail_is_not_discarded(self):
        document = synthetic_document()
        document.tables[2].add_row().cells[2].text = '[mtmpl_title]'
        report = parse_docx(document_bytes(document))
        self.assertEqual(len(report.mail_rows), 2)
        self.assertIn(('mail.1.2', 'placeholder'), [(item.target, item.reason) for item in report.missing_items])

    def test_multiple_mail_rows_with_long_text(self):
        document = synthetic_document()
        table = document.tables[2]
        for number in range(2, 9):
            for cell, text in zip(table.add_row().cells,
                                  (f'Mail {number}', 'Example', '長主旨' * 100, 'mail@example.invalid', '')):
                cell.text = text
        report = parse_docx(document_bytes(document))
        self.assertEqual(len(report.mail_rows), 8)
        self.assertEqual(report.mail_rows[-1][0].text, 'Mail 8')
        self.assertEqual(report.missing_items, ())


class DocxSafetyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = document_bytes(synthetic_document())

    def assert_code(self, data, code, limits=DEFAULT_LIMITS):
        with self.assertRaises(DocumentError) as raised:
            parse_docx(data, limits)
        self.assertEqual(str(raised.exception), code)

    def test_filename_helper(self):
        validate_docx_filename('Report.DOCX')
        for name in ('report.doc', 'report.docm', 'report.docx.exe', 'report.docx\x00', None):
            with self.subTest(name=name), self.assertRaises(DocumentError):
                validate_docx_filename(name)

    def test_non_zip_and_truncated_file(self):
        self.assert_code(b'plain text', 'unsupported_document')
        self.assert_code(self.data[:30], 'corrupt_document')

    def test_missing_parts_and_broken_internal_relation(self):
        self.assert_code(rewrite_package(self.data, remove=('word/document.xml',)), 'unsupported_document')
        self.assert_code(with_relationship(self.data, 'image', 'media/not-found.png'), 'corrupt_document')

    def test_duplicate_zip_path_and_traversal(self):
        stream = BytesIO(self.data)
        with warnings.catch_warnings():
            warnings.simplefilter('ignore', UserWarning)
            with ZipFile(stream, 'a') as archive:
                archive.writestr('word/document.xml', b'<duplicate/>')
        self.assert_code(stream.getvalue(), 'corrupt_document')
        self.assert_code(rewrite_package(self.data, {'../outside.bin': b'no'}), 'corrupt_document')

    def test_symbolic_zip_entry_rejected(self):
        stream = BytesIO(self.data)
        with ZipFile(stream, 'a') as archive:
            entry = ZipInfo('word/link')
            entry.create_system = 3
            entry.external_attr = 0o120777 << 16
            archive.writestr(entry, b'outside')
        self.assert_code(stream.getvalue(), 'corrupt_document')

    def test_relationship_escape_rejected(self):
        self.assert_code(with_relationship(self.data, 'image', '../../outside'), 'corrupt_document')
        self.assert_code(with_relationship(self.data, 'image', '%2e%2e/%2e%2e/outside'), 'corrupt_document')

    def test_resource_limits(self):
        for field, value in (
            ('upload_bytes', len(self.data) - 1), ('zip_entries', 1),
            ('zip_total_bytes', 10), ('zip_entry_bytes', 10), ('zip_ratio', 1),
            ('xml_depth', 2), ('document_characters', 2), ('cell_characters', 2), ('mail_rows', 0),
        ):
            with self.subTest(field=field):
                self.assert_code(self.data, 'resource_limit', replace(DEFAULT_LIMITS, **{field: value}))
        parse_docx(self.data, replace(DEFAULT_LIMITS, upload_bytes=len(self.data)))

    def test_dtd_and_malformed_xml(self):
        self.assert_code(rewrite_package(self.data, {'customXml/forbidden.xml': b'<!DOCTYPE root><root/>'}), 'corrupt_document')
        self.assert_code(rewrite_package(self.data, {'customXml/invalid.xml': b'<root>'}), 'corrupt_document')

    def test_xml_content_type_checked_without_xml_extension(self):
        with ZipFile(BytesIO(self.data)) as archive:
            types = archive.read('[Content_Types].xml')
        declaration = b'<Override PartName="/customXml/part.bin" ContentType="application/xml"/>'
        data = rewrite_package(self.data, {
            '[Content_Types].xml': types.replace(b'</Types>', declaration + b'</Types>'),
            'customXml/part.bin': b'<!DOCTYPE root><root/>',
        })
        self.assert_code(data, 'corrupt_document')

    def test_missing_document_body_is_corrupt(self):
        data = rewrite_package(self.data, {'word/document.xml':
            b'<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"/>'})
        self.assert_code(data, 'corrupt_document')

    def test_macros_rejected_by_part_relation_and_content_type(self):
        self.assert_code(rewrite_package(self.data, {'word/vbaProject.bin': b'not executed'}), 'unsupported_document')
        self.assert_code(with_relationship(self.data, 'vbaProject', 'vba.bin', parts={'word/vba.bin': b'no'}), 'unsupported_document')
        with ZipFile(BytesIO(self.data)) as archive:
            types = archive.read('[Content_Types].xml').replace(
                b'application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml',
                b'application/vnd.ms-word.document.macroEnabled.main+xml')
        self.assert_code(rewrite_package(self.data, {'[Content_Types].xml': types}), 'unsupported_document')

    def test_external_image_is_not_fetched(self):
        data = with_relationship(self.data, 'image', 'https://example.invalid/not-fetched.png', external=True)
        with patch('socket.socket', side_effect=AssertionError('network forbidden')):
            self.assertEqual(parse_docx(data).missing_items, ())

    def test_unrelated_ole_chart_and_unknown_media_do_not_block(self):
        for kind, part, content in (
            ('oleObject', 'embeddings/object.bin', b'not executed'),
            ('package', 'embeddings/file.bin', b'not opened'),
            ('chart', 'charts/chart.xml', b'<chart/>'),
            ('image', 'media/unknown.wmf', b'unsupported image'),
            ('image', 'media/broken.png', b'not a png'),
        ):
            with self.subTest(kind=kind, part=part):
                data = with_relationship(self.data, kind, part, parts={'word/' + part: content})
                with ZipFile(BytesIO(data)) as archive:
                    types = archive.read('[Content_Types].xml')
                override = f'<Override PartName="/word/{part}" ContentType="application/octet-stream"/>'.encode()
                data = rewrite_package(data, {'[Content_Types].xml': types.replace(b'</Types>', override + b'</Types>')})
                self.assertEqual(parse_docx(data).missing_items, ())

    def test_image_pixel_limit_even_for_unrelated_image(self):
        stream = BytesIO()
        Image.new('RGB', (20, 20)).save(stream, format='PNG')
        data = rewrite_package(self.data, {'word/media/unused.png': stream.getvalue()})
        self.assert_code(data, 'resource_limit', replace(DEFAULT_LIMITS, image_pixels=399))

    def test_zip_encrypted_flag_has_distinct_error(self):
        data = bytearray(self.data)
        flags = struct.unpack_from('<H', data, 6)[0]
        struct.pack_into('<H', data, 6, flags | 1)
        central = data.find(b'PK\x01\x02')
        flags = struct.unpack_from('<H', data, central + 8)[0]
        struct.pack_into('<H', data, central + 8, flags | 1)
        self.assert_code(bytes(data), 'encrypted_document')

    def test_ole_encryption_requires_structural_evidence(self):
        from backend.core import report_docx_parser as parser
        with patch.object(parser, 'OleFileIO') as reader:
            compound = reader.return_value.__enter__.return_value
            compound.exists.return_value = True
            self.assert_code(parser.OLE_SIGNATURE + bytes(504), 'encrypted_document')
            compound.exists.return_value = False
            self.assert_code(parser.OLE_SIGNATURE + bytes(504), 'unsupported_document')
        self.assert_code(parser.OLE_SIGNATURE + bytes(504), 'unsupported_document')