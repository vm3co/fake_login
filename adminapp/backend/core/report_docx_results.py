import hashlib
import re
import warnings
from io import BytesIO

from PIL import Image, UnidentifiedImageError

from backend.core.report_presentation_contract import MissingItem, SourceFigure, SourceRate, SourceValue


WORD = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'
NS = {
    'w': WORD,
    'a': 'http://schemas.openxmlformats.org/drawingml/2006/main',
    'r': 'http://schemas.openxmlformats.org/officeDocument/2006/relationships',
    'wp': 'http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing',
}
FIGURE_TITLES = {
    1: '各單位誘騙成功率（信件開啟）前十名排行',
    2: '各單位誘騙成功率（連結點選）前十名排行',
    3: '各單位誘騙成功率（附件開啟）前十名排行',
    4: '各單位信件開啟率排行（前十名）',
    5: '各單位連結點選率排行（前十名）',
    6: '各單位附件開啟率排行（前十名）',
    7: '測試信件之信件開啟率分佈圖',
    8: '測試信件之連結點選率分佈圖',
    9: '測試信件之附件開啟率分佈圖',
    10: '信件開啟封數分佈與人數統計圖',
    11: '連結點選封數分佈與人數統計圖',
    12: '附件開啟封數分佈與人數統計圖',
}
PEOPLE_HEADINGS = {
    'access': '信件開啟誘騙成功率',
    'click': '連結點選誘騙成功率',
    'file': '附件開啟誘騙成功率',
}
MESSAGE_HEADING = '信件開啟、連結點選及附件開啟統計'
ACTIONS = {
    'access': '開啟測試信件',
    'click': '點選測試信件內連結',
    'file': '開啟測試信件內附件',
}
MESSAGE_ACTIONS = {
    'access': '封測試信件曾經被受測者開啟',
    'click': '封測試信件內連結曾經被受測者點選',
    'file': '封測試信件內附件曾經被受測者開啟',
}


class ResultResourceLimit(ValueError):
    pass


def paragraph_text(element):
    pieces = []
    for node in element.iter():
        if node.tag == f'{{{WORD}}}t':
            pieces.append(node.text or '')
        elif node.tag == f'{{{WORD}}}tab':
            pieces.append('\t')
        elif node.tag in (f'{{{WORD}}}br', f'{{{WORD}}}cr'):
            if node.get(f'{{{WORD}}}type', 'textWrapping') == 'textWrapping':
                pieces.append('\n')
    return ''.join(pieces)


def _compact(text):
    return ''.join(character for character in text if not character.isspace())


def _title(text):
    text = _compact(text)
    return re.sub(r'^(?:[壹貳參肆伍陸柒捌玖拾一二三四五六七八九十\d]+[、.．]|[（(][一二三四五六七八九十\d]+[）)])', '', text)


def _is_toc(paragraph):
    style = paragraph.style.name.lower() if paragraph.style is not None else ''
    return (style.startswith(('toc', '目錄'))
            or any('TOC' in (node.text or '').upper() for node in paragraph._p.findall('.//w:instrText', NS))
            or any(node.get(f'{{{WORD}}}anchor', '').startswith('_Toc')
                   for node in paragraph._p.findall('.//w:hyperlink', NS)))


def _is_heading(paragraph):
    if paragraph._p.find('w:pPr/w:outlineLvl', NS) is not None:
        return True
    style = paragraph.style
    visited = set()
    while style is not None and style.style_id not in visited:
        visited.add(style.style_id)
        if style.element.find('w:pPr/w:outlineLvl', NS) is not None:
            return True
        style = style.base_style
    return style is not None


def _section(document, heading):
    paragraphs = [paragraph for paragraph in document.paragraphs if not _is_toc(paragraph)]
    candidates = [index for index, paragraph in enumerate(paragraphs)
                  if _title(paragraph_text(paragraph._p)) == heading]
    if len(candidates) != 1:
        return None, 'ambiguous' if candidates else 'not_found', ''
    start = candidates[0]
    text = []
    known = set(PEOPLE_HEADINGS.values()) | {MESSAGE_HEADING}
    for paragraph in paragraphs[start + 1:]:
        content = paragraph_text(paragraph._p)
        if _is_heading(paragraph) or _title(content) in known:
            break
        text.append(content)
    return '\n'.join(text), 'not_found', f'body.section.{heading}'


def _source_component(text, pattern):
    positions = [index for index, character in enumerate(text) if not character.isspace()]
    compact = ''.join(text[index] for index in positions)
    matches = list(re.finditer(pattern, compact))
    if len(matches) != 1:
        return None, 'ambiguous' if matches else 'not_found'
    start, end = matches[0].span('value')
    if start == end:
        return None, 'empty'
    raw_start = positions[start - 1] + 1 if start else 0
    raw_end = positions[end] if end < len(positions) else len(text)
    value = text[raw_start:raw_end]
    return (value, '') if value.strip() else (None, 'empty')


