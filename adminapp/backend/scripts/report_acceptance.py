import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import time


CASES = ('normal', 'long', 'missing', 'partial', 'rows200')
BOUNDARIES = ('upload', 'entries', 'xml_depth', 'zip_entry', 'zip_total', 'zip_ratio', 'image', 'figure_pixels', 'text', 'cell', 'mail')


def build_document(case):
    from backend.tests.test_report_docx_parser import synthetic_document
    from backend.tests.test_report_docx_results import add_statistics, add_figures, refresh_opening_table

    document = synthetic_document()
    cover = document.tables[0].cell(0, 0)
    for paragraph, value in zip(cover.paragraphs, ('驗證用虛構單位', '郵件演練驗收專案', '合成服務報告')):
        paragraph.text = value
    add_statistics(document)
    add_figures(document)
    table = document.tables[2]
    table._tbl.remove(table.rows[1]._tr)
    count = 200 if case == 'rows200' else 11 if case == 'long' else 5
    for index in range(count):
        values = (f'Mail {index + 1}', '公務通知',
                  ('合成長主旨與換行資料' * 6 if case == 'long' else f'合成主旨 {index + 1}'),
                  'sender@example.invalid', '')
        for cell, value in zip(table.add_row().cells, values):
            cell.text = value
    refresh_opening_table(document)
    if case == 'missing':
        cover.paragraphs[0].text = ''
        document.tables[1].cell(1, 3).text = ''
        for paragraph in document.paragraphs:
            for drawing in list(paragraph._p.xpath('.//w:drawing')):
                drawing.getparent().remove(drawing)
    if case == 'partial':
        for paragraph in document.paragraphs:
            if '其中開啟測試信件之受測者共計' in paragraph.text:
                paragraph.text = paragraph.text.replace('共計3人', '共計人').replace('共計有3人', '共計有人')
    return document


