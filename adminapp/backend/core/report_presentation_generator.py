from copy import deepcopy
from dataclasses import dataclass
import hashlib
from io import BytesIO
import math
from pathlib import Path
import posixpath
from zipfile import ZIP_DEFLATED, ZipFile

from lxml import etree as ET
from PIL import Image, ImageFont
from pptx import Presentation
from pptx.oxml.xmlchemy import OxmlElement
from pptx.oxml.ns import qn

from backend.core.report_presentation_contract import (
    DEFAULT_LIMITS, MissingConfirmation, MissingItem, ParsedReport, require_confirmation,
)
from backend.core.report_presentation_template import load_template


class PresentationGenerationError(ValueError):
    def __init__(self, code, target=None):
        super().__init__(code)
        self.target = target


@dataclass(frozen=True)
class GeneratedPresentation:
    content: bytes
    warnings: tuple[MissingItem, ...]
    template_version: str
    intermediate: bool = True


def _validate_report(report):
    missing = {item.target for item in report.missing_items}
    for key in ('customer_name', 'project_name', 'doc_name', 'person_count',
                'start_date', 'end_date', 'mtmpl_count', 'total_mail_count', 'final'):
        if key not in report.values or (report.values[key].text is None and key not in missing):
            raise PresentationGenerationError('incomplete_report', key)
    for category, rates in (('people_rates', report.people_rates), ('message_rates', report.message_rates)):
        if set(rates) != {'access', 'click', 'file'}:
            raise PresentationGenerationError('incomplete_report', category)
        for key, rate in rates.items():
            for component in ('percentage', 'numerator', 'denominator'):
                target = f'{category}.{key}.{component}'
                if getattr(rate, component).text is None and target not in missing:
                    raise PresentationGenerationError('incomplete_report', target)
    if set(report.figures) - set(range(1, 13)):
        raise PresentationGenerationError('incomplete_report', 'figures')
    for number in range(1, 13):
        if number not in report.figures and f'figures.{number}' not in missing:
            raise PresentationGenerationError('incomplete_report', f'figures.{number}')


def _font_size(paragraph, shape):
    sizes = [run.font.size.pt for run in paragraph.runs if run.font.size is not None]
    if sizes:
        return max(sizes)
    properties = paragraph._p.find(qn('a:pPr'))
    level = paragraph.level + 1
    candidates = []
    if properties is not None:
        candidates.append(properties.find(qn('a:defRPr')))
    if shape.has_text_frame:
        candidates.append(shape.text_frame._txBody.find(f'{qn("a:lstStyle")}/{qn(f"a:lvl{level}pPr")}/{qn("a:defRPr")}'))
    master = shape.part.slide_layout.slide_master
    for style in ('bodyStyle', 'otherStyle'):
        candidates.append(master._element.find(
            f'{qn("p:txStyles")}/{qn(f"p:{style}")}/{qn(f"a:lvl{level}pPr")}/{qn("a:defRPr")}'))
    for candidate in candidates:
        if candidate is not None and candidate.get('sz'):
            return int(candidate.get('sz')) / 100
    raise PresentationGenerationError('layout_font_unavailable')


def _layout_font(size):
    fonts = (
        '/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc',
        '/usr/share/fonts/opentype/noto/NotoSansCJKtc-Regular.otf',
    )
    for name in fonts:
        if Path(name).is_file():
            return ImageFont.truetype(name, size=max(1, math.ceil(size * 2)))
    raise PresentationGenerationError('layout_font_unavailable')


def _line_count(text, width, size):
    font = _layout_font(size)
    count = 1
    used = 0
    for character in text:
        if character in ('\n', '\v'):
            count += 1
            used = 0
            continue
        advance = font.getlength('    ' if character == '\t' else character) / 2
        if advance > width:
            return math.inf
        if used + advance > width:
            count += 1
            used = 0
        used += advance
    return count


