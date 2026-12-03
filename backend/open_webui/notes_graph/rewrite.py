"""Turns plain-text mentions of a note's title into wikilinks (fork:notes-graph).

Pure functions without database access. A page keeps three representations,
so each is rewritten on its own terms: the editor's JSON (text nodes are split
around a new ``wikiLink`` node), the HTML (only text between tags is touched)
and the Markdown. Code, existing ``[[...]]`` links and wikilink nodes are left alone.
A mention written differently from the title keeps its wording as the alias.
"""

import copy
import html
import re
from typing import Optional

from open_webui.notes_graph.parser import (
    CODE_MARK_TYPES,
    CODE_NODE_TYPES,
    FENCED_CODE_PATTERN,
    INLINE_CODE_PATTERN,
    WIKILINK_NODE_TYPE,
    WIKILINK_PATTERN,
)

# Characters that cannot appear in a wikilink title.
INVALID_TITLE_CHARACTERS = re.compile(r'[\[\]|#\n]')


def linkable_title(title: str) -> Optional[str]:
    """The title as it is written inside ``[[...]]``, or None if it cannot be linked."""
    title = ' '.join((title or '').split())
    if len(title) < 2 or INVALID_TITLE_CHARACTERS.search(title):
        return None
    return title


def _pattern(title: str) -> re.Pattern:
    return re.compile(r'(?<!\w)' + re.escape(title) + r'(?!\w)', re.IGNORECASE)


def mention_spans(text: str, title: str, skip: list[tuple[int, int]] = ()) -> list[tuple[int, int]]:
    """Whole-word, case-insensitive matches of ``title`` outside ``[[...]]`` and ``skip``."""
    blocked = [*skip, *((m.start(), m.end()) for m in WIKILINK_PATTERN.finditer(text))]
    return [
        (m.start(), m.end())
        for m in _pattern(title).finditer(text)
        if not any(start < m.end() and m.start() < end for start, end in blocked)
    ]


def _alias(title: str, written: str) -> Optional[str]:
    return None if written == title else written


def wikilink_markdown(title: str, written: str) -> str:
    alias = _alias(title, written)
    return f'[[{title}|{alias}]]' if alias else f'[[{title}]]'


def markdown_mention_spans(md: str, title: str) -> list[tuple[int, int]]:
    """Mentions in Markdown, outside fenced and inline code."""
    md = md or ''
    code = [(m.start(), m.end()) for m in FENCED_CODE_PATTERN.finditer(md)]
    code += [
        (m.start(), m.end())
        for m in INLINE_CODE_PATTERN.finditer(md)
        if not any(start <= m.start() < end for start, end in code)
    ]
    return mention_spans(md, title, code)


def link_mentions_in_markdown(md: str, title: str) -> tuple[str, int]:
    md = md or ''
    spans = markdown_mention_spans(md, title)
    for start, end in reversed(spans):
        md = md[:start] + wikilink_markdown(title, md[start:end]) + md[end:]
    return md, len(spans)


def wikilink_node(note_id: str, title: str, written: str) -> dict:
    return {
        'type': WIKILINK_NODE_TYPE,
        'attrs': {
            'noteId': note_id,
            'pageId': None,
            'title': title,
            'pageTitle': None,
            'alias': _alias(title, written),
        },
    }


def _split_text_node(node: dict, note_id: str, title: str) -> tuple[list[dict], int]:
    text = node.get('text') or ''
    if any(mark.get('type') in CODE_MARK_TYPES for mark in node.get('marks') or []):
        return [node], 0
    spans = mention_spans(text, title)
    if not spans:
        return [node], 0
    pieces, cursor = [], 0
    for start, end in spans:
        if start > cursor:
            pieces.append({**node, 'text': text[cursor:start]})
        # Marks stay on the text around it: the collaborative editor keeps none on inline nodes.
        pieces.append(wikilink_node(note_id, title, text[start:end]))
        cursor = end
    if cursor < len(text):
        pieces.append({**node, 'text': text[cursor:]})
    return pieces, len(spans)


