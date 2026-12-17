from dataclasses import replace
from io import BytesIO
import unittest
from hashlib import sha256
from unittest.mock import patch
from zipfile import ZipFile

from lxml import etree as ET
from PIL import Image
from pptx import Presentation
from pptx.oxml.ns import qn

from backend.core.report_presentation_contract import MissingConfirmation, MissingItem, SourceValue
from backend.core.report_presentation_generator import (
    PresentationGenerationError, generate_presentation, generate_fixed_presentation,
)
from backend.core.report_presentation_mail import paginate_mail, _clone_slide
from backend.core.report_presentation_template import load_template
from backend.tests.test_report_presentation_generator import synthetic_report


def mail_rows(count):
    return tuple(tuple(SourceValue(value) for value in (
        f'Mail {index + 1}', 'Example', f'Subject {index + 1}', 'sender@example.invalid', '',
    )) for index in range(count))


class MailPaginationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.report = synthetic_report()
        data, _ = load_template()
        slide = Presentation(BytesIO(data)).slides[6]
        table_shape = next(shape for shape in slide.shapes if shape.has_table)
        cls.table = table_shape.table
        # 表格下緣上限取自範本本身（v2 列高 2.37cm），且不得壓到頁碼區。
        cls.table_bottom = table_shape.top + table_shape.height
        cls.footer_top = min(shape.top for shape in slide.shapes
                             if shape.is_placeholder and shape.placeholder_format.type is not None
                             and 'SLIDE_NUMBER' in str(shape.placeholder_format.type))

    def confirmation(self, report):
        return MissingConfirmation(report.source_sha256, report.parse_revision, report.missing_items, True)

    def generated_mail_tables(self, result):
        presentation = Presentation(BytesIO(result.content))
        return [shape.table for slide in presentation.slides for shape in slide.shapes
                if shape.has_table and shape.table.cell(0, 0).text == '郵件']

    def test_one_five_six_and_limit_rows(self):
        for count, expected in ((1, 1), (5, 1), (6, 2), (200, 40)):
            with self.subTest(count=count):
                pages = paginate_mail(replace(self.report, mail_rows=mail_rows(count)), self.table)
                self.assertEqual(len(pages), expected)
                self.assertEqual([index for page in pages for index in page.row_indexes], list(range(count)))
                self.assertTrue(all(len(page.row_indexes) <= 5 for page in pages))

    def test_tall_row_causes_early_pagination(self):
        rows = list(mail_rows(5))
        rows[1] = (*rows[1][:2], SourceValue('長主旨' * 30), *rows[1][3:])
        pages = paginate_mail(replace(self.report, mail_rows=tuple(rows)), self.table)
        self.assertGreater(len(pages), 1)
        self.assertEqual([index for page in pages for index in page.row_indexes], list(range(5)))

    def test_single_row_overflow_reports_target(self):
        rows = ((SourceValue('1'), SourceValue('Example'), SourceValue('很長主旨' * 300),
                 SourceValue('sender@example.invalid'), SourceValue('')),)
        with self.assertRaisesRegex(PresentationGenerationError, 'text_overflow') as raised:
            paginate_mail(replace(self.report, mail_rows=rows), self.table)
        self.assertEqual(raised.exception.target, 'mail.0.2')

    def test_whole_table_missing_needs_declaration(self):
        with self.assertRaisesRegex(PresentationGenerationError, 'incomplete_report'):
            paginate_mail(replace(self.report, mail_rows=()), self.table)
        pages = paginate_mail(replace(self.report, mail_rows=(), missing_items=(MissingItem('mail_rows', 'not_found'),)), self.table)
        self.assertEqual(pages[0].row_indexes, ())

    def test_missing_cell_and_row_shape(self):
        rows = ((SourceValue('1'), SourceValue('Example'), SourceValue(None),
                 SourceValue('sender@example.invalid'), SourceValue('')),)
        with self.assertRaisesRegex(PresentationGenerationError, 'incomplete_report'):
            paginate_mail(replace(self.report, mail_rows=rows), self.table)
        pages = paginate_mail(replace(self.report, mail_rows=rows, missing_items=(MissingItem('mail.0.2', 'not_found'),)), self.table)
        self.assertEqual(pages[0].row_indexes, (0,))
        with self.assertRaisesRegex(PresentationGenerationError, 'incomplete_report'):
            paginate_mail(replace(self.report, mail_rows=((SourceValue('1'),),)), self.table)

    def test_over_limit_rows_rejected(self):
        with self.assertRaisesRegex(PresentationGenerationError, 'resource_limit'):
            paginate_mail(replace(self.report, mail_rows=mail_rows(201)), self.table)

    def test_generated_continuations_and_page_numbers(self):
        report = replace(self.report, mail_rows=mail_rows(11))
        result = generate_presentation(report)
        presentation = Presentation(BytesIO(result.content))
        self.assertEqual(len(presentation.slides), 31)
        self.assertFalse(result.intermediate)
        values = []
        for slide in list(presentation.slides)[6:9]:
            table = next(shape.table for shape in slide.shapes if shape.has_table)
            values.extend(tuple(cell.text for cell in row.cells) for row in list(table.rows)[1:])
        self.assertEqual(values, [tuple(value.text for value in row) for row in report.mail_rows])
        for number, slide in enumerate(presentation.slides, 1):
            for field in slide._element.iter(qn('a:fld')):
                if field.get('type') == 'slidenum':
                    self.assertEqual(next(field.iter(qn('a:t'))).text, str(number))

    def test_header_width_font_style_and_table_bounds_preserved(self):
        report = replace(self.report, mail_rows=mail_rows(11))
        result = generate_presentation(report)
        presentation = Presentation(BytesIO(result.content))
        for slide in list(presentation.slides)[6:9]:
            self.assertEqual(next(shape.text for shape in slide.shapes
                                  if shape.has_text_frame and '測試郵件清單' in shape.text), '測試郵件清單')
            table_shape = next(shape for shape in slide.shapes if shape.has_table)
            table = table_shape.table
            self.assertEqual([column.width for column in table.columns], [column.width for column in self.table.columns])
            self.assertEqual([cell.text for cell in table.rows[0].cells], ['郵件', '郵件種類', '郵件主題', '寄件者', '附件'])
            self.assertEqual(ET.tostring(table._tbl.tr_lst[0], method='c14n'),
                             ET.tostring(self.table._tbl.tr_lst[0], method='c14n'))
            self.assertLessEqual(table_shape.top + table_shape.height, self.table_bottom)
            self.assertLess(table_shape.top + table_shape.height, self.footer_top)
            self.assertLessEqual(len(table.rows), 6)
            for row in list(table.rows)[1:]:
                for cell in row.cells:
                    self.assertTrue(cell.text_frame.word_wrap)
                    for paragraph in cell.text_frame.paragraphs:
                        self.assertEqual(paragraph._p.get_or_add_pPr().get('hangingPunct'), '0')
                    self.assertTrue(all(run.font.size.pt == 14 for paragraph in cell.text_frame.paragraphs
                                        for run in paragraph.runs))

    def test_single_mail_does_not_leave_placeholder_rows(self):
        result = generate_presentation(replace(self.report, mail_rows=mail_rows(1)))
        tables = self.generated_mail_tables(result)
        self.assertEqual(len(tables), 1)
        self.assertEqual(len(tables[0].rows), 2)
        self.assertNotIn('[mtmpl_', '\n'.join(cell.text for row in tables[0].rows for cell in row.cells))

    def test_missing_whole_table_keeps_header_only_after_confirmation(self):
        report = replace(self.report, mail_rows=(), missing_items=(MissingItem('mail_rows', 'not_found'),))
        with self.assertRaisesRegex(ValueError, 'missing_confirmation_required'):
            generate_presentation(report)
        result = generate_presentation(report, self.confirmation(report))
        tables = self.generated_mail_tables(result)
        self.assertEqual(len(tables), 1)
        self.assertEqual(len(tables[0].rows), 1)
        self.assertEqual(result.warnings, report.missing_items)

    def test_partial_cell_missing_preserves_other_values_and_empty_attachment(self):
        rows = list(mail_rows(6))
        rows[3] = (*rows[3][:2], SourceValue(None), *rows[3][3:])
        report = replace(self.report, mail_rows=tuple(rows),
                         missing_items=(MissingItem('mail.3.2', 'not_found'),))
        result = generate_presentation(report, self.confirmation(report))
        values = [tuple(cell.text for cell in row.cells)
                  for table in self.generated_mail_tables(result) for row in list(table.rows)[1:]]
        self.assertEqual(values[3], ('Mail 4', 'Example', '', 'sender@example.invalid', ''))
        self.assertEqual(values[4][0], 'Mail 5')
        self.assertEqual(result.warnings, report.missing_items)

    def test_source_newlines_spaces_and_special_characters_preserved(self):
        rows = list(mail_rows(1))
        rows[0] = (SourceValue('信件一'), SourceValue('  公務 '), SourceValue(' A&B <test>\n第二段 '),
                   SourceValue('寄件者 <sender@example.invalid>'), SourceValue(''))
        report = replace(self.report, mail_rows=tuple(rows))
        table = self.generated_mail_tables(generate_presentation(report))[0]
        self.assertEqual([cell.text.replace('\v', '\n') for cell in table.rows[1].cells],
                         [value.text for value in rows[0]])

    def test_tall_row_generation_paginates_without_splitting(self):
        rows = list(mail_rows(5))
        rows[1] = (*rows[1][:2], SourceValue('長主旨' * 30), *rows[1][3:])
        report = replace(self.report, mail_rows=tuple(rows))
        tables = self.generated_mail_tables(generate_presentation(report))
        self.assertGreater(len(tables), 1)
        self.assertEqual([tuple(cell.text for cell in row.cells) for table in tables
                          for row in list(table.rows)[1:]], [tuple(value.text for value in row) for row in rows])

    def test_oversized_row_is_not_bypassed_by_missing_confirmation(self):
        rows = list(mail_rows(1))
        rows[0] = (*rows[0][:2], SourceValue('longword' * 240), *rows[0][3:])
        report = replace(self.report, mail_rows=tuple(rows), missing_items=(MissingItem('mail.0.2', 'not_found'),))
        with self.assertRaisesRegex(PresentationGenerationError, 'text_overflow') as raised:
            generate_presentation(report, self.confirmation(report))
        self.assertEqual(raised.exception.target, 'mail.0.2')

    def test_following_slide_order_and_original_content_except_page_numbers(self):
        template, manifest = load_template()
        original = Presentation(BytesIO(template))
        fixed = Presentation(BytesIO(generate_fixed_presentation(self.report).content))
        result = generate_presentation(replace(self.report, mail_rows=mail_rows(11)))
        output = Presentation(BytesIO(result.content))
        for number in range(7, 29):
            before = ET.fromstring(ET.tostring(fixed.slides[number]._element))
            after = ET.fromstring(ET.tostring(output.slides[number + 2]._element))
            for root in (before, after):
                for field in root.iter(qn('a:fld')):
                    if field.get('type') == 'slidenum':
                        for text in field.iter(qn('a:t')):
                            text.text = 'PAGE'
            self.assertEqual(ET.tostring(before, method='c14n'), ET.tostring(after, method='c14n'), number + 1)
        for figure_number, figure in self.report.figures.items():
            role = manifest['roles'][f'figure_{figure_number:02d}']
            source_index = next(index for index, slide in enumerate(original.slides)
                                if str(slide.part.partname).lstrip('/') == role['part'])
            shape = next(shape for shape in output.slides[source_index + 2].shapes if str(shape.shape_id) == role['shape_id'])
            self.assertEqual(shape.image.blob, figure.content)

    def test_clone_relations_layout_fields_and_ids_valid(self):
        result = generate_presentation(replace(self.report, mail_rows=mail_rows(11)))
        presentation = Presentation(BytesIO(result.content))
        layout = presentation.slides[6].slide_layout.part.partname
        field_ids = []
        slide_names = []
        for slide in presentation.slides:
            slide_names.append(str(slide.part.partname))
            shape_ids = [shape.shape_id for shape in slide.shapes]
            self.assertEqual(len(shape_ids), len(set(shape_ids)))
        self.assertEqual(len(slide_names), len(set(slide_names)))
        for slide in list(presentation.slides)[6:9]:
            self.assertEqual(slide.slide_layout.part.partname, layout)
            for field in slide._element.iter(qn('a:fld')):
                field_ids.append(field.get('id'))
            self.assertTrue(all(not relationship.is_external for relationship in slide.part.rels.values()))
        self.assertEqual(len(field_ids), len(set(field_ids)))
        self.assertEqual(len(presentation.part._element.sldIdLst), 31)

    def test_full_two_hundred_rows_and_metadata_agree(self):
        report = replace(self.report, mail_rows=mail_rows(200))
        result = generate_presentation(report)
        presentation = Presentation(BytesIO(result.content))
        self.assertEqual(len(presentation.slides), 68)
        tables = self.generated_mail_tables(result)
        self.assertEqual(len(tables), 40)
        values = [tuple(cell.text for cell in row.cells) for table in tables for row in list(table.rows)[1:]]
        self.assertEqual(values, [tuple(value.text for value in row) for row in report.mail_rows])
        namespace = {'ep': 'http://schemas.openxmlformats.org/officeDocument/2006/extended-properties',
                     'vt': 'http://schemas.openxmlformats.org/officeDocument/2006/docPropsVTypes'}
        with ZipFile(BytesIO(result.content)) as archive:
            root = ET.fromstring(archive.read('docProps/app.xml'))
            self.assertEqual(root.findtext('ep:Slides', namespaces=namespace), '68')
            counts = root.findall('ep:HeadingPairs/vt:vector/vt:variant/vt:i4', namespace)
            self.assertEqual(counts[-1].text, '68')
            titles = root.find('ep:TitlesOfParts/vt:vector', namespace)
            self.assertEqual(int(titles.get('size')), len(titles))
            self.assertEqual(sum(int(node.text) for node in counts), len(titles))

    def test_clone_copies_image_relationship_not_just_xml(self):
        data, _ = load_template()
        presentation = Presentation(BytesIO(data))
        source = presentation.slides[6]
        stream = BytesIO()
        Image.new('RGB', (12, 12)).save(stream, format='PNG')
        image = source.shapes.add_picture(BytesIO(stream.getvalue()), 0, 0)
        cloned = _clone_slide(presentation, source, 7)
        copied = next(shape for shape in cloned.shapes if shape.shape_id == image.shape_id)
        self.assertEqual(copied.image.blob, stream.getvalue())
        saved = BytesIO()
        presentation.save(saved)
        reopened = Presentation(BytesIO(saved.getvalue()))
        self.assertEqual(next(shape for shape in reopened.slides[7].shapes if shape.shape_id == image.shape_id).image.blob,
                         stream.getvalue())

    def test_clone_external_relation_fails_closed(self):
        data, _ = load_template()
        presentation = Presentation(BytesIO(data))
        source = presentation.slides[6]
        source.part.relate_to('https://example.invalid/',
                             'http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink',
                             is_external=True)
        with self.assertRaisesRegex(PresentationGenerationError, 'unsupported_slide_relationship'):
            _clone_slide(presentation, source, 7)

    def test_full_generation_keeps_template_and_source_unchanged(self):
        before = sha256(load_template()[0]).hexdigest()
        report = replace(self.report, mail_rows=mail_rows(6))
        generate_presentation(report)
        self.assertEqual(sha256(load_template()[0]).hexdigest(), before)
        self.assertEqual(report.mail_rows[5][0].text, 'Mail 6')

    def test_full_generation_missing_font_fails_explicitly(self):
        with patch('backend.core.report_presentation_generator.Path.is_file', return_value=False):
            with self.assertRaisesRegex(PresentationGenerationError, 'layout_font_unavailable'):
                generate_presentation(self.report)