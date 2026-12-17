from io import BytesIO
from dataclasses import replace
from hashlib import sha256
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from lxml import etree as ET
from PIL import Image
from pptx import Presentation
from pptx.oxml.ns import qn

from backend.core.report_docx_parser import parse_report_docx, parse_docx
from backend.core.report_presentation_contract import MissingConfirmation, MissingItem, SourceRate, SourceValue
from backend.core.report_presentation_generator import (
    generate_fixed_presentation, PresentationGenerationError, _rate, _replace_token, _replace_tokens,
)
from backend.core.report_presentation_template import load_template
from backend.core.report_presentation_template import TemplateUnavailable
from backend.tests.test_report_docx_parser import synthetic_document, document_bytes
from backend.tests.test_report_docx_results import add_statistics, add_figures


def synthetic_report():
    document = synthetic_document()
    add_statistics(document)
    add_figures(document)
    return parse_report_docx(document_bytes(document))


class GeneratorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.report = synthetic_report()

    def confirmation(self, report):
        return MissingConfirmation(report.source_sha256, report.parse_revision, report.missing_items, True)

    def summary_values(self, content):
        presentation = Presentation(BytesIO(content))
        table = next(shape.table for shape in presentation.slides[11].shapes if shape.has_table)
        return {row.cells[0].text: row.cells[1].text for row in table.rows}

    def test_fixed_text_values_and_unchanged_other_pages(self):
        result = generate_fixed_presentation(self.report)
        presentation = Presentation(BytesIO(result.content))
        self.assertIn('Example Customer', presentation.slides[0].shapes[0].text)
        audience = '\n'.join(shape.text for shape in presentation.slides[3].shapes if shape.has_text_frame)
        self.assertIn('帳戶共0個', audience)
        method = '\n'.join(shape.text for shape in presentation.slides[4].shapes if shape.has_text_frame)
        self.assertIn('2027/99/99~2020/01/01', method)
        self.assertIn('寄送-5封', method)
        template, _ = load_template()
        with ZipFile(BytesIO(template)) as original, ZipFile(BytesIO(result.content)) as output:
            for page in (2, 7, 8, 29):
                name = f'ppt/slides/slide{page}.xml'
                self.assertEqual(original.read(name), output.read(name))
            # 原第 26 頁只允許把 [final] 換成來源值，其餘內容與範本相同。
            expected = original.read('ppt/slides/slide26.xml').decode('utf-8').replace('[final]', 'Example')
            self.assertEqual(ET.tostring(ET.fromstring(expected.encode('utf-8')), method='c14n'),
                             ET.tostring(ET.fromstring(output.read('ppt/slides/slide26.xml')), method='c14n'))
        self.assertTrue(result.intermediate)
        self.assertEqual(result.warnings, ())

    def test_summary_all_nine_entries_are_source_values(self):
        result = generate_fixed_presentation(self.report)
        values = self.summary_values(result.content)
        self.assertEqual(values['總受測人數'], '0')
        self.assertEqual(values['每人受測郵件數量'], '-5')
        self.assertEqual(values['總寄發釣魚郵件封數'], '99')
        for label, expected in (
            ('信件開啟-人數比例', '60%(3/5)'), ('連結點選-人數比例', '40%(3/5)'),
            ('附件開啟-人數比例', '60%(3/5)'), ('信件開啟-次數比例', '36%(9/25)'),
            ('連結點選-次數比例', '24%(6/25)'), ('附件開啟-次數比例', '16%(4/25)'),
        ):
            self.assertEqual(values[label], expected)

    def test_partial_numerator_renders_empty_slot_and_warning(self):
        rates = dict(self.report.people_rates)
        rates['access'] = SourceRate(SourceValue('60%'), SourceValue(None), SourceValue('5'))
        missing = (MissingItem('people_rates.access.numerator', 'not_found'),)
        report = replace(self.report, people_rates=rates, missing_items=missing)
        result = generate_fixed_presentation(report, self.confirmation(report))
        self.assertEqual(self.summary_values(result.content)['信件開啟-人數比例'], '60%(/5)')
        self.assertEqual(result.warnings, missing)

    def test_partial_percentage_and_denominator_render_without_invention(self):
        for percentage, numerator, denominator, expected in (
            (None, '3', '5', '(3/5)'), ('60%', '3', None, '60%(3/)'),
            ('60%', None, None, '60%'), (None, None, None, ''),
            (' 3.14％ ', '99', '0', ' 3.14％ (99/0)'),
        ):
            with self.subTest(expected=expected):
                self.assertEqual(_rate(SourceRate(SourceValue(percentage), SourceValue(numerator),
                                                 SourceValue(denominator))), expected)

    def test_missing_unconfirmed_or_stale_confirmation_rejected(self):
        report = replace(self.report, missing_items=(MissingItem('customer_name', 'empty'),),
                         values={**self.report.values, 'customer_name': SourceValue(None)})
        with self.assertRaisesRegex(ValueError, 'missing_confirmation_required'):
            generate_fixed_presentation(report)
        confirmation = replace(self.confirmation(report), parse_revision='stale')
        with self.assertRaisesRegex(ValueError, 'missing_confirmation_required'):
            generate_fixed_presentation(report, confirmation)

    def test_confirmed_missing_text_and_picture_clear_old_values(self):
        missing = (MissingItem('customer_name', 'empty'), MissingItem('person_count', 'empty'),
                   MissingItem('figures.7', 'not_found'))
        report = replace(self.report,
                         values={**self.report.values, 'customer_name': SourceValue(None), 'person_count': SourceValue(None)},
                         figures={key: value for key, value in self.report.figures.items() if key != 7},
                         missing_items=missing)
        result = generate_fixed_presentation(report, self.confirmation(report))
        presentation = Presentation(BytesIO(result.content))
        cover = presentation.slides[0].shapes[0]
        self.assertEqual(cover.text_frame.paragraphs[0].text, '')
        audience = '\n'.join(shape.text for shape in presentation.slides[3].shapes if shape.has_text_frame)
        self.assertIn('帳戶共個', audience)
        self.assertEqual(self.summary_values(result.content)['總受測人數'], '')
        self.assertFalse(any(shape.shape_type == 13 for shape in presentation.slides[12].shapes))
        self.assertIn('測試信件之信件開啟率分佈圖', '\n'.join(shape.text for shape in presentation.slides[12].shapes if shape.has_text_frame))
        self.assertEqual(result.warnings, missing)

    def test_all_fixed_values_and_figures_missing_can_be_confirmed_blank(self):
        missing = [MissingItem(key, 'not_found') for key in self.report.values]
        rates = {}
        for key in ('access', 'click', 'file'):
            rates[key] = SourceRate(SourceValue(None), SourceValue(None), SourceValue(None))
            for category in ('people_rates', 'message_rates'):
                for component in ('percentage', 'numerator', 'denominator'):
                    missing.append(MissingItem(f'{category}.{key}.{component}', 'not_found'))
        missing.extend(MissingItem(f'figures.{number}', 'not_found') for number in range(1, 13))
        report = replace(self.report, values={key: SourceValue(None) for key in self.report.values},
                         people_rates=rates, message_rates=rates, figures={}, missing_items=tuple(missing))
        result = generate_fixed_presentation(report, self.confirmation(report))
        presentation = Presentation(BytesIO(result.content))
        self.assertTrue(all(paragraph.text == '' for paragraph in presentation.slides[0].shapes[0].text_frame.paragraphs))
        self.assertTrue(all(value == '' for label, value in self.summary_values(result.content).items() if label != '項目'))
        for slide in list(presentation.slides)[12:24]:
            self.assertFalse(any(shape.shape_type == 13 for shape in slide.shapes))
        self.assertEqual(result.warnings, tuple(missing))

    def test_images_mapped_original_bytes_centered_and_not_cropped(self):
        result = generate_fixed_presentation(self.report)
        template, manifest = load_template()
        before = Presentation(BytesIO(template))
        after = Presentation(BytesIO(result.content))
        for number in range(1, 13):
            role = manifest['roles'][f'figure_{number:02d}']
            old_slide = next(slide for slide in before.slides if str(slide.part.partname).lstrip('/') == role['part'])
            new_slide = next(slide for slide in after.slides if str(slide.part.partname).lstrip('/') == role['part'])
            old_shape = next(shape for shape in old_slide.shapes if str(shape.shape_id) == role['shape_id'])
            new_shape = next(shape for shape in new_slide.shapes if str(shape.shape_id) == role['shape_id'])
            figure = self.report.figures[number]
            self.assertEqual(new_shape.image.blob, figure.content)
            self.assertLessEqual(new_shape.width, old_shape.width)
            self.assertLessEqual(new_shape.height, old_shape.height)
            self.assertLessEqual(abs((new_shape.left * 2 + new_shape.width) - (old_shape.left * 2 + old_shape.width)), 1)
            self.assertLessEqual(abs((new_shape.top * 2 + new_shape.height) - (old_shape.top * 2 + old_shape.height)), 1)
            self.assertAlmostEqual(new_shape.width / new_shape.height, figure.width / figure.height, places=5)
            self.assertEqual((new_shape.crop_left, new_shape.crop_right, new_shape.crop_top, new_shape.crop_bottom), (0, 0, 0, 0))

    def test_run_properties_including_shadows_unchanged(self):
        result = generate_fixed_presentation(self.report)
        template, _ = load_template()
        namespace = {'a': 'http://schemas.openxmlformats.org/drawingml/2006/main'}
        with ZipFile(BytesIO(template)) as original, ZipFile(BytesIO(result.content)) as output:
            for page in (1, 4, 5, 12):
                before = ET.fromstring(original.read(f'ppt/slides/slide{page}.xml'))
                after = ET.fromstring(output.read(f'ppt/slides/slide{page}.xml'))
                for path in ('.//a:rPr', './/a:pPr', './/a:outerShdw'):
                    self.assertEqual([ET.tostring(node, method='c14n') for node in before.findall(path, namespace)],
                                     [ET.tostring(node, method='c14n') for node in after.findall(path, namespace)])

    def test_all_unmodified_package_parts_byte_identical(self):
        template, manifest = load_template()
        result = generate_fixed_presentation(self.report)
        changed = {'[Content_Types].xml'}
        for role_name, role in manifest['roles'].items():
            if role_name == 'mail_list':
                continue
            changed.add(role['part'])
            if role_name.startswith('figure_'):
                folder, name = role['part'].rsplit('/', 1)
                changed.add(f'{folder}/_rels/{name}.rels')
        with ZipFile(BytesIO(template)) as original, ZipFile(BytesIO(result.content)) as output:
            for name in original.namelist():
                if name not in changed and not name.startswith('ppt/media/'):
                    self.assertEqual(original.read(name), output.read(name), name)

    def test_images_on_unmodified_slides_not_affected_by_media_reuse(self):
        template, _ = load_template()
        result = generate_fixed_presentation(self.report)
        original = Presentation(BytesIO(template))
        output = Presentation(BytesIO(result.content))
        for page in (2, 3, 6, 9, 10, 11, 25, 28):
            before = [shape.image.blob for shape in original.slides[page - 1].shapes if shape.shape_type == 13]
            after = [shape.image.blob for shape in output.slides[page - 1].shapes if shape.shape_type == 13]
            self.assertEqual(before, after, page)

    def test_source_newlines_are_real_breaks_and_whitespace_retained(self):
        report = replace(self.report, values={**self.report.values,
                         'customer_name': SourceValue('  Example\nCustomer  ')})
        result = generate_fixed_presentation(report)
        presentation = Presentation(BytesIO(result.content))
        paragraph = presentation.slides[0].shapes[0].text_frame.paragraphs[0]
        self.assertEqual(paragraph.text.replace('\v', '\n'), '  Example\nCustomer  ')
        self.assertEqual(len(paragraph._p.findall(qn('a:br'))), 1)

    def test_source_template_tokens_are_preserved_in_cover_and_method(self):
        values = {
            'customer_name': 'ACME [project_name]',
            'project_name': '[doc_name]',
            'doc_name': '[customer_name]',
            'start_date': '[end_date]',
            'end_date': '[mtmpl_count]',
            'mtmpl_count': '[start_date]',
        }
        report = replace(self.report, values={**self.report.values,
            **{key: SourceValue(value) for key, value in values.items()}})
        result = generate_fixed_presentation(report)
        presentation = Presentation(BytesIO(result.content))
        paragraphs = presentation.slides[0].shapes[0].text_frame.paragraphs
        self.assertEqual([paragraph.text for paragraph in paragraphs],
                         [values[key] for key in ('customer_name', 'project_name', 'doc_name')])
        method = '\n'.join(shape.text for shape in presentation.slides[4].shapes if shape.has_text_frame)
        self.assertIn('[end_date]~[mtmpl_count]', method)
        self.assertIn('寄送[start_date]封', method)
        self.assertEqual(self.summary_values(result.content)['每人受測郵件數量'], '[start_date]')
        self.assertTrue(all(report.values[key].text == value for key, value in values.items()))

    def test_wrapped_cover_is_allowed_without_changing_font_size(self):
        report = replace(self.report, values={**self.report.values,
                         'customer_name': SourceValue('範例客戶公司名稱' * 4)})
        result = generate_fixed_presentation(report)
        presentation = Presentation(BytesIO(result.content))
        paragraph = presentation.slides[0].shapes[0].text_frame.paragraphs[0]
        self.assertEqual(paragraph.text, '範例客戶公司名稱' * 4)
        self.assertEqual(paragraph.runs[0].font.size.pt, 32)

    def test_missing_layout_font_is_explicit_error(self):
        with patch('backend.core.report_presentation_generator.Path.is_file', return_value=False):
            with self.assertRaisesRegex(PresentationGenerationError, 'layout_font_unavailable'):
                generate_fixed_presentation(self.report)

    def test_partial_report_and_undeclared_missing_refused(self):
        partial = parse_docx(document_bytes(synthetic_document()))
        with self.assertRaisesRegex(PresentationGenerationError, 'incomplete_report'):
            generate_fixed_presentation(partial)
        for report in (
            replace(self.report, figures={}),
            replace(self.report, values={**self.report.values, 'person_count': SourceValue(None)}),
            replace(self.report, people_rates={**self.report.people_rates,
                'access': SourceRate(SourceValue(None), SourceValue('1'), SourceValue('2'))}),
        ):
            with self.subTest(report_type='undeclared'), self.assertRaisesRegex(PresentationGenerationError, 'incomplete_report'):
                generate_fixed_presentation(report)

    def test_unknown_contract_or_unavailable_template_refused(self):
        with self.assertRaisesRegex(ValueError, 'unsupported_contract'):
            generate_fixed_presentation(replace(self.report, contract_version=999))
        with patch('backend.core.report_presentation_generator.load_template', side_effect=TemplateUnavailable('template_unavailable')):
            with self.assertRaises(TemplateUnavailable):
                generate_fixed_presentation(self.report)

    def test_long_cover_and_summary_fail_without_truncating(self):
        for target, value in (('customer_name', '超長名稱' * 200), ('person_count', '9' * 1000)):
            report = replace(self.report, values={**self.report.values, target: SourceValue(value)})
            with self.subTest(target=target), self.assertRaisesRegex(PresentationGenerationError, 'text_overflow') as raised:
                generate_fixed_presentation(report)
            self.assertIsNotNone(raised.exception.target)
            self.assertEqual(report.values[target].text, value)

    def test_missing_or_duplicated_token_refused(self):
        template, _ = load_template()
        presentation = Presentation(BytesIO(template))
        cover = presentation.slides[0].shapes[0]
        with self.assertRaisesRegex(PresentationGenerationError, 'template_target_mismatch'):
            _replace_token(cover, '[absent]', 'test')
        cover.text_frame.paragraphs[1].runs[0].text = '[customer_name]'
        with self.assertRaisesRegex(PresentationGenerationError, 'template_target_mismatch'):
            _replace_token(cover, '[customer_name]', 'test')

    def test_batch_tokens_in_same_paragraph_across_runs_preserve_source(self):
        template, _ = load_template()
        cover = Presentation(BytesIO(template)).slides[0].shapes[0]
        cover.text_frame.clear()
        paragraph = cover.text_frame.paragraphs[0]
        for text in ('[customer_', 'name] | [project_', 'name] | [doc_name]'):
            paragraph.add_run().text = text
        _replace_tokens(cover, {'[customer_name]': ' [project_name]\nline ',
                               '[project_name]': '[customer_name]', '[doc_name]': '[project_name]'})
        self.assertEqual(paragraph.text.replace('\v', '\n'),
                         ' [project_name]\nline  | [customer_name] | [project_name]')

    def test_batch_tokens_validate_all_targets_before_mutation(self):
        template, _ = load_template()
        for invalid in ('missing', 'duplicate'):
            with self.subTest(invalid=invalid):
                cover = Presentation(BytesIO(template)).slides[0].shapes[0]
                if invalid == 'duplicate':
                    cover.text_frame.paragraphs[2].runs[0].text = '[project_name]'
                before = cover.text
                replacements = {'[customer_name]': 'changed',
                                '[absent]' if invalid == 'missing' else '[project_name]': 'changed'}
                with self.assertRaisesRegex(PresentationGenerationError, 'template_target_mismatch'):
                    _replace_tokens(cover, replacements)
                self.assertEqual(cover.text, before)

    def test_jpeg_and_tall_image_keep_original_ratio(self):
        stream = BytesIO()
        Image.new('RGB', (30, 90)).save(stream, format='JPEG')
        content = stream.getvalue()
        figure = replace(self.report.figures[7], content=content, format='JPEG', width=30, height=90, sha256=sha256(content).hexdigest())
        report = replace(self.report, figures={**self.report.figures, 7: figure})
        result = generate_fixed_presentation(report)
        presentation = Presentation(BytesIO(result.content))
        picture = next(shape for shape in presentation.slides[12].shapes if shape.shape_type == 13)
        self.assertEqual(picture.image.blob, content)
        self.assertAlmostEqual(picture.width / picture.height, 1 / 3, places=5)

    def test_source_image_tampering_refused(self):
        figure = replace(self.report.figures[7], sha256='incorrect')
        report = replace(self.report, figures={**self.report.figures, 7: figure})
        with self.assertRaisesRegex(PresentationGenerationError, 'invalid_source_image'):
            generate_fixed_presentation(report)

    def test_original_report_and_template_unmodified(self):
        template, _ = load_template()
        before = sha256(template).hexdigest()
        generate_fixed_presentation(self.report)
        self.assertEqual(sha256(load_template()[0]).hexdigest(), before)
        self.assertEqual(self.report.values['customer_name'].text, 'Example Customer')

    def conclusion_runs(self, content):
        presentation = Presentation(BytesIO(content))
        shape = next(shape for shape in presentation.slides[25].shapes
                     if shape.has_text_frame and '類型信件較容易引起同仁注意' in shape.text_frame.text)
        return shape, [run for paragraph in shape.text_frame.paragraphs for run in paragraph.runs]

    def test_final_filled_in_red_run_only(self):
        result = generate_fixed_presentation(self.report)
        shape, runs = self.conclusion_runs(result.content)
        self.assertNotIn('[final]', shape.text_frame.text)
        self.assertIn('「Example」類型信件', shape.text_frame.text)
        filled = [run for run in runs if run.text == 'Example']
        self.assertEqual(len(filled), 1)
        self.assertEqual(str(filled[0].font.color.rgb), 'FF0000')
        self.assertTrue(all(run.font.color.type is None for run in runs if run is not filled[0]))

    def test_confirmed_missing_final_left_blank(self):
        missing = (MissingItem('final', 'no_opens'),)
        report = replace(self.report, values={**self.report.values, 'final': SourceValue(None)}, missing_items=missing)
        with self.assertRaisesRegex(ValueError, 'missing_confirmation_required'):
            generate_fixed_presentation(report)
        result = generate_fixed_presentation(report, self.confirmation(report))
        shape, _ = self.conclusion_runs(result.content)
        self.assertIn('「」類型信件', shape.text_frame.text)
        self.assertEqual(result.warnings, missing)

    def test_unreported_missing_final_refused(self):
        report = replace(self.report, values={**self.report.values, 'final': SourceValue(None)})
        with self.assertRaisesRegex(PresentationGenerationError, 'incomplete_report') as raised:
            generate_fixed_presentation(report)
        self.assertEqual(raised.exception.target, 'final')

    def test_long_final_fails_without_truncating(self):
        value = '、'.join(['很長的郵件種類名稱'] * 40)
        report = replace(self.report, values={**self.report.values, 'final': SourceValue(value)})
        with self.assertRaisesRegex(PresentationGenerationError, 'text_overflow') as raised:
            generate_fixed_presentation(report)
        self.assertEqual(raised.exception.target, 'conclusion')