def extract_statistics(document, limits):
    missing = []
    locations = {}
    people = {}
    messages = {}

    def capture(text, pattern, target, reason, location):
        value, cause = _source_component(text, pattern) if text is not None else (None, reason)
        if value is not None and len(value) > limits.cell_characters:
            raise ResultResourceLimit('resource_limit')
        if value is None:
            missing.append(MissingItem(target, cause))
        locations[target] = location
        return SourceValue(value)

    for action, heading in PEOPLE_HEADINGS.items():
        text, reason, location = _section(document, heading)
        prefix = f'people_rates.{action}'
        denominator = capture(text, r'本次受測人數總計(?P<value>[^。；;]*?)人',
                              f'{prefix}.denominator', reason, location)
        numerator = capture(text, rf'其中{ACTIONS[action]}之受測者共計(?:有)?(?P<value>[^。；;]*?)人',
                            f'{prefix}.numerator', reason, location)
        percentage = capture(text, r'誘騙成功比率(?:為|是)(?P<value>[^，,。；;]*?[%％])',
                             f'{prefix}.percentage', reason, location)
        people[action] = SourceRate(percentage, numerator, denominator)

    text, reason, location = _section(document, MESSAGE_HEADING)
    for action, marker in MESSAGE_ACTIONS.items():
        prefix = f'message_rates.{action}'
        denominator = capture(text, r'發送出(?P<value>[^。；;]*?)封測試信件',
                              f'{prefix}.denominator', reason, location)
        clauses = []
        if text is not None:
            clauses = [clause for clause in re.split(r'[；;。]', text) if marker in _compact(clause)]
        clause = clauses[0] if len(clauses) == 1 else None
        clause_reason = 'ambiguous' if len(clauses) > 1 else reason
        numerator = capture(clause, r'其中(?P<value>[^。；;]*?)封測試信件',
                            f'{prefix}.numerator', clause_reason, location)
        percentage = capture(clause, r'計總測試信件之(?P<value>[^，,。；;]*?[%％])',
                             f'{prefix}.percentage', clause_reason, location)
        messages[action] = SourceRate(percentage, numerator, denominator)
    return people, messages, tuple(missing), locations


def _title_key(text):
    return _compact(text).replace('(', '（').replace(')', '）')


def _caption(text, sequence_field=False):
    content = _title_key(text)
    number = re.match(r'^圖(\d+)[：:、.．]?', content)
    title = content[number.end():] if number else content
    if not number and sequence_field and title.startswith('圖'):
        title = title[1:]
    for figure, expected in FIGURE_TITLES.items():
        if title == expected:
            mismatch = number is not None and number.group(1) != str(figure)
            return figure, 'caption_number_mismatch' if mismatch else ''
    return None


def _graphics(element):
    candidates = []
    for node in element.iter():
        if node.tag not in (f'{{{WORD}}}drawing', f'{{{WORD}}}pict', f'{{{WORD}}}object'):
            continue
        if any(ancestor.tag in (f'{{{WORD}}}drawing', f'{{{WORD}}}pict', f'{{{WORD}}}object')
               for ancestor in node.iterancestors()):
            continue
        candidates.append(node)
    return candidates


def _effects(graphic):
    for transform in graphic.findall('.//a:xfrm', NS):
        if transform.get('rot', '0') != '0' or any(transform.get(key, '0') not in ('0', 'false')
                                                 for key in ('flipH', 'flipV')):
            return True
    for crop in graphic.findall('.//a:srcRect', NS):
        if any(value != '0' for value in crop.attrib.values()):
            return True
    effect_nodes = {'duotone', 'grayscl', 'lum', 'tint', 'clrChange', 'alphaModFix', 'effectLst', 'effectDag'}
    return any(node.tag.rsplit('}', 1)[-1] in effect_nodes for node in graphic.iter())


def _figure_content(document, graphic, limits):
    blips = graphic.findall('.//a:blip', NS)
    if len(blips) != 1:
        return None, 'ambiguous' if len(blips) > 1 else 'unsupported_image'
    blip = blips[0]
    if blip.get(f'{{{NS["r"]}}}link'):
        return None, 'external_image'
    relationship_id = blip.get(f'{{{NS["r"]}}}embed')
    relationship = document.part.rels.get(relationship_id)
    if relationship is None:
        return None, 'not_found'
    if relationship.is_external:
        return None, 'external_image'
    if relationship.reltype.rsplit('/', 1)[-1] != 'image':
        return None, 'unsupported_image'
    content = relationship.target_part.blob
    with warnings.catch_warnings():
        warnings.simplefilter('error', Image.DecompressionBombWarning)
        try:
            with Image.open(BytesIO(content)) as image:
                width, height = image.size
                if width * height > limits.image_pixels:
                    raise ResultResourceLimit('resource_limit')
                image_format = image.format
                if image_format not in ('PNG', 'JPEG'):
                    return None, 'unsupported_image'
                image.verify()
            with Image.open(BytesIO(content)) as image:
                if image.getexif().get(274, 1) != 1 or getattr(image, 'n_frames', 1) != 1:
                    return None, 'unsupported_image_effect'
                image.load()
        except ResultResourceLimit:
            raise
        except (Image.DecompressionBombWarning, Image.DecompressionBombError):
            raise ResultResourceLimit('resource_limit') from None
        except (UnidentifiedImageError, OSError, SyntaxError, ValueError, RuntimeError):
            return None, 'unsupported_image'
    if _effects(graphic):
        return None, 'unsupported_image_effect'
    if graphic.find('.//wp:anchor', NS) is not None:
        return None, 'unsupported_image_layout'
    return SourceFigure(content, image_format, width, height, hashlib.sha256(content).hexdigest(),
                        str(relationship.target_part.partname), relationship_id), ''