def _check_layout(presentation, manifest):
    for role_name in ('cover', 'audience', 'method', 'conclusion'):
        _, shape = _target(presentation, manifest['roles'][role_name])
        frame = shape.text_frame
        available_width = (shape.width - frame.margin_left - frame.margin_right) / 12700
        available_height = (shape.height - frame.margin_top - frame.margin_bottom) / 12700
        height = 0
        for paragraph in frame.paragraphs:
            size = _font_size(paragraph, shape)
            properties = paragraph._p.find(qn('a:pPr'))
            margin = int(properties.get('marL', '0')) / 12700 if properties is not None else 0
            width = max(1, available_width - margin - paragraph.level * size)
            lines = _line_count(paragraph.text, width, size)
            spacing = paragraph.line_spacing
            line_height = size * 1.25
            if isinstance(spacing, float):
                line_height *= spacing
            elif spacing is not None:
                line_height = spacing.pt
            height += lines * line_height
            height += (paragraph.space_before.pt if paragraph.space_before else 0)
            height += (paragraph.space_after.pt if paragraph.space_after else 0)
        if height > available_height:
            raise PresentationGenerationError('text_overflow', role_name)
    _, shape = _target(presentation, manifest['roles']['summary'])
    table = shape.table
    for row in table.rows:
        cell = row.cells[1]
        width = (table.columns[1].width - cell.margin_left - cell.margin_right) / 12700
        height = (row.height - cell.margin_top - cell.margin_bottom) / 12700
        required = sum(_line_count(paragraph.text, width, _font_size(paragraph, shape))
                       * _font_size(paragraph, shape) * 1.2 for paragraph in cell.text_frame.paragraphs)
        if required > height:
            raise PresentationGenerationError('text_overflow', f'summary.{row.cells[0].text}')


def _text(paragraph):
    return ''.join(run.text for run in paragraph.runs)


def _replace_span(paragraph, start, end, replacement):
    position = 0
    inserted = False
    for run in paragraph.runs:
        original = run.text
        run_start, run_end = position, position + len(original)
        position = run_end
        if run_end <= start or run_start >= end:
            continue
        prefix = original[:max(0, start - run_start)]
        suffix = original[max(0, end - run_start):] if run_end > end else ''
        text = prefix + (replacement if not inserted else '') + suffix
        pieces = text.replace('\r\n', '\n').replace('\r', '\n').replace('\v', '\n').split('\n')
        run.text = pieces[0]
        previous = run._r
        for piece in pieces[1:]:
            line_break = OxmlElement('a:br')
            if run._r.rPr is not None:
                line_break.append(deepcopy(run._r.rPr))
            previous.addnext(line_break)
            new_run = OxmlElement('a:r')
            if run._r.rPr is not None:
                new_run.append(deepcopy(run._r.rPr))
            value = OxmlElement('a:t')
            value.text = piece
            new_run.append(value)
            line_break.addnext(new_run)
            previous = new_run
        inserted = True
    if not inserted:
        raise PresentationGenerationError('template_target_mismatch')


def _replace_tokens(shape, replacements):
    targets = []
    paragraphs = list(shape.text_frame.paragraphs)
    for token, replacement in replacements.items():
        matches = []
        for index, paragraph in enumerate(paragraphs):
            text = _text(paragraph)
            offset = text.find(token)
            while offset >= 0:
                matches.append((index, offset, paragraph, token, replacement))
                offset = text.find(token, offset + len(token))
        if len(matches) != 1:
            raise PresentationGenerationError('template_target_mismatch')
        targets.extend(matches)
    for _, offset, paragraph, token, replacement in sorted(targets, key=lambda target: target[:2], reverse=True):
        _replace_span(paragraph, offset, offset + len(token), replacement)


def _replace_token(shape, token, replacement):
    _replace_tokens(shape, {token: replacement})