def link_mentions_in_json(doc: Optional[dict], note_id: str, title: str) -> tuple[Optional[dict], int]:
    if not isinstance(doc, dict):
        return doc, 0
    doc = copy.deepcopy(doc)
    count = 0

    def visit(node: dict):
        nonlocal count
        if node.get('type') in CODE_NODE_TYPES or node.get('type') == WIKILINK_NODE_TYPE:
            return
        children = node.get('content')
        if not isinstance(children, list):
            return
        result = []
        for child in children:
            if not isinstance(child, dict):
                result.append(child)
            elif child.get('type') == 'text':
                pieces, found = _split_text_node(child, note_id, title)
                result.extend(pieces)
                count += found
            else:
                visit(child)
                result.append(child)
        node['content'] = result

    visit(doc)
    return doc, count


TAG_PATTERN = re.compile(r'(<[^>]*>)')
TAG_NAME_PATTERN = re.compile(r'^<\s*(/)?\s*([a-zA-Z0-9-]+)')


def wikilink_html(note_id: str, title: str, written: str) -> str:
    alias = _alias(title, written)
    attrs = (
        f'data-type="wikilink" class="wikilink" data-note-id="{html.escape(note_id)}" data-title="{html.escape(title)}"'
    )
    if alias:
        attrs += f' data-alias="{html.escape(alias)}"'
    return f'<span {attrs}>{html.escape(wikilink_markdown(title, written), quote=False)}</span>'


def link_mentions_in_html(source: str, note_id: str, title: str) -> tuple[str, int]:
    """Rewrites text between tags; skips ``<code>``, ``<pre>`` and existing wikilink spans."""
    parts = TAG_PATTERN.split(source or '')
    code_depth = 0
    # Open spans; True marks a wikilink span, so nested spans inside it are counted too.
    spans: list[bool] = []
    count = 0
    for index, part in enumerate(parts):
        if index % 2 == 1:
            match = TAG_NAME_PATTERN.match(part)
            if not match:
                continue
            closing, name = bool(match[1]), match[2].lower()
            self_closing = part.rstrip('>').rstrip().endswith('/')
            if name in ('code', 'pre'):
                code_depth = max(0, code_depth + (-1 if closing else 1))
            elif name == 'span' and not self_closing:
                if closing:
                    if spans:
                        spans.pop()
                else:
                    spans.append('data-type="wikilink"' in part or (bool(spans) and spans[-1]))
            continue
        if not part or code_depth or (spans and spans[-1]):
            continue
        text = html.unescape(part)
        found = mention_spans(text, title)
        if not found:
            continue
        rebuilt, cursor = [], 0
        for start, end in found:
            rebuilt.append(html.escape(text[cursor:start], quote=False))
            rebuilt.append(wikilink_html(note_id, title, text[start:end]))
            cursor = end
        rebuilt.append(html.escape(text[cursor:], quote=False))
        parts[index] = ''.join(rebuilt)
        count += len(found)
    return ''.join(parts), count


def link_mentions_in_content(content: dict, note_id: str, title: str) -> tuple[dict, int]:
    """New page content with every mention linked, and the number of mentions found.

    The count comes from the representation the editor shows first (JSON, else HTML,
    else Markdown), so it matches what the user sees.
    """
    content = content or {}
    doc, json_count = link_mentions_in_json(content.get('json'), note_id, title)
    page_html, html_count = link_mentions_in_html(content.get('html') or '', note_id, title)
    md, md_count = link_mentions_in_markdown(content.get('md') or '', title)
    if isinstance(content.get('json'), dict):
        count = json_count
    elif content.get('html'):
        count = html_count
    else:
        count = md_count
    return {**content, 'json': doc, 'html': page_html, 'md': md}, count
