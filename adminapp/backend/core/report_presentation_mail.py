from copy import deepcopy
from dataclasses import dataclass
from uuid import uuid4

from lxml import etree as ET
from pptx.oxml.ns import qn

from backend.core.report_presentation_contract import DEFAULT_LIMITS
from backend.core.report_presentation_generator import PresentationGenerationError, _line_count, _replace_span


MAIL_TOKENS = ('mtmpl_number', 'mtmpl_tag', 'mtmpl_title', 'mtmpl_from', 'mtmpl_attachedfiles')


@dataclass(frozen=True)
class MailPage:
    row_indexes: tuple[int, ...]
    heights: tuple[int, ...]


def paginate_mail(report, table):
    missing = {item.target for item in report.missing_items}
    if len(report.mail_rows) > DEFAULT_LIMITS.mail_rows:
        raise PresentationGenerationError('resource_limit', 'mail_rows')
    if not report.mail_rows:
        if 'mail_rows' not in missing:
            raise PresentationGenerationError('incomplete_report', 'mail_rows')
        return (MailPage((), ()),)
    if len(table.columns) != 5 or len(table.rows) != 6:
        raise PresentationGenerationError('template_target_mismatch', 'mail_list')
    capacity = sum(row.height for row in list(table.rows)[1:])
    minimum = min(row.height for row in list(table.rows)[1:])
    sample = table.rows[1]
    pages = []
    indexes, heights = [], []
    for row_index, values in enumerate(report.mail_rows):
        if len(values) != 5:
            raise PresentationGenerationError('incomplete_report', f'mail.{row_index}')
        required = minimum
        for column, value in enumerate(values):
            target = f'mail.{row_index}.{column}'
            if value.text is None:
                if target not in missing:
                    raise PresentationGenerationError('incomplete_report', target)
                text = ''
            else:
                text = value.text
            if len(text) > DEFAULT_LIMITS.cell_characters:
                raise PresentationGenerationError('resource_limit', target)
            cell = sample.cells[column]
            width = (table.columns[column].width - cell.margin_left - cell.margin_right) / 12700
            lines = _line_count(text, width, 14)
            height = round((lines * 14 * 1.35 + 10) * 12700) + cell.margin_top + cell.margin_bottom
            if height > capacity:
                raise PresentationGenerationError('text_overflow', target)
            required = max(required, height)
        if indexes and (len(indexes) == 5 or sum(heights) + required > capacity):
            pages.append(MailPage(tuple(indexes), tuple(heights)))
            indexes, heights = [], []
        indexes.append(row_index)
        heights.append(required)
    if indexes:
        pages.append(MailPage(tuple(indexes), tuple(heights)))
    return tuple(pages)


def _clone_slide(presentation, source, position):
    target = presentation.slides.add_slide(source.slide_layout)
    relationships = {}
    for relationship in source.part.rels.values():
        if relationship.is_external or relationship.reltype.rsplit('/', 1)[-1] == 'notesSlide':
            raise PresentationGenerationError('unsupported_slide_relationship', 'mail_list')
        relationships[relationship.rId] = target.part.relate_to(relationship.target_part, relationship.reltype)
    for child in list(target._element):
        target._element.remove(child)
    for child in source._element:
        target._element.append(deepcopy(child))
    target.__dict__.pop('shapes', None)
    for node in target._element.iter():
        for attribute, value in list(node.attrib.items()):
            if attribute.startswith('{http://schemas.openxmlformats.org/officeDocument/2006/relationships}'):
                if value not in relationships:
                    raise PresentationGenerationError('template_target_mismatch', 'mail_list')
                node.set(attribute, relationships[value])
        if node.tag == qn('a:fld'):
            node.set('id', '{' + str(uuid4()).upper() + '}')
        if node.tag.rsplit('}', 1)[-1] == 'creationId':
            old = node.get('val', '')
            node.set('val', '{' + str(uuid4()).upper() + '}' if old.startswith('{') else str(uuid4().int % 2**32))
    identifiers = presentation.slides._sldIdLst
    identifier = identifiers[-1]
    identifiers.remove(identifier)
    identifiers.insert(position, identifier)
    return target


