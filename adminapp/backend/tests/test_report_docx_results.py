import unittest
import copy
from io import BytesIO
from hashlib import sha256
from dataclasses import replace
from unittest.mock import patch
from zipfile import ZipFile

from PIL import Image
from docx.enum.style import WD_STYLE_TYPE
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from backend.core.report_docx_parser import parse_docx, parse_report_docx, DocumentError
from backend.core.report_docx_results import FIGURE_TITLES
from backend.core.report_presentation_contract import DEFAULT_LIMITS, require_confirmation, MissingConfirmation
from backend.tests.test_report_docx_parser import synthetic_document, document_bytes, rewrite_package


def add_statistics(document):
    for heading, action, rate in (
        ('信件開啟誘騙成功率', '開啟測試信件', '60'),
        ('連結點選誘騙成功率', '點選測試信件內連結', '40'),
        ('附件開啟誘騙成功率', '開啟測試信件內附件', '60'),
    ):
        document.add_heading(heading, level=2)
        document.add_paragraph(f'本次受測人數總計5人，其中{action}之受測者共計有3人，誘騙成功比率為{rate}%。')
    document.add_heading('信件開啟、連結點選及附件開啟統計', level=2)
    document.add_paragraph(
        '本次電子郵件警覺性測試作業共有5個受測者，並且發送出25封測試信件。'
        '其中9封測試信件曾經被受測者開啟，計總測試信件之36%；'
        '其中6封測試信件內連結曾經被受測者點選，計總測試信件之24%；'
        '其中4封測試信件內附件曾經被受測者開啟，計總測試信件之16%。')


def add_figures(document):
    images = {}
    for figure, title in FIGURE_TITLES.items():
        stream = BytesIO()
        Image.new('RGB', (40 + figure, 30), (figure * 10, 30, 120)).save(stream, format='PNG')
        images[figure] = stream.getvalue()
        document.add_paragraph().add_run().add_picture(BytesIO(images[figure]))
        document.add_paragraph(f'圖{figure} {title}', style='Caption')
    return images