def _value(report, key):
    if key not in report.values:
        raise PresentationGenerationError('incomplete_report')
    value = report.values[key].text
    return value if value is not None else ''


def _rate(rate):
    percentage, numerator, denominator = (
        component.text if component.text is not None else ''
        for component in (rate.percentage, rate.numerator, rate.denominator)
    )
    if not any((percentage, numerator, denominator)):
        return ''
    return percentage + (f'({numerator}/{denominator})' if numerator or denominator else '')


def _target(presentation, role):
    slides = [slide for slide in presentation.slides if str(slide.part.partname).lstrip('/') == role['part']]
    if len(slides) != 1:
        raise PresentationGenerationError('template_target_mismatch')
    slide = slides[0]
    shapes = [shape for shape in slide.shapes if str(shape.shape_id) == role['shape_id']]
    if len(shapes) != 1:
        raise PresentationGenerationError('template_target_mismatch')
    return slide, shapes[0]


def _fill_text(presentation, manifest, report):
    roles = manifest['roles']
    _, cover = _target(presentation, roles['cover'])
    _replace_tokens(cover, {f'[{key}]': _value(report, key)
                           for key in ('customer_name', 'project_name', 'doc_name')})
    _, audience = _target(presentation, roles['audience'])
    marker = '測試對象為所有單位同仁所申請之電子郵件帳戶共'
    paragraphs = [paragraph for paragraph in audience.text_frame.paragraphs
                  if marker in _text(paragraph) and _text(paragraph).endswith('個')]
    if len(paragraphs) != 1:
        raise PresentationGenerationError('template_target_mismatch')
    paragraph = paragraphs[0]
    start = _text(paragraph).index(marker) + len(marker)
    _replace_span(paragraph, start, len(_text(paragraph)) - 1, _value(report, 'person_count'))
    _, method = _target(presentation, roles['method'])
    _replace_tokens(method, {f'[{key}]': _value(report, key)
                            for key in ('start_date', 'end_date', 'mtmpl_count')})
    _, summary = _target(presentation, roles['summary'])
    entries = {
        '總受測人數': _value(report, 'person_count'),
        '每人受測郵件數量': _value(report, 'mtmpl_count'),
        '總寄發釣魚郵件封數': _value(report, 'total_mail_count'),
    }
    for label, key in (('信件開啟', 'access'), ('連結點選', 'click'), ('附件開啟', 'file')):
        for category, rates in (('人數', report.people_rates), ('次數', report.message_rates)):
            if key not in rates:
                raise PresentationGenerationError('incomplete_report')
            entries[f'{label}-{category}比例'] = _rate(rates[key])
    rows = {}
    for row in summary.table.rows:
        label = row.cells[0].text
        if label in entries:
            if label in rows:
                raise PresentationGenerationError('template_target_mismatch')
            rows[label] = row
    if set(rows) != set(entries):
        raise PresentationGenerationError('template_target_mismatch')
    for label, text in entries.items():
        paragraphs = rows[label].cells[1].text_frame.paragraphs
        if len(paragraphs) != 1 or not _text(paragraphs[0]):
            raise PresentationGenerationError('template_target_mismatch')
        _replace_span(paragraphs[0], 0, len(_text(paragraphs[0])), text)
    # 結論頁只替換 [final]，其餘文字與格式（含紅色字）保持範本原樣。
    _, conclusion = _target(presentation, roles['conclusion'])
    _replace_token(conclusion, '[final]', _value(report, 'final'))


