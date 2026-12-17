import hashlib
import posixpath
import re
import unicodedata
import warnings
from io import BytesIO
from pathlib import PurePosixPath
from urllib.parse import unquote, urlsplit
from uuid import uuid4
from zipfile import BadZipFile, LargeZipFile, ZipFile

from defusedxml import ElementTree as SafeET
from defusedxml.common import DefusedXmlException
from docx import Document
from docx.opc.exceptions import OpcError
from docx.table import _Cell
from lxml.etree import XMLSyntaxError
from olefile import OleFileIO
from PIL import Image, UnidentifiedImageError

from backend.core.report_presentation_contract import (
    DEFAULT_LIMITS, Limits, MissingItem, ParsedReport, SourceValue,
)
from backend.core.report_docx_results import extract_statistics, extract_figures, ResultResourceLimit


WORD = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'
NS = {'w': WORD}
SUMMARY_HEADERS = ('開始日期', '結束日期', '測試信件數量', '受測人數', '總信件數')
SUMMARY_KEYS = ('start_date', 'end_date', 'mtmpl_count', 'person_count', 'total_mail_count')
MAIL_HEADERS = ('郵件', '郵件種類', '郵件主題', '寄件者', '附件')
COVER_KEYS = ('customer_name', 'project_name', 'doc_name')
MAIL_KEYS = ('mtmpl_number', 'mtmpl_tag', 'mtmpl_title', 'mtmpl_from', 'mtmpl_attachedfiles')
MAIN_TYPE = 'application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml'
CAPTIONS = {
    SUMMARY_HEADERS: ('測試範圍與測試期間表', '測試範圍'),
    MAIL_HEADERS: ('測試信件種類與主題摘要表', '測試信件主題'),
}
OLE_SIGNATURE = b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1'
OPENING_CAPTION = '各單位信件開啟之統計表'
OPENING_FIRST_HEADERS = ('單位', '信件數')
OPENING_LAST_HEADER = '開啟次數'
OPENING_TOTAL_LABEL = '總計'
FINAL_SEPARATOR = '、'


class DocumentError(ValueError):
    pass


def _fail(code):
    raise DocumentError(code)


def validate_docx_filename(filename: str) -> None:
    if not isinstance(filename, str) or '\x00' in filename or not filename.lower().endswith('.docx'):
        _fail('unsupported_document')


def _xml(data, limits):
    depth = 0
    root = None
    for event, element in SafeET.iterparse(
        BytesIO(data), events=('start', 'end'), forbid_dtd=True,
        forbid_entities=True, forbid_external=True,
    ):
        if event == 'start':
            depth += 1
            if root is None:
                root = element
            if depth > limits.xml_depth:
                _fail('resource_limit')
        else:
            depth -= 1
    return root


def _check_image(payload, limits):
    with warnings.catch_warnings():
        warnings.simplefilter('error', Image.DecompressionBombWarning)
        try:
            with Image.open(BytesIO(payload)) as image:
                if image.width * image.height > limits.image_pixels:
                    _fail('resource_limit')
        except (Image.DecompressionBombWarning, Image.DecompressionBombError):
            _fail('resource_limit')
        except DocumentError:
            raise
        except (UnidentifiedImageError, OSError, SyntaxError, ValueError):
            return


def _relationship_target(name, target):
    parsed = urlsplit(target)
    decoded = unquote(parsed.path)
    if parsed.scheme or parsed.netloc or '\\' in decoded:
        _fail('corrupt_document')
    parent = posixpath.dirname(posixpath.dirname(name))
    resolved = posixpath.normpath(posixpath.join(parent, decoded))
    if decoded.startswith('/'):
        resolved = decoded.lstrip('/')
    if resolved == '..' or resolved.startswith('../'):
        _fail('corrupt_document')
    return resolved