class StatisticsTests(unittest.TestCase):
    def test_full_report_entry_point_and_partial_compatibility(self):
        document = synthetic_document()
        add_statistics(document)
        add_figures(document)
        data = document_bytes(document)
        full = parse_report_docx(data)
        self.assertEqual(len(full.figures), 12)
        self.assertEqual(len(full.people_rates), 3)
        self.assertEqual(len(full.message_rates), 3)
        self.assertEqual(parse_docx(data).figures, {})

    def test_six_rates(self):
        document = synthetic_document()
        add_statistics(document)
        add_figures(document)
        report = parse_docx(document_bytes(document), include_results=True)
        self.assertEqual([rate.percentage.text for rate in report.people_rates.values()], ['60%', '40%', '60%'])
        self.assertEqual([rate.percentage.text for rate in report.message_rates.values()], ['36%', '24%', '16%'])
        self.assertEqual(report.message_rates['file'].denominator.text, '25')
        self.assertEqual(report.missing_items, ())

    def test_no_calculation_or_table_fallback(self):
        document = synthetic_document()
        add_statistics(document)
        add_figures(document)
        paragraph = next(paragraph for paragraph in document.paragraphs if paragraph.text.startswith('本次受測人數總計'))
        paragraph.text = '本次受測人數總計0人，其中開啟測試信件之受測者共計有99人，誘騙成功比率為3.14%。'
        report = parse_docx(document_bytes(document), include_results=True)
        rate = report.people_rates['access']
        self.assertEqual((rate.percentage.text, rate.numerator.text, rate.denominator.text), ('3.14%', '99', '0'))

    def test_missing_one_component_preserves_others(self):
        document = synthetic_document()
        add_statistics(document)
        add_figures(document)
        paragraph = next(paragraph for paragraph in document.paragraphs if paragraph.text.startswith('本次受測人數總計'))
        paragraph.text = paragraph.text.replace('比率為60%', '比率未提供')
        report = parse_docx(document_bytes(document), include_results=True)
        self.assertIsNone(report.people_rates['access'].percentage.text)
        self.assertEqual(report.people_rates['access'].numerator.text, '3')
        self.assertEqual([item.target for item in report.missing_items], ['people_rates.access.percentage'])

    def test_duplicate_section_is_ambiguous(self):
        document = synthetic_document()
        add_statistics(document)
        add_figures(document)
        document.add_heading('信件開啟誘騙成功率', level=2)
        document.add_paragraph('本次受測人數總計10人，誘騙成功比率為1%。')
        report = parse_docx(document_bytes(document), include_results=True)
        self.assertEqual(len(report.missing_items), 3)
        self.assertTrue(all(item.reason == 'ambiguous' for item in report.missing_items))

    def test_run_splits_whitespace_fullwidth_percentage_preserved(self):
        document = synthetic_document()
        add_statistics(document)
        add_figures(document)
        paragraph = next(paragraph for paragraph in document.paragraphs if paragraph.text.startswith('本次受測人數總計'))
        paragraph.clear()
        for text in ('本次受測人數總計', ' 0 ', '人，其中開啟測試信件之受測者共',
                     '計有', ' 99 ', '人，誘騙成功比率為', ' 3.\n14％', '。'):
            paragraph.add_run(text)
        rate = parse_docx(document_bytes(document), include_results=True).people_rates['access']
        self.assertEqual((rate.percentage.text, rate.numerator.text, rate.denominator.text),
                         (' 3.\n14％', ' 99 ', ' 0 '))

    def test_missing_denominator_does_not_use_table_or_other_section(self):
        document = synthetic_document()
        add_statistics(document)
        add_figures(document)
        paragraph = next(paragraph for paragraph in document.paragraphs if paragraph.text.startswith('本次受測人數總計'))
        paragraph.text = paragraph.text.replace('本次受測人數總計5人，', '')
        report = parse_docx(document_bytes(document), include_results=True)
        self.assertIsNone(report.people_rates['access'].denominator.text)
        self.assertEqual(report.people_rates['access'].percentage.text, '60%')
        self.assertEqual([item.target for item in report.missing_items], ['people_rates.access.denominator'])

    def test_message_missing_denominator_affects_three_rates_only(self):
        document = synthetic_document()
        add_statistics(document)
        add_figures(document)
        paragraph = next(paragraph for paragraph in document.paragraphs if '發送出25封' in paragraph.text)
        paragraph.text = paragraph.text.replace('並且發送出25封測試信件。', '')
        report = parse_docx(document_bytes(document), include_results=True)
        self.assertEqual(len(report.missing_items), 3)
        self.assertTrue(all(item.target.endswith('.denominator') for item in report.missing_items))
        self.assertEqual(report.message_rates['file'].numerator.text, '4')

    def test_message_missing_percentage_keeps_count(self):
        document = synthetic_document()
        add_statistics(document)
        add_figures(document)
        paragraph = next(paragraph for paragraph in document.paragraphs if '發送出25封' in paragraph.text)
        paragraph.text = paragraph.text.replace('計總測試信件之24%', '比例未提供')
        report = parse_docx(document_bytes(document), include_results=True)
        self.assertEqual([item.target for item in report.missing_items], ['message_rates.click.percentage'])
        self.assertEqual(report.message_rates['click'].numerator.text, '6')

    def test_toc_headings_and_captions_excluded(self):
        document = synthetic_document()
        document.styles.add_style('TOC 1', WD_STYLE_TYPE.PARAGRAPH)
        document.add_paragraph('一、信件開啟誘騙成功率', style='TOC 1')
        for figure, title in FIGURE_TITLES.items():
            document.add_paragraph(f'圖{figure} {title}', style='TOC 1')
        add_statistics(document)
        add_figures(document)
        report = parse_docx(document_bytes(document), include_results=True)
        self.assertEqual(report.missing_items, ())

    def test_duplicate_value_is_missing_not_first_match(self):
        document = synthetic_document()
        add_statistics(document)
        add_figures(document)
        paragraph = next(paragraph for paragraph in document.paragraphs if paragraph.text.startswith('本次受測人數總計'))
        paragraph.text += '另列誘騙成功比率為99%。'
        report = parse_docx(document_bytes(document), include_results=True)
        self.assertEqual([(item.target, item.reason) for item in report.missing_items],
                         [('people_rates.access.percentage', 'ambiguous')])

    def test_missing_section_only_marks_that_section(self):
        document = synthetic_document()
        add_statistics(document)
        add_figures(document)
        paragraph = next(paragraph for paragraph in document.paragraphs if paragraph.text == '連結點選誘騙成功率')
        paragraph.text = 'Unknown title'
        report = parse_docx(document_bytes(document), include_results=True)
        self.assertEqual(len(report.missing_items), 3)
        self.assertTrue(all(item.target.startswith('people_rates.click.') for item in report.missing_items))

    def test_section_split_paragraphs_and_numbered_heading(self):
        document = synthetic_document()
        add_statistics(document)
        add_figures(document)
        heading = next(paragraph for paragraph in document.paragraphs if paragraph.text == '信件開啟誘騙成功率')
        heading.text = '一、信件開啟誘騙成功率'
        paragraph = next(paragraph for paragraph in document.paragraphs if paragraph.text.startswith('本次受測人數總計'))
        second = copy.deepcopy(paragraph._p)
        paragraph._p.addnext(second)
        paragraph.text = '本次受測人數總計5人，其中開啟測試信件之受測者共計有3人，'
        from docx.text.paragraph import Paragraph
        Paragraph(second, paragraph._parent).text = '誘騙成功比率為60%。'
        self.assertEqual(parse_docx(document_bytes(document), include_results=True).missing_items, ())

    def test_result_component_length_limit(self):
        document = synthetic_document()
        add_statistics(document)
        add_figures(document)
        paragraph = next(paragraph for paragraph in document.paragraphs if paragraph.text.startswith('本次受測人數總計'))
        paragraph.text = paragraph.text.replace('為60%', '為' + '9' * 2001 + '%')
        with self.assertRaisesRegex(DocumentError, '^resource_limit$'):
            parse_docx(document_bytes(document), include_results=True)

    def test_thousands_separators_preserved(self):
        document = synthetic_document()
        add_statistics(document)
        add_figures(document)
        paragraph = next(paragraph for paragraph in document.paragraphs if paragraph.text.startswith('本次受測人數總計'))
        paragraph.text = paragraph.text.replace('總計5人', '總計1,234人').replace('有3人', '有1,200人')
        report = parse_report_docx(document_bytes(document))
        self.assertEqual(report.people_rates['access'].denominator.text, '1,234')
        self.assertEqual(report.people_rates['access'].numerator.text, '1,200')

    def test_style_inheritance_cycle_does_not_hang(self):
        document = synthetic_document()
        add_statistics(document)
        add_figures(document)
        first = document.styles.add_style('SyntheticCycleA', WD_STYLE_TYPE.PARAGRAPH)
        second = document.styles.add_style('SyntheticCycleB', WD_STYLE_TYPE.PARAGRAPH)
        first.base_style = second
        second.base_style = first
        paragraph = next(paragraph for paragraph in document.paragraphs if paragraph.text.startswith('本次受測人數總計'))
        paragraph.style = first
        report = parse_report_docx(document_bytes(document))
        self.assertTrue(any(item.target.startswith('people_rates.access.') for item in report.missing_items))