def _replace_figures(presentation, manifest, report):
    total_pixels = 0
    for number in range(1, 13):
        slide, shape = _target(presentation, manifest['roles'][f'figure_{number:02d}'])
        blip = shape._element.find('.//' + qn('a:blip'))
        if blip is None:
            raise PresentationGenerationError('template_target_mismatch')
        old_relationship = blip.get(qn('r:embed'))
        figure = report.figures.get(number)
        if figure is None:
            shape._element.getparent().remove(shape._element)
        else:
            if hashlib.sha256(figure.content).hexdigest() != figure.sha256:
                raise PresentationGenerationError('invalid_source_image', f'figures.{number}')
            with Image.open(BytesIO(figure.content)) as image:
                if image.format not in ('PNG', 'JPEG') or image.size != (figure.width, figure.height):
                    raise PresentationGenerationError('invalid_source_image', f'figures.{number}')
                if image.width * image.height > DEFAULT_LIMITS.image_pixels:
                    raise PresentationGenerationError('resource_limit', f'figures.{number}')
            total_pixels += figure.width * figure.height
            if total_pixels > DEFAULT_LIMITS.figure_total_pixels:
                raise PresentationGenerationError('resource_limit', 'figures')
            _, relationship_id = slide.part.get_or_add_image_part(BytesIO(figure.content))
            left, top, width, height = shape.left, shape.top, shape.width, shape.height
            factor = min(width / figure.width, height / figure.height)
            shape.width = max(1, round(figure.width * factor))
            shape.height = max(1, round(figure.height * factor))
            shape.left = left + (width - shape.width) // 2
            shape.top = top + (height - shape.height) // 2
            shape.crop_left = shape.crop_right = shape.crop_top = shape.crop_bottom = 0
            blip.set(qn('r:embed'), relationship_id)
        if (old_relationship and old_relationship != blip.get(qn('r:embed'))) or figure is None:
            if old_relationship and not any(
                value == old_relationship for node in slide._element.iter()
                for key, value in node.attrib.items() if key.startswith('{http://schemas.openxmlformats.org/officeDocument/2006/relationships}')
            ):
                slide.part.drop_rel(old_relationship)


def _relationship_part(part):
    return posixpath.join(posixpath.dirname(part), '_rels', posixpath.basename(part) + '.rels')


def _validate_package(content, expected_slides=29):
    with ZipFile(BytesIO(content)) as archive:
        names = set(archive.namelist())
        if len(names) != len(archive.infolist()) or archive.testzip() is not None:
            raise PresentationGenerationError('invalid_output')
        roots = {}
        for name in names:
            if not name.endswith(('.xml', '.rels')):
                continue
            root = ET.fromstring(archive.read(name))
            if name in ('ppt/presentation.xml', 'ppt/_rels/presentation.xml.rels', '_rels/.rels', '[Content_Types].xml'):
                roots[name] = root
            if name.endswith('.rels'):
                parent = posixpath.dirname(posixpath.dirname(name))
                for relation in root:
                    if relation.get('TargetMode') == 'External':
                        raise PresentationGenerationError('invalid_output')
                    target = relation.get('Target', '')
                    resolved = posixpath.normpath(posixpath.join(parent, target)).lstrip('/')
                    if target.startswith('/'):
                        resolved = target.lstrip('/')
                    if resolved not in names:
                        raise PresentationGenerationError('invalid_output')
        required = ('ppt/presentation.xml', 'ppt/_rels/presentation.xml.rels', '_rels/.rels', '[Content_Types].xml')
        if any(name not in roots for name in required):
            raise PresentationGenerationError('invalid_output')
        presentation = roots['ppt/presentation.xml']
        slide_list = presentation.find(qn('p:sldIdLst'))
        if presentation.tag != qn('p:presentation') or slide_list is None or not len(slide_list):
            raise PresentationGenerationError('invalid_output')
        if expected_slides is not None and len(slide_list) != expected_slides:
            raise PresentationGenerationError('invalid_output')
        relations = {relation.get('Id'): relation for relation in roots['ppt/_rels/presentation.xml.rels']}
        identifiers, targets, numbers = set(), set(), set()
        for slide in slide_list:
            identifier, number = slide.get(qn('r:id')), slide.get('id')
            relation = relations.get(identifier)
            if (slide.tag != qn('p:sldId') or not identifier or not number or identifier in identifiers
                    or number in numbers or relation is None or relation.get('Type', '').rsplit('/', 1)[-1] != 'slide'):
                raise PresentationGenerationError('invalid_output')
            target = relation.get('Target', '')
            resolved = posixpath.normpath(posixpath.join('ppt', target)).lstrip('/') if not target.startswith('/') else target.lstrip('/')
            if resolved in targets or resolved not in names or ET.fromstring(archive.read(resolved)).tag != qn('p:sld'):
                raise PresentationGenerationError('invalid_output')
            identifiers.add(identifier)
            numbers.add(number)
            targets.add(resolved)
        office = [relation for relation in roots['_rels/.rels'] if relation.get('Type', '').rsplit('/', 1)[-1] == 'officeDocument']
        content_type = 'application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml'
        if (len(office) != 1 or office[0].get('Target', '').lstrip('/') != 'ppt/presentation.xml'
                or not any(node.get('PartName') == '/ppt/presentation.xml' and node.get('ContentType') == content_type
                           for node in roots['[Content_Types].xml'])):
            raise PresentationGenerationError('invalid_output')