def _fill_table(shape, page, report, prototype):
    table = shape.table
    for row in list(table._tbl.tr_lst)[1:]:
        table._tbl.remove(row)
    for row_index, height in zip(page.row_indexes, page.heights):
        row = deepcopy(prototype)
        row.set('h', str(height))
        table._tbl.append(row)
        output = table.rows[len(table.rows) - 1]
        for column, value in enumerate(report.mail_rows[row_index]):
            cell = output.cells[column]
            paragraphs = cell.text_frame.paragraphs
            if len(paragraphs) != 1 or not paragraphs[0].runs:
                raise PresentationGenerationError('template_target_mismatch', 'mail_list')
            paragraph = paragraphs[0]
            text = ''.join(run.text for run in paragraph.runs)
            if text != f'[{MAIL_TOKENS[column]}]':
                raise PresentationGenerationError('template_target_mismatch', 'mail_list')
            _replace_span(paragraph, 0, len(text), value.text if value.text is not None else '')
            for run in paragraph.runs:
                run.font.size = 14 * 12700
            properties = paragraph._p.get_or_add_pPr()
            properties.set('hangingPunct', '0')
            properties.set('eaLnBrk', '1')
            properties.set('latinLnBrk', '1')
            cell.text_frame.word_wrap = True
            body = cell.text_frame._txBody.bodyPr
            for child in list(body):
                if child.tag in (qn('a:normAutofit'), qn('a:spAutoFit')):
                    body.remove(child)
    shape.height = sum(row.height for row in table.rows)


def fill_mail_slides(presentation, source, shape, report):
    pages = paginate_mail(report, shape.table)
    prototype = deepcopy(shape.table._tbl.tr_lst[1])
    original_position = next(index for index, slide in enumerate(presentation.slides) if slide is source)
    slides = [source]
    for offset in range(1, len(pages)):
        slides.append(_clone_slide(presentation, source, original_position + offset))
    changed = set()
    for slide, page in zip(slides, pages):
        matches = [candidate for candidate in slide.shapes if candidate.shape_id == shape.shape_id]
        if len(matches) != 1:
            raise PresentationGenerationError('template_target_mismatch', 'mail_list')
        _fill_table(matches[0], page, report, prototype)
        changed.add(str(slide.part.partname).lstrip('/'))
    return changed, len(pages) - 1


def update_slide_numbers(presentation):
    changed = set()
    for number, slide in enumerate(presentation.slides, 1):
        for node in slide._element.iter(qn('a:fld')):
            if node.get('type') != 'slidenum':
                continue
            texts = list(node.iter(qn('a:t')))
            if len(texts) != 1:
                raise PresentationGenerationError('template_target_mismatch', 'slide_number')
            if texts[0].text != str(number):
                texts[0].text = str(number)
                changed.add(str(slide.part.partname).lstrip('/'))
    return changed


def update_application_properties(data, added_slides):
    namespace = {'ep': 'http://schemas.openxmlformats.org/officeDocument/2006/extended-properties',
                 'vt': 'http://schemas.openxmlformats.org/officeDocument/2006/docPropsVTypes'}
    root = ET.fromstring(data)
    count = root.find('ep:Slides', namespace)
    pairs = root.find('ep:HeadingPairs/vt:vector', namespace)
    titles = root.find('ep:TitlesOfParts/vt:vector', namespace)
    if count is None or pairs is None or titles is None or len(pairs) < 2 or len(pairs) % 2:
        raise PresentationGenerationError('template_target_mismatch', 'application_properties')
    group_counts = [node.find('vt:i4', namespace) for node in list(pairs)[1::2]]
    if (any(node is None for node in group_counts) or count.text != '29'
            or group_counts[-1].text != '29'
            or sum(int(node.text) for node in group_counts) != len(titles)):
        raise PresentationGenerationError('template_target_mismatch', 'application_properties')
    prefix_count = len(titles) - 29
    prototype = titles[prefix_count + 6]
    for offset in range(added_slides):
        titles.insert(prefix_count + 7 + offset, deepcopy(prototype))
    titles.set('size', str(len(titles)))
    count.text = str(29 + added_slides)
    group_counts[-1].text = str(29 + added_slides)
    return ET.tostring(root, encoding='UTF-8', xml_declaration=True, standalone=True)