def _preflight(data, limits):
    if len(data) > limits.upload_bytes:
        _fail('resource_limit')
    if data.startswith(OLE_SIGNATURE):
        try:
            with OleFileIO(BytesIO(data)) as compound:
                encrypted = compound.exists('EncryptionInfo') and compound.exists('EncryptedPackage')
        except (OSError, ValueError, IndexError):
            _fail('unsupported_document')
        _fail('encrypted_document' if encrypted else 'unsupported_document')
    if not data.startswith(b'PK\x03\x04'):
        _fail('unsupported_document')
    roots = {}
    with ZipFile(BytesIO(data)) as archive:
        entries = archive.infolist()
        names = [entry.filename for entry in entries]
        names_set = set(names)
        if len(names) != len(set(names)):
            _fail('corrupt_document')
        if len(entries) > limits.zip_entries:
            _fail('resource_limit')
        total = sum(entry.file_size for entry in entries)
        compressed = sum(entry.compress_size for entry in entries)
        if total > limits.zip_total_bytes or total > limits.zip_ratio * compressed:
            _fail('resource_limit')
        for entry in entries:
            path = PurePosixPath(entry.filename)
            if (path.is_absolute() or '..' in path.parts or '\\' in entry.filename
                    or ':' in entry.filename or '\x00' in entry.filename
                    or entry.filename != entry.orig_filename
                    or posixpath.normpath(entry.filename) != entry.filename.rstrip('/')
                    or (entry.external_attr >> 16) & 0o170000 == 0o120000):
                _fail('corrupt_document')
            if entry.flag_bits & 1:
                _fail('encrypted_document')
            if entry.compress_type not in (0, 8):
                _fail('unsupported_document')
            if path.name.lower() == 'vbaproject.bin':
                _fail('unsupported_document')
            if (entry.file_size > limits.zip_entry_bytes
                    or entry.file_size > limits.zip_ratio * entry.compress_size):
                _fail('resource_limit')
        if '[Content_Types].xml' not in names_set:
            _fail('unsupported_document')
        types = _xml(archive.read('[Content_Types].xml'), limits)
        if types.tag != '{http://schemas.openxmlformats.org/package/2006/content-types}Types':
            _fail('unsupported_document')
        overrides = {unquote(node.get('PartName', '')).lstrip('/'): node.get('ContentType', '')
                     for node in types if node.tag.endswith('}Override')}
        defaults = {node.get('Extension', '').lower(): node.get('ContentType', '')
                    for node in types if node.tag.endswith('}Default')}
        for entry in entries:
            payload = archive.read(entry)
            if len(payload) != entry.file_size:
                _fail('corrupt_document')
            content_type = overrides.get(entry.filename, defaults.get(entry.filename.rsplit('.', 1)[-1].lower(), ''))
            if (entry.filename.lower().endswith(('.xml', '.rels'))
                    or content_type.lower().endswith(('+xml', '/xml'))):
                roots[entry.filename] = _xml(payload, limits)
            if entry.filename.startswith('word/media/') and not entry.is_dir():
                _check_image(payload, limits)
        for required in ('[Content_Types].xml', '_rels/.rels', 'word/document.xml'):
            if required not in roots:
                _fail('unsupported_document')
        types = roots['[Content_Types].xml']
        if any('macroenabled' in node.get('ContentType', '').lower()
               or 'vbaproject' in node.get('ContentType', '').lower() for node in types):
            _fail('unsupported_document')
        if not any(node.get('PartName') == '/word/document.xml'
                   and node.get('ContentType') == MAIN_TYPE for node in types):
            _fail('unsupported_document')
        for name, root in roots.items():
            if not name.endswith('.rels'):
                continue
            for relation in root:
                kind = relation.get('Type', '')
                if kind.rsplit('/', 1)[-1].lower() in ('vbaproject', 'vbadata'):
                    _fail('unsupported_document')
                if relation.get('TargetMode') == 'External':
                    continue
                resolved = _relationship_target(name, relation.get('Target', ''))
                if resolved not in names_set:
                    _fail('corrupt_document')
        office_relations = [node for node in roots['_rels/.rels']
                            if node.get('Type', '').rsplit('/', 1)[-1] == 'officeDocument']
        if (len(office_relations) != 1 or office_relations[0].get('TargetMode') == 'External'
                or _relationship_target('_rels/.rels', office_relations[0].get('Target', ''))
                != 'word/document.xml'):
            _fail('unsupported_document')
        root = roots['word/document.xml']
        if root.tag != f'{{{WORD}}}document':
            _fail('unsupported_document')
        if root.find('w:body', NS) is None:
            _fail('corrupt_document')
        if sum(len(node.text or '') for part in roots.values()
                             for node in part.findall('.//w:t', NS)) > limits.document_characters:
            _fail('resource_limit')
    return root