def generate_fixed_presentation(
    report: ParsedReport, confirmation: MissingConfirmation | None = None,
) -> GeneratedPresentation:
    return _generate_presentation(report, confirmation, include_mail=False)


def generate_presentation(
    report: ParsedReport, confirmation: MissingConfirmation | None = None,
) -> GeneratedPresentation:
    return _generate_presentation(report, confirmation, include_mail=True)


def _generate_presentation(report, confirmation, *, include_mail):
    _validate_report(report)
    require_confirmation(report, confirmation)
    template, manifest = load_template()
    presentation = Presentation(BytesIO(template))
    _fill_text(presentation, manifest, report)
    _check_layout(presentation, manifest)
    _replace_figures(presentation, manifest, report)
    mail_parts = set()
    extra_slides = 0
    if include_mail:
        from backend.core.report_presentation_mail import (
            fill_mail_slides, update_slide_numbers, update_application_properties,
        )
        slide, shape = _target(presentation, manifest['roles']['mail_list'])
        mail_parts, extra_slides = fill_mail_slides(presentation, slide, shape, report)
        mail_parts.update(update_slide_numbers(presentation))
    stream = BytesIO()
    presentation.save(stream)
    output = BytesIO()
    changed = {manifest['roles'][role]['part'] for role in ('cover', 'audience', 'method', 'summary', 'conclusion')}
    picture_parts = {manifest['roles'][f'figure_{number:02d}']['part'] for number in range(1, 13)}
    changed.update(picture_parts)
    changed.update(_relationship_part(part) for part in picture_parts)
    changed.add('[Content_Types].xml')
    if include_mail:
        changed.update(mail_parts)
        changed.update(_relationship_part(part) for part in mail_parts)
        changed.update(('ppt/presentation.xml', 'ppt/_rels/presentation.xml.rels', 'docProps/app.xml'))
    with ZipFile(BytesIO(template)) as original, ZipFile(BytesIO(stream.getvalue())) as edited:
        with ZipFile(output, 'w', ZIP_DEFLATED) as archive:
            for item in original.infolist():
                if item.filename not in edited.namelist() and item.filename.startswith('ppt/media/'):
                    continue
                use_edited = item.filename in changed or item.filename.startswith('ppt/media/')
                data = edited.read(item.filename) if use_edited else original.read(item)
                if include_mail and item.filename == 'docProps/app.xml':
                    data = update_application_properties(data, extra_slides)
                archive.writestr(item, data)
            for name in set(edited.namelist()) - set(original.namelist()):
                archive.writestr(name, edited.read(name))
    content = output.getvalue()
    _validate_package(content, 29 + extra_slides)
    return GeneratedPresentation(content, report.missing_items, manifest['template_version'], intermediate=not include_mail)