def validate_output(report, generated):
    from io import BytesIO
    from hashlib import sha256
    from lxml import etree
    from pptx import Presentation
    from pptx.oxml.ns import qn
    from backend.core.report_presentation_contract import FIGURE_ORDER
    from backend.core.report_presentation_template import load_template

    template, manifest = load_template()
    original = Presentation(BytesIO(template))
    output = Presentation(BytesIO(generated.content))
    roles = manifest['roles']
    checks = []

    def output_slide(part):
        index = next(index for index, slide in enumerate(original.slides)
                     if str(slide.part.partname).lstrip('/') == part)
        return output.slides[index + (len(output.slides) - len(original.slides) if index > 6 else 0)]

    def target(role):
        specification = roles[role]
        slide = output_slide(specification['part'])
        return slide, next(shape for shape in slide.shapes if str(shape.shape_id) == specification['shape_id'])

    def record(number, source, role, expected, actual):
        assert expected == actual, (number, expected, actual)
        checks.append({'requirement': number, 'source': source, 'output_role': role,
                       'expected': sha256(expected).hexdigest() if isinstance(expected, bytes) else expected,
                       'actual': sha256(actual).hexdigest() if isinstance(actual, bytes) else actual, 'status': 'passed'})

    cover = target('cover')[1]
    record('1', '封面三段', 'cover', [report.values[key].text or '' for key in ('customer_name', 'project_name', 'doc_name')],
           [paragraph.text.replace('\v', '\n') for paragraph in cover.text_frame.paragraphs])
    method = target('method')[1].text
    for key in ('start_date', 'end_date', 'mtmpl_count'):
        assert report.values[key].text in method
    checks.append({'requirement': '2', 'source': '表1日期/每人信件數', 'output_role': 'method',
                   'expected': {key: report.values[key].text for key in ('start_date', 'end_date', 'mtmpl_count')},
                   'actual': method, 'status': 'passed'})
    tables = [shape.table for slide in output.slides for shape in slide.shapes
              if shape.has_table and shape.table.cell(0, 0).text == '郵件']
    expected_rows = [tuple(value.text or '' for value in row) for row in report.mail_rows]
    actual_rows = [tuple(cell.text.replace('\v', '\n') for cell in row.cells)
                   for table in tables for row in list(table.rows)[1:]]
    record('3', '表4五欄/原序', 'mail_list', expected_rows, actual_rows)
    assert all(len(table.rows) <= 6 for table in tables)
    summary = target('summary')[1].table
    values = {row.cells[0].text: row.cells[1].text for row in summary.rows}
    for label, key in (('總受測人數', 'person_count'), ('每人受測郵件數量', 'mtmpl_count'), ('總寄發釣魚郵件封數', 'total_mail_count')):
        assert values[label] == (report.values[key].text or '')
    record('4', '表1三項總數', 'summary',
           [report.values[key].text or '' for key in ('person_count', 'mtmpl_count', 'total_mail_count')],
           [values[label] for label in ('總受測人數', '每人受測郵件數量', '總寄發釣魚郵件封數')])
    for number, category, suffix in (('5', report.people_rates, '人數比例'), ('6', report.message_rates, '次數比例')):
        expected_rates = {}
        for action, label in (('access', '信件開啟'), ('click', '連結點選'), ('file', '附件開啟')):
            rate = category[action]
            percentage, numerator, denominator = [value.text or '' for value in (rate.percentage, rate.numerator, rate.denominator)]
            expected = percentage + (f'({numerator}/{denominator})' if numerator or denominator else '')
            assert values[f'{label}-{suffix}'] == expected
            expected_rates[f'{label}-{suffix}'] = expected
        record(number, suffix + '原文字組件', 'summary', expected_rates, {key: values[key] for key in expected_rates})
    for index, figure in enumerate(FIGURE_ORDER, 7):
        role = f'figure_{figure:02d}'
        specification = roles[role]
        slide = output_slide(specification['part'])
        pictures = [shape for shape in slide.shapes if shape.shape_type == 13]
        if figure in report.figures:
            picture = next(shape for shape in pictures if str(shape.shape_id) == specification['shape_id'])
            assert sha256(picture.image.blob).hexdigest() == report.figures[figure].sha256
            assert all(value == 0 for value in (picture.crop_left, picture.crop_right, picture.crop_top, picture.crop_bottom))
        else:
            assert not pictures
        checks.append({'requirement': str(index), 'source': f'圖{figure}', 'output_role': role,
                       'source_sha256': report.figures[figure].sha256 if figure in report.figures else None,
                       'actual_sha256': sha256(picture.image.blob).hexdigest() if figure in report.figures else None,
                       'output_page': next(number for number, candidate in enumerate(output.slides, 1) if candidate == slide),
                       'status': 'passed'})
    audience = target('audience')[1].text
    assert f'帳戶共{report.values["person_count"].text or ""}個' in audience
    checks.append({'requirement': 'A', 'source': '表1受測人數', 'output_role': 'audience',
                   'expected': f'帳戶共{report.values["person_count"].text or ""}個', 'actual': audience, 'status': 'passed'})

    def normalized(slide, final=None):
        root = etree.fromstring(etree.tostring(slide._element))
        if final is not None:
            for node in root.iter(qn('a:t')):
                if node.text == '[final]':
                    node.text = final
        for field in root.iter(qn('a:fld')):
            if field.get('type') == 'slidenum':
                for node in field.iter(qn('a:t')):
                    node.text = 'PAGE'
        return etree.tostring(root, method='c14n')

    touched = {specification['part'] for specification in roles.values()}
    for slide in original.slides:
        if str(slide.part.partname).lstrip('/') not in touched:
            assert normalized(slide) == normalized(output_slide(str(slide.part.partname).lstrip('/')))
    record('B', '原第26頁語意/XML（僅頁碼與[final]可變）', 'conclusion',
           normalized(original.slides[25], report.values['final'].text or ''),
           normalized(output_slide(str(original.slides[25].part.partname).lstrip('/'))))
    for number, slide in enumerate(output.slides, 1):
        for field in slide._element.iter(qn('a:fld')):
            if field.get('type') == 'slidenum':
                assert next(field.iter(qn('a:t'))).text == str(number)
    assert not generated.intermediate
    assert len(checks) == 20 and len({check['requirement'] for check in checks}) == 20
    return {'requirements': checks, 'slide_count': len(output.slides), 'mail_pages': len(tables),
            'mail_rows': len(actual_rows), 'all_other_slide_content_unchanged': True, 'page_numbers_valid': True}