def _normalize(text):
    return ''.join(text.split())


def _cell_text(cell):
    paragraphs = []
    for paragraph in cell.paragraphs:
        pieces = []
        for node in paragraph._p.iter():
            if node.tag == f'{{{WORD}}}t':
                pieces.append(node.text or '')
            elif node.tag == f'{{{WORD}}}tab':
                pieces.append('\t')
            elif node.tag in (f'{{{WORD}}}br', f'{{{WORD}}}cr'):
                if node.get(f'{{{WORD}}}type', 'textWrapping') == 'textWrapping':
                    pieces.append('\n')
        paragraphs.append(''.join(pieces))
    return '\n'.join(paragraphs)


def _has_object(element):
    return any(node.tag.rsplit('}', 1)[-1] in
               ('drawing', 'pict', 'object', 'tbl', 'altChunk', 'txbxContent', 'del')
               for node in element.iter())


def _row_cells(row):
    before = row._tr.find('w:trPr/w:gridBefore', NS)
    column = int(before.get(f'{{{WORD}}}val', '0')) if before is not None else 0
    cells = {}
    for node in row._tr.findall('w:tc', NS):
        span_node = node.find('w:tcPr/w:gridSpan', NS)
        span = int(span_node.get(f'{{{WORD}}}val', '1')) if span_node is not None else 1
        if column < 0 or span < 1 or span > 1000 or column + span > 1000:
            _fail('resource_limit')
        merged = span != 1 or node.find('w:tcPr/w:vMerge', NS) is not None
        for offset in range(span):
            cells[column + offset] = None if merged else _Cell(node, row._parent)
        column += span
    return cells


def _paragraph_text(element):
    return ''.join(node.text or '' for node in element.findall('.//w:t', NS))


def _table_context(table):
    previous = table._tbl.getprevious()
    while previous is not None:
        if previous.tag == f'{{{WORD}}}tbl':
            break
        if previous.tag == f'{{{WORD}}}p':
            text = _normalize(_paragraph_text(previous))
            if text:
                return text
        previous = previous.getprevious()
    return ''


def _opening_count(text):
    compact = _normalize(unicodedata.normalize('NFKC', text))
    if re.fullmatch(r'[0-9]+', compact):
        return int(compact)
    if re.fullmatch(r'[0-9]{1,3}(?:,[0-9]{3})+', compact):
        return int(compact.replace(',', ''))
    return None