class FigureTests(unittest.TestCase):
    def make_document(self):
        document = synthetic_document()
        add_statistics(document)
        images = add_figures(document)
        return document, images

    def caption(self, document, figure):
        return next(paragraph for paragraph in document.paragraphs if paragraph.text == f'圖{figure} {FIGURE_TITLES[figure]}')

    def missing_for(self, report, figure):
        return [(item.target, item.reason) for item in report.missing_items if item.target == f'figures.{figure}']

    def test_twelve_original_images(self):
        document = synthetic_document()
        add_statistics(document)
        images = add_figures(document)
        report = parse_docx(document_bytes(document), include_results=True)
        self.assertEqual(set(report.figures), set(range(1, 13)))
        for figure, content in images.items():
            self.assertEqual(report.figures[figure].content, content)
            self.assertEqual(report.figures[figure].sha256, sha256(content).hexdigest())
        self.assertEqual(report.missing_items, ())

    def test_caption_without_display_number_supported(self):
        document, _ = self.make_document()
        for figure, title in FIGURE_TITLES.items():
            self.caption(document, figure).text = title
        self.assertEqual(parse_docx(document_bytes(document), include_results=True).missing_items, ())

    def test_field_number_and_run_split(self):
        document, _ = self.make_document()
        caption = self.caption(document, 7)
        caption.text = '圖'
        field = OxmlElement('w:fldSimple')
        field.set(qn('w:instr'), 'SEQ 圖 \\* ARABIC')
        run = OxmlElement('w:r')
        value = OxmlElement('w:t')
        value.text = '7'
        run.append(value)
        field.append(run)
        caption._p.append(field)
        caption.add_run(' 測試信件之')
        caption.add_run('信件開啟率分佈圖')
        self.assertIn(7, parse_docx(document_bytes(document), include_results=True).figures)

    def test_sequence_field_without_cached_number(self):
        document, _ = self.make_document()
        caption = self.caption(document, 7)
        caption.text = '圖'
        field = OxmlElement('w:fldSimple')
        field.set(qn('w:instr'), 'SEQ 圖 \\* ARABIC')
        caption._p.append(field)
        caption.add_run(FIGURE_TITLES[7])
        self.assertIn(7, parse_report_docx(document_bytes(document)).figures)

    def test_float_anchor_not_silently_treated_as_inline(self):
        document, _ = self.make_document()
        image = self.caption(document, 7)._p.getprevious()
        inline = image.find('.//' + qn('wp:inline'))
        inline.tag = qn('wp:anchor')
        report = parse_report_docx(document_bytes(document))
        self.assertEqual(self.missing_for(report, 7), [('figures.7', 'unsupported_image_layout')])

    def test_unrelated_figures_thirteen_to_fifteen_ignored(self):
        document, _ = self.make_document()
        for number in (13, 14, 15):
            document.add_paragraph()._p.append(OxmlElement('w:object'))
            document.add_paragraph(f'圖{number} 額外排行圖')
        report = parse_report_docx(document_bytes(document))
        self.assertEqual(report.missing_items, ())
        self.assertEqual(len(report.figures), 12)

    def test_original_source_and_public_template_not_modified(self):
        document, _ = self.make_document()
        data = document_bytes(document)
        before = sha256(data).hexdigest()
        report = parse_report_docx(data)
        self.assertEqual(sha256(data).hexdigest(), before)
        self.assertEqual(report.source_sha256, before)

    def test_caption_split_over_paragraphs_and_page_break(self):
        document, _ = self.make_document()
        caption = self.caption(document, 7)
        caption.text = '圖7'
        following = OxmlElement('w:p')
        caption._p.addnext(following)
        from docx.text.paragraph import Paragraph
        Paragraph(following, caption._parent).text = FIGURE_TITLES[7]
        gap = OxmlElement('w:p')
        caption._p.addprevious(gap)
        run = OxmlElement('w:r')
        page_break = OxmlElement('w:br')
        page_break.set(qn('w:type'), 'page')
        run.append(page_break)
        gap.append(run)
        self.assertIn(7, parse_docx(document_bytes(document), include_results=True).figures)

    def test_missing_image_is_not_replaced_by_next(self):
        document, _ = self.make_document()
        caption = self.caption(document, 7)
        image = caption._p.getprevious()
        image.getparent().remove(image)
        report = parse_docx(document_bytes(document), include_results=True)
        self.assertEqual(self.missing_for(report, 7), [('figures.7', 'not_found')])
        self.assertIn(8, report.figures)

    def test_duplicate_caption_is_ambiguous(self):
        document, _ = self.make_document()
        document.add_paragraph(f'圖7 {FIGURE_TITLES[7]}')
        report = parse_docx(document_bytes(document), include_results=True)
        self.assertEqual(self.missing_for(report, 7), [('figures.7', 'ambiguous')])

    def test_two_images_are_ambiguous(self):
        document, images = self.make_document()
        image = self.caption(document, 7)._p.getprevious()
        from docx.text.paragraph import Paragraph
        Paragraph(image, document._body).add_run().add_picture(BytesIO(images[8]))
        report = parse_docx(document_bytes(document), include_results=True)
        self.assertEqual(self.missing_for(report, 7), [('figures.7', 'ambiguous')])

    def test_images_on_both_sides_without_other_owner_are_ambiguous(self):
        document, images = self.make_document()
        document.add_paragraph().add_run().add_picture(BytesIO(images[1]))
        report = parse_report_docx(document_bytes(document))
        self.assertEqual(self.missing_for(report, 12), [('figures.12', 'ambiguous')])

    def test_caption_before_single_image_supported(self):
        document, _ = self.make_document()
        caption = self.caption(document, 7)
        image = caption._p.getprevious()
        caption._p.addnext(image)
        separator = OxmlElement('w:p')
        image.addnext(separator)
        from docx.text.paragraph import Paragraph
        Paragraph(separator, document._body).text = 'Next figure description'
        report = parse_report_docx(document_bytes(document))
        self.assertIn(7, report.figures)

    def test_cropped_rotated_flipped_images_report_effect(self):
        for effect in ('crop', 'rot', 'flipH'):
            with self.subTest(effect=effect):
                document, _ = self.make_document()
                image = self.caption(document, 7)._p.getprevious()
                if effect == 'crop':
                    fill = image.find('.//' + qn('pic:blipFill'))
                    crop = OxmlElement('a:srcRect')
                    crop.set('l', '1000')
                    fill.append(crop)
                else:
                    image.find('.//' + qn('a:xfrm')).set(effect, '60000' if effect == 'rot' else '1')
                report = parse_docx(document_bytes(document), include_results=True)
                self.assertEqual(self.missing_for(report, 7), [('figures.7', 'unsupported_image_effect')])

    def test_number_title_conflict_is_not_guessed(self):
        document, _ = self.make_document()
        self.caption(document, 7).text = f'圖99 {FIGURE_TITLES[7]}'
        report = parse_docx(document_bytes(document), include_results=True)
        self.assertEqual(self.missing_for(report, 7), [('figures.7', 'caption_number_mismatch')])

    def test_jpeg_original_bytes(self):
        document, _ = self.make_document()
        image = self.caption(document, 7)._p.getprevious()
        image.getparent().remove(image)
        stream = BytesIO()
        Image.new('RGB', (40, 30)).save(stream, format='JPEG')
        new_image = document.add_paragraph()
        new_image.add_run().add_picture(BytesIO(stream.getvalue()))
        self.caption(document, 7)._p.addprevious(new_image._p)
        report = parse_docx(document_bytes(document), include_results=True)
        self.assertEqual(report.figures[7].content, stream.getvalue())
        self.assertEqual(report.figures[7].format, 'JPEG')

    def test_external_image_not_fetched(self):
        document, _ = self.make_document()
        image = self.caption(document, 7)._p.getprevious()
        relationship_id = document.part.relate_to('https://example.invalid/figure.png',
            'http://schemas.openxmlformats.org/officeDocument/2006/relationships/image', is_external=True)
        blip = image.find('.//' + qn('a:blip'))
        del blip.attrib[qn('r:embed')]
        blip.set(qn('r:link'), relationship_id)
        with patch('socket.socket', side_effect=AssertionError('network forbidden')):
            report = parse_docx(document_bytes(document), include_results=True)
        self.assertEqual(self.missing_for(report, 7), [('figures.7', 'external_image')])

    def test_unsupported_and_broken_image_only_mark_target(self):
        for content in (b'not a PNG', b'unsupported WMF'):
            document, _ = self.make_document()
            image = self.caption(document, 7)._p.getprevious()
            relationship_id = image.find('.//' + qn('a:blip')).get(qn('r:embed'))
            target = str(document.part.rels[relationship_id].target_part.partname).lstrip('/')
            data = rewrite_package(document_bytes(document), {target: content})
            report = parse_docx(data, include_results=True)
            self.assertEqual(self.missing_for(report, 7), [('figures.7', 'unsupported_image')])
            self.assertEqual(len(report.figures), 11)

    def test_ole_chart_instead_of_image_is_missing(self):
        document, _ = self.make_document()
        image = self.caption(document, 7)._p.getprevious()
        image.clear()
        image.append(OxmlElement('w:object'))
        report = parse_docx(document_bytes(document), include_results=True)
        self.assertEqual(self.missing_for(report, 7), [('figures.7', 'unsupported_image')])

    def test_renamed_media_and_relationship_identifiers(self):
        document, _ = self.make_document()
        data = document_bytes(document)
        with ZipFile(BytesIO(data)) as archive:
            old = archive.read('word/_rels/document.xml.rels')
            xml = archive.read('word/document.xml')
            updates = {}
            removals = []
            for name in archive.namelist():
                if name.startswith('word/media/'):
                    new_name = name.replace('image', 'synthetic-renamed-')
                    updates[new_name] = archive.read(name)
                    old = old.replace(name.removeprefix('word/').encode(), new_name.removeprefix('word/').encode())
                    removals.append(name)
            old = old.replace(b'rId', b'updatedId')
            xml = xml.replace(b'rId', b'updatedId')
            updates['word/_rels/document.xml.rels'] = old
            updates['word/document.xml'] = xml
        report = parse_docx(rewrite_package(data, updates, remove=removals), include_results=True)
        self.assertEqual(report.missing_items, ())
        self.assertTrue(report.figures[1].relationship_id.startswith('updatedId'))

    def test_total_pixels_limit_and_boundary(self):
        document, _ = self.make_document()
        total = sum((40 + figure) * 30 for figure in FIGURE_TITLES)
        data = document_bytes(document)
        with self.assertRaisesRegex(DocumentError, '^resource_limit$'):
            parse_docx(data, replace(DEFAULT_LIMITS, figure_total_pixels=total - 1), include_results=True)
        self.assertEqual(len(parse_docx(data, replace(DEFAULT_LIMITS, figure_total_pixels=total), include_results=True).figures), 12)

    def test_missing_target_requires_version_bound_confirmation(self):
        document, _ = self.make_document()
        caption = self.caption(document, 7)
        caption._p.getparent().remove(caption._p)
        report = parse_docx(document_bytes(document), include_results=True)
        with self.assertRaisesRegex(ValueError, 'missing_confirmation_required'):
            require_confirmation(report, None)
        require_confirmation(report, MissingConfirmation(report.source_sha256, report.parse_revision, report.missing_items, True))