def extract_figures(document, limits):
    blocks = list(document.element.body)
    paragraphs = {paragraph._p: paragraph for paragraph in document.paragraphs}
    captions = {figure: [] for figure in FIGURE_TITLES}
    consumed = set()
    for index, block in enumerate(blocks):
        if block not in paragraphs or index in consumed or _is_toc(paragraphs[block]):
            continue
        text = paragraph_text(block)
        field_instructions = [node.text or '' for node in block.findall('.//w:instrText', NS)]
        field_instructions += [node.get(f'{{{WORD}}}instr', '') for node in block.findall('.//w:fldSimple', NS)]
        sequence_field = any(re.search(r'\bSEQ\s+(?:圖|Figure)\b', instruction, re.IGNORECASE)
                             for instruction in field_instructions)
        match = _caption(text, sequence_field)
        end = index
        if match is None and re.fullmatch(r'圖\s*\d+\s*[：:、.．]?', text.strip()):
            for following in range(index + 1, len(blocks)):
                next_block = blocks[following]
                if next_block not in paragraphs or _is_toc(paragraphs[next_block]) or _graphics(next_block):
                    break
                next_text = paragraph_text(next_block)
                if not next_text.strip():
                    continue
                match = _caption(text + next_text)
                if match:
                    end = following
                    consumed.add(following)
                break
        if match:
            figure, reason = match
            captions[figure].append((index, end, reason))

    def nearby(start, direction):
        found = []
        cursor = start
        while 0 <= cursor < len(blocks):
            block = blocks[cursor]
            if block not in paragraphs or _is_toc(paragraphs[block]):
                break
            if paragraph_text(block).strip():
                break
            graphics = _graphics(block)
            found.extend(graphics)
            cursor += direction
        return found

    targets = {}
    following_targets = set()
    alternate_targets = {}
    reasons = {}
    locations = {}
    for figure, matches in captions.items():
        key = f'figures.{figure}'
        locations[key] = ''
        if len(matches) != 1:
            reasons[figure] = 'ambiguous' if matches else 'not_found'
            continue
        start, end, reason = matches[0]
        locations[key] = f'body.paragraph.{start}.caption'
        if reason:
            reasons[figure] = reason
            continue
        graphics = _graphics(blocks[start])
        if end != start:
            graphics += _graphics(blocks[end])
        if not graphics:
            graphics = nearby(start - 1, -1)
            if graphics:
                alternate_targets[figure] = nearby(end + 1, 1)
        if not graphics:
            graphics = nearby(end + 1, 1)
            following_targets.add(figure)
        if len(graphics) != 1:
            reasons[figure] = 'ambiguous' if graphics else 'not_found'
            continue
        targets[figure] = graphics[0]

    for figure in tuple(following_targets):
        if figure in targets and any(other not in following_targets and other != figure
                                     and candidate is targets[figure]
                                     for other, candidate in targets.items()):
            del targets[figure]
            reasons[figure] = 'not_found'
    original_targets = dict(targets)
    reserved = []
    extra_titles = {'受測者信件開啟封數排行', '受測者連結點選封數排行', '受測者附件開啟封數排行'}
    for index, block in enumerate(blocks):
        if block in paragraphs and not _is_toc(paragraphs[block]):
            text = _compact(paragraph_text(block))
            if re.match(r'^圖(?:13|14|15)(?!\d)', text) or text in extra_titles:
                reserved.extend(nearby(index - 1, -1))
    for figure, alternatives in alternate_targets.items():
        if figure in targets and any(not any(candidate is alternative for candidate in reserved)
                                     and not any(other != figure and candidate is alternative
                                                 for other, candidate in original_targets.items())
                                     for alternative in alternatives):
            del targets[figure]
            reasons[figure] = 'ambiguous'
    figures = {}
    total_pixels = 0
    for figure, graphic in targets.items():
        if sum(candidate is graphic for candidate in targets.values()) != 1:
            reasons[figure] = 'ambiguous'
            continue
        content, reason = _figure_content(document, graphic, limits)
        if content is None:
            reasons[figure] = reason
            continue
        total_pixels += content.width * content.height
        if total_pixels > limits.figure_total_pixels:
            raise ResultResourceLimit('resource_limit')
        figures[figure] = content
    missing = tuple(MissingItem(f'figures.{figure}', reasons[figure])
                    for figure in FIGURE_TITLES if figure not in figures)
    return figures, missing, locations