def _final_category(tables, skip_index, mail_rows, limits):
    """結論頁 [final]：信件開啟次數最多的信件之郵件種類。

    這是主計畫唯一核准的數值例外：只比較「各單位信件開啟之統計表」總計列中
    各信件的數字大小並取最大值，不做任何計算、補值或推算。並列時依郵件清單順序
    列出不重複的郵件種類；無法唯一判定時回傳缺漏原因。
    回傳 (文字或 None, 缺漏原因, 來源位置)。
    """
    candidates = []
    for index, table in enumerate(tables):
        if index == skip_index or not table.rows:
            continue
        header = _row_cells(table.rows[0])
        columns = sorted(header)
        if len(columns) < 4 or any(header[column] is None or _has_object(header[column]._tc) for column in columns):
            continue
        labels = [_normalize(_cell_text(header[column])) for column in columns]
        if tuple(labels[:2]) == OPENING_FIRST_HEADERS and labels[-1] == OPENING_LAST_HEADER:
            candidates.append((index, table, columns, labels))
    if len(candidates) > 1:
        contextual = [candidate for candidate in candidates if OPENING_CAPTION in _table_context(candidate[1])]
        if len(contextual) == 1:
            candidates = contextual
    if len(candidates) != 1:
        return None, 'ambiguous' if candidates else 'not_found', 'opening_table'
    index, table, columns, labels = candidates[0]
    location = f'table.{index}.total'
    totals = []
    for row in table.rows[1:]:
        cells = _row_cells(row)
        first = cells.get(columns[0])
        if first is not None and _normalize(_cell_text(first)) == OPENING_TOTAL_LABEL:
            totals.append(cells)
    if len(totals) != 1:
        return None, 'ambiguous' if totals else 'not_found', location
    if not mail_rows:
        return None, 'mail_rows_unavailable', location
    numbers = [_normalize(row[0].text) if row[0].text is not None else None for row in mail_rows]
    mail_labels = labels[2:-1]
    if (None in numbers or len(set(numbers)) != len(numbers) or len(set(mail_labels)) != len(mail_labels)
            or set(numbers) != set(mail_labels)):
        return None, 'mail_mismatch', location
    counts = {}
    for column, label in zip(columns[2:-1], mail_labels):
        cell = totals[0].get(column)
        if cell is None or _has_object(cell._tc):
            return None, 'unsupported_structure', location
        text = _cell_text(cell)
        if not text.strip():
            return None, 'empty', location
        count = _opening_count(text)
        if count is None:
            return None, 'invalid_number', location
        counts[label] = count
    highest = max(counts.values())
    if highest == 0:
        return None, 'no_opens', location
    categories, seen = [], set()
    for row, number in zip(mail_rows, numbers):
        if counts[number] != highest:
            continue
        category = row[1].text
        if category is None or not category.strip():
            return None, 'category_missing', location
        if _normalize(category) not in seen:
            seen.add(_normalize(category))
            categories.append(category)
    text = FINAL_SEPARATOR.join(categories)
    if len(text) > limits.cell_characters:
        _fail('resource_limit')
    return text, '', location