def execute_case(arguments):
    from backend.scripts.report_convert_child import apply_limits
    apply_limits()
    import resource
    from dataclasses import asdict
    from backend.core.report_docx_parser import parse_report_docx
    from backend.core.report_presentation_contract import MissingConfirmation
    from backend.core.report_presentation_generator import generate_presentation
    from backend.tests.test_report_docx_parser import document_bytes

    start = time.monotonic()
    source = Path(arguments.source).read_bytes() if arguments.source else document_bytes(build_document(arguments.case))
    report = parse_report_docx(source)
    confirmation = MissingConfirmation(report.source_sha256, report.parse_revision, report.missing_items, True) if report.missing_items else None
    generated = generate_presentation(report, confirmation)
    result = validate_output(report, generated)
    output = Path(arguments.output)
    output.mkdir(parents=True, exist_ok=True)
    name = 'public' if arguments.source else arguments.case
    (output / f'{name}.docx').write_bytes(source)
    (output / f'{name}.pptx').write_bytes(generated.content)
    usage = resource.getrusage(resource.RUSAGE_SELF)
    result.update(case=name, wall_seconds=time.monotonic() - start, cpu_seconds=usage.ru_utime + usage.ru_stime,
                  peak_rss_kib=usage.ru_maxrss, source_bytes=len(source), artifact_bytes=len(generated.content),
                  missing_items=[asdict(item) for item in report.missing_items],
                  limits={'cpu_seconds': 60, 'address_space_bytes': 1024**3, 'wall_seconds': 120})
    (output / f'{name}.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({key: result[key] for key in ('case', 'slide_count', 'mail_pages', 'mail_rows', 'wall_seconds', 'cpu_seconds', 'peak_rss_kib')}), flush=True)


def check_rendered(directory):
    from lxml import etree
    from pptx import Presentation

    results = []
    namespace = {'x': 'http://www.w3.org/1999/xhtml'}
    compact = lambda value: ''.join(value.split())
    for path in sorted(Path(directory).glob('*.pptx')):
        pdf = path.parent / 'pdf' / (path.stem + '.pdf')
        if not pdf.is_file():
            continue
        bbox = pdf.with_suffix('.bbox.html')
        subprocess.run(['pdftotext', '-bbox-layout', str(pdf), str(bbox)], check=True)
        root = etree.parse(str(bbox), etree.XMLParser(resolve_entities=False, no_network=True))
        pages = root.findall('.//x:page', namespace)
        presentation = Presentation(path)
        assert len(pages) == len(presentation.slides), path.name
        checked = 0
        for index, slide in enumerate(presentation.slides):
            words = pages[index].findall('.//x:word', namespace)
            for shape in slide.shapes:
                if not shape.has_table or shape.table.cell(0, 0).text != '郵件':
                    continue
                table = shape.table
                top = shape.top / 12700
                for row in table.rows:
                    left = shape.left / 12700
                    bottom = top + row.height / 12700
                    for column, cell in zip(table.columns, row.cells):
                        right = left + column.width / 12700
                        contained = []
                        for word in words:
                            xmin, ymin, xmax, ymax = [float(word.get(key)) for key in ('xMin', 'yMin', 'xMax', 'yMax')]
                            if left <= (xmin + xmax) / 2 <= right and top <= (ymin + ymax) / 2 <= bottom:
                                assert xmin >= left - 1 and xmax <= right + 1 and ymin >= top - 1 and ymax <= bottom + 1, (path.name, index + 1, cell.text)
                                contained.append((ymin, xmin, word.text or ''))
                        actual = ''.join(value for _, _, value in sorted(contained))
                        assert compact(actual) == compact(cell.text), (path.name, index + 1, cell.text, actual)
                        left = right
                        checked += 1
                    top = bottom
        results.append({'case': path.stem, 'pdf_pages': len(pages), 'mail_cells_checked': checked,
                        'mail_text_and_cell_bounds': 'passed', 'software': 'LibreOffice24.2 / Poppler bbox'})
    Path(directory, 'render-results.json').write_text(json.dumps(results, indent=2), encoding='utf-8')
    print(json.dumps(results, indent=2))


def execute_boundary(name, output):
    from backend.scripts.report_convert_child import apply_limits
    apply_limits()
    from io import BytesIO
    import random
    import resource
    from zipfile import ZipFile, ZIP_DEFLATED, ZIP_STORED
    from PIL import Image
    from backend.core.report_docx_parser import parse_report_docx, DocumentError
    from backend.core.report_presentation_contract import DEFAULT_LIMITS
    from backend.tests.test_report_docx_parser import document_bytes

    start = time.monotonic()
    source = document_bytes(build_document('normal'))

    def package(updates=None, extras=None):
        stream = BytesIO()
        with ZipFile(BytesIO(source)) as original, ZipFile(stream, 'w', ZIP_DEFLATED, compresslevel=1) as archive:
            for entry in original.infolist():
                archive.writestr(entry.filename, (updates or {}).get(entry.filename, original.read(entry)))
            for path, content in (extras or {}).items():
                archive.writestr(path, content)
        return stream.getvalue()

    if name == 'upload':
        stream = BytesIO()
        with ZipFile(BytesIO(source)) as original, ZipFile(stream, 'w', ZIP_STORED) as archive:
            for entry in original.infolist():
                archive.writestr(entry, original.read(entry))
            archive.writestr('acceptance/padding.bin', b'')
        overhead = len(stream.getvalue())
        stream = BytesIO()
        with ZipFile(BytesIO(source)) as original, ZipFile(stream, 'w', ZIP_STORED) as archive:
            for entry in original.infolist():
                archive.writestr(entry, original.read(entry))
            archive.writestr('acceptance/padding.bin', b'x' * (DEFAULT_LIMITS.upload_bytes - overhead))
        accepted = stream.getvalue()
        assert len(accepted) == DEFAULT_LIMITS.upload_bytes
        rejected = accepted + b'\0'
    elif name == 'entries':
        with ZipFile(BytesIO(source)) as archive:
            extra_count = DEFAULT_LIMITS.zip_entries - len(archive.infolist())
        extras = {f'acceptance/{index}.bin': b'x' for index in range(extra_count)}
        accepted = package(extras=extras)
        extras['acceptance/over.bin'] = b'x'
        rejected = package(extras=extras)
    elif name == 'xml_depth':
        def nested(depth):
            return b'<root>' + b'<node>' * (depth - 1) + b'</node>' * (depth - 1) + b'</root>'
        accepted = package(extras={'acceptance/depth.xml': nested(DEFAULT_LIMITS.xml_depth)})
        rejected = package(extras={'acceptance/depth.xml': nested(DEFAULT_LIMITS.xml_depth + 1)})
    elif name in ('zip_entry', 'zip_total'):
        block = random.Random(20261201).randbytes(1024)
        def payload(size):
            return (block * (size // len(block) + 1))[:size]
        if name == 'zip_entry':
            accepted = package(extras={'acceptance/large.bin': payload(DEFAULT_LIMITS.zip_entry_bytes)})
            rejected = package(extras={'acceptance/large.bin': payload(DEFAULT_LIMITS.zip_entry_bytes + 1)})
        else:
            with ZipFile(BytesIO(source)) as archive:
                original_total = sum(entry.file_size for entry in archive.infolist())
            remaining = DEFAULT_LIMITS.zip_total_bytes - original_total
            extras = {}
            for index in range(4):
                amount = min(remaining, DEFAULT_LIMITS.zip_entry_bytes)
                extras[f'acceptance/large-{index}.bin'] = payload(amount)
                remaining -= amount
            accepted = package(extras=extras)
            extras['acceptance/over.bin'] = b'x'
            rejected = package(extras=extras)
        with ZipFile(BytesIO(accepted)) as archive:
            assert all(entry.file_size <= entry.compress_size * DEFAULT_LIMITS.zip_ratio for entry in archive.infolist())
    elif name == 'zip_ratio':
        block = random.Random(20261201).randbytes(1024)
        accepted = package(extras={'acceptance/ratio.bin': block * 100})
        rejected = package(extras={'acceptance/ratio.bin': b'x' * 1024**2})
        with ZipFile(BytesIO(accepted)) as archive:
            accepted_ratio = archive.getinfo('acceptance/ratio.bin')
            assert accepted_ratio.file_size <= accepted_ratio.compress_size * DEFAULT_LIMITS.zip_ratio
        with ZipFile(BytesIO(rejected)) as archive:
            rejected_ratio = archive.getinfo('acceptance/ratio.bin')
            assert rejected_ratio.file_size > rejected_ratio.compress_size * DEFAULT_LIMITS.zip_ratio
    elif name in ('image', 'figure_pixels'):
        def picture(width, height):
            stream = BytesIO()
            Image.new('RGB', (width, height), (80, 150, 220)).save(stream, format='PNG')
            return stream.getvalue()
        if name == 'image':
            accepted = package(extras={'word/media/boundary.png': picture(5000, 4000)})
            rejected = package(extras={'word/media/boundary.png': picture(5001, 4000)})
        else:
            report = parse_report_docx(source)
            updates = {}
            for number, figure in report.figures.items():
                updates[figure.source_part.lstrip('/')] = picture(4000, 4999) if number <= 5 else picture(200, 10 if number < 12 else 40)
            accepted = package(updates=updates)
            updates[report.figures[12].source_part.lstrip('/')] = picture(201, 40)
            rejected = package(updates=updates)
    elif name == 'text':
        with ZipFile(BytesIO(source)) as archive:
            from lxml import etree
            total = 0
            for entry in archive.infolist():
                if entry.filename.endswith('.xml'):
                    root = etree.fromstring(archive.read(entry))
                    total += sum(len(node.text or '') for node in root.findall('.//{http://schemas.openxmlformats.org/wordprocessingml/2006/main}t'))
        prefix = b'<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>'
        suffix = b'</w:t></w:r></w:p></w:body></w:document>'
        text = random.Random(20261201).choices('abcdefghijklmnopqrstuvwxyz0123456789', k=DEFAULT_LIMITS.document_characters - total)
        accepted = package(extras={'acceptance/text.xml': prefix + ''.join(text).encode() + suffix})
        rejected = package(extras={'acceptance/text.xml': prefix + ''.join(text).encode() + b'x' + suffix})
    elif name == 'cell':
        document = build_document('normal')
        document.tables[2].cell(1, 2).text = 'x' * DEFAULT_LIMITS.cell_characters
        accepted = document_bytes(document)
        document.tables[2].cell(1, 2).text += 'x'
        rejected = document_bytes(document)
    else:
        document = build_document('rows200')
        accepted = document_bytes(document)
        for cell, value in zip(document.tables[2].add_row().cells, ('201', 'Example', 'Subject', 'sender@example.invalid', '')):
            cell.text = value
        rejected = document_bytes(document)
    accepted_report = parse_report_docx(accepted)
    if name == 'figure_pixels':
        assert sum(figure.width * figure.height for figure in accepted_report.figures.values()) == DEFAULT_LIMITS.figure_total_pixels, (
            [(number, figure.width, figure.height) for number, figure in accepted_report.figures.items()], accepted_report.missing_items)
    try:
        parse_report_docx(rejected)
    except DocumentError as error:
        assert str(error) == 'resource_limit', (name, str(error))
    else:
        raise AssertionError((name, 'over limit accepted'))
    usage = resource.getrusage(resource.RUSAGE_SELF)
    result = {'boundary': name, 'exact_limit' if name != 'zip_ratio' else 'below_limit': 'accepted', 'over_limit': 'resource_limit',
              'accepted_upload_bytes': len(accepted), 'wall_seconds': time.monotonic() - start,
              'cpu_seconds': usage.ru_utime + usage.ru_stime, 'peak_rss_kib': usage.ru_maxrss}
    Path(output, 'boundary-' + name + '.json').write_text(json.dumps(result, indent=2), encoding='utf-8')
    print(json.dumps(result), flush=True)


def main():
    parser = argparse.ArgumentParser(description='Synthetic report acceptance artifacts; no application or database startup')
    parser.add_argument('--output', required=True)
    parser.add_argument('--case', choices=CASES)
    parser.add_argument('--source')
    parser.add_argument('--check-rendered', action='store_true')
    parser.add_argument('--check-existing', action='store_true')
    parser.add_argument('--boundary', choices=BOUNDARIES)
    parser.add_argument('--boundaries', action='store_true')
    arguments = parser.parse_args()
    if arguments.source and not arguments.case:
        parser.error('--source requires --case normal')
    if arguments.check_existing:
        from types import SimpleNamespace
        from backend.core.report_docx_parser import parse_report_docx
        for name in (*CASES, 'public'):
            directory = Path(arguments.output)
            report = parse_report_docx((directory / f'{name}.docx').read_bytes())
            generated = SimpleNamespace(content=(directory / f'{name}.pptx').read_bytes(), intermediate=False)
            result = json.loads((directory / f'{name}.json').read_text())
            result.update(validate_output(report, generated))
            (directory / f'{name}.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
            print('PASS existing artifact matrix', name, len(result['requirements']), flush=True)
    elif arguments.boundary:
        execute_boundary(arguments.boundary, arguments.output)
    elif arguments.boundaries:
        for name in BOUNDARIES:
            subprocess.run([sys.executable, '-m', 'backend.scripts.report_acceptance', '--boundary', name,
                            '--output', arguments.output], check=True, timeout=120, env=os.environ.copy())
    elif arguments.check_rendered:
        check_rendered(arguments.output)
    elif arguments.case:
        execute_case(arguments)
    else:
        for case in CASES:
            subprocess.run([sys.executable, '-m', 'backend.scripts.report_acceptance', '--case', case,
                            '--output', arguments.output], check=True, timeout=120, env=os.environ.copy())


if __name__ == '__main__':
    main()