def parse_docx(data: bytes, limits: Limits = DEFAULT_LIMITS, *, include_results: bool = False) -> ParsedReport:
    try:
        _preflight(data, limits)
        document = Document(BytesIO(data))
        values = {}
        locations = {}
        missing = []

        def capture(key, text, location, reason='not_found', allow_empty=False, placeholder=None):
            if text is not None and len(text) > limits.cell_characters:
                _fail('resource_limit')
            if text is not None and not allow_empty and not text.strip():
                reason = 'empty'
                text = None
            if text is not None and placeholder and text.strip() == f'[{placeholder}]':
                reason = 'placeholder'
                text = None
            if text is None:
                values[key] = SourceValue(None)
                missing.append(MissingItem(key, reason))
            else:
                values[key] = SourceValue(text)
            locations[key] = location

        tables = document.tables
        cover = tables[0] if tables else None
        paragraphs = []
        cover_reason = 'not_found'
        cover_found = cover is not None and len(cover.rows) == 1 and len(cover.rows[0].cells) == 1
        if cover_found:
            cell = cover.cell(0, 0)
            paragraphs = [paragraph.text for paragraph in cell.paragraphs]
            if len(paragraphs) < 3 or any(text.strip() for text in paragraphs[3:]) or _has_object(cell._tc):
                paragraphs = []
                cover_reason = 'ambiguous_structure'
        for index, key in enumerate(COVER_KEYS):
            capture(key, paragraphs[index] if paragraphs else None,
                    f'cover.paragraph.{index}', cover_reason, placeholder=key)

        def find_table(headers):
            candidates = []
            expected = {_normalize(header) for header in headers}
            for index, table in enumerate(tables):
                if index == 0 and cover_found:
                    continue
                if not table.rows:
                    continue
                cells = _row_cells(table.rows[0])
                actual = {column: _normalize(_cell_text(cell)) for column, cell in cells.items()
                          if cell is not None and not _has_object(cell._tc)}
                overlap = len(expected.intersection(actual.values()))
                if overlap >= 3:
                    candidates.append((index, table, actual))
            if len(candidates) > 1:
                contextual = [candidate for candidate in candidates
                              if any(_normalize(caption) in _table_context(candidate[1])
                                     for caption in CAPTIONS[headers])]
                if len(contextual) == 1:
                    candidates = contextual
            if len(candidates) != 1:
                return None, 'ambiguous' if candidates else 'not_found'
            return candidates[0], 'not_found'

        summary, reason = find_table(SUMMARY_HEADERS)
        for header, key in zip(SUMMARY_HEADERS, SUMMARY_KEYS):
            text = None
            location = 'summary'
            item_reason = reason
            if summary:
                table_index, table, headers = summary
                location = f'table.{table_index}.{header}'
                columns = [column for column, label in headers.items() if label == _normalize(header)]
                if len(table.rows) == 2 and len(columns) == 1:
                    cell = _row_cells(table.rows[1]).get(columns[0])
                    if cell is not None and not _has_object(cell._tc):
                        text = _cell_text(cell)
                elif len(columns) > 1 or len(table.rows) != 2:
                    item_reason = 'ambiguous_structure'
            capture(key, text, location, item_reason, placeholder=key)

        mail, reason = find_table(MAIL_HEADERS)
        mail_rows = []
        if mail:
            table_index, table, headers = mail
            if len(table.rows) - 1 > limits.mail_rows:
                _fail('resource_limit')
            rows = list(table.rows[1:])

            def is_empty(row):
                cells = _row_cells(row)
                return len(cells) == 5 and all(
                    cell is not None and not _has_object(cell._tc) and not _cell_text(cell).strip()
                    for cell in cells.values())

            while rows and is_empty(rows[-1]):
                rows.pop()
            for row_index, row in enumerate(rows):
                if is_empty(row):
                    missing.append(MissingItem(f'mail.{row_index}', 'empty_row'))
                cells = _row_cells(row)
                row_values = []
                for column, header in enumerate(MAIL_HEADERS):
                    text = None
                    columns = [source_column for source_column, label in headers.items()
                               if label == _normalize(header)]
                    item_reason = 'ambiguous' if len(columns) > 1 else 'not_found'
                    if len(columns) == 1:
                        cell = cells.get(columns[0])
                        if cell is not None and not _has_object(cell._tc):
                            text = _cell_text(cell)
                        else:
                            item_reason = 'unsupported_structure'
                    key = f'mail.{row_index}.{column}'
                    capture(key, text, f'table.{table_index}.row.{row_index + 1}.column.{column}',
                            item_reason, allow_empty=column == 4, placeholder=MAIL_KEYS[column])
                    row_values.append(values.pop(key))
                mail_rows.append(tuple(row_values))
            if not mail_rows:
                missing.append(MissingItem('mail_rows', 'not_found'))
        else:
            missing.append(MissingItem('mail_rows', reason))
        people_rates, message_rates, figures = {}, {}, {}
        if include_results:
            people_rates, message_rates, result_missing, result_locations = extract_statistics(document, limits)
            missing.extend(result_missing)
            locations.update(result_locations)
            figures, figure_missing, figure_locations = extract_figures(document, limits)
            missing.extend(figure_missing)
            locations.update(figure_locations)
            final, final_reason, locations['final'] = _final_category(
                tables, 0 if cover_found else None, mail_rows, limits)
            values['final'] = SourceValue(final)
            if final is None:
                missing.append(MissingItem('final', final_reason))
        return ParsedReport(hashlib.sha256(data).hexdigest(), str(uuid4()), values,
                            tuple(missing), mail_rows=tuple(mail_rows), source_locations=locations,
                            people_rates=people_rates, message_rates=message_rates, figures=figures)
    except DocumentError:
        raise
    except ResultResourceLimit:
        raise DocumentError('resource_limit') from None
    except (BadZipFile, LargeZipFile, DefusedXmlException, OSError, ValueError, KeyError, RuntimeError,
            IndexError, TypeError, SafeET.ParseError, OpcError, XMLSyntaxError, NotImplementedError):
        raise DocumentError('corrupt_document') from None


def parse_report_docx(data: bytes, limits: Limits = DEFAULT_LIMITS) -> ParsedReport:
    return parse_docx(data, limits, include_results=True)