"""Finds wikilinks in note pages (fork:notes-graph).

Pure functions without database access. The editor's ``wikiLink`` nodes in
``content.json`` are authoritative, because they carry the target's note id.
Plain ``[[...]]`` text is recognised too, in the JSON's text nodes or, for notes
written as Markdown through the API or tools, in ``content.md``. Code is skipped.
"""

import re
import unicodedata
from dataclasses import dataclass
from typing import Iterable, Optional

WIKILINK_NODE_TYPE = 'wikiLink'
CODE_NODE_TYPES = {'codeBlock', 'code_block'}
CODE_MARK_TYPES = {'code'}

# [[Title]], [[Title#Page]], [[Title|Alias]], [[Title#Page|Alias]]; no brackets or newlines inside.
WIKILINK_PATTERN = re.compile(r'\[\[([^\[\]\n|#]+)(?:#([^\[\]\n|]*))?(?:\|([^\[\]\n]*))?\]\]')
FENCED_CODE_PATTERN = re.compile(r'^(```|~~~).*?^\1[^\n]*$', re.MULTILINE | re.DOTALL)
INLINE_CODE_PATTERN = re.compile(r'(`+)(?!`).+?(?<!`)\1', re.DOTALL)


def normalize_title(title: str) -> str:
    """The key a title is matched by: Unicode NFC, case-folded, whitespace collapsed."""
    return ' '.join(unicodedata.normalize('NFC', title or '').casefold().split())


@dataclass
class ParsedLink:
    target_title: str
    target_key: str
    target_note_id: Optional[str] = None
    target_page_id: Optional[str] = None
    # Page title written after '#', resolved to an id once the target note is known.
    target_page_title: Optional[str] = None
    alias: Optional[str] = None
    occurrences: int = 1

    @property
    def identity(self) -> tuple:
        target = self.target_note_id or self.target_key
        page = self.target_page_id or normalize_title(self.target_page_title or '') or None
        return (target, page)


def _clean(value: Optional[str]) -> Optional[str]:
    value = (value or '').strip()
    return value or None


def _make_link(
    title: Optional[str],
    page_title: Optional[str] = None,
    alias: Optional[str] = None,
    note_id: Optional[str] = None,
    page_id: Optional[str] = None,
) -> Optional[ParsedLink]:
    title = _clean(title)
    note_id = _clean(note_id)
    if not title and not note_id:
        return None
    title = title or note_id
    return ParsedLink(
        target_title=title,
        target_key=normalize_title(title),
        target_note_id=note_id,
        target_page_id=_clean(page_id),
        target_page_title=_clean(page_title),
        alias=_clean(alias),
    )


def links_in_text(text: str) -> list[ParsedLink]:
    links = []
    for match in WIKILINK_PATTERN.finditer(text or ''):
        link = _make_link(match[1], match[2], match[3])
        if link:
            links.append(link)
    return links


def _strip_markdown_code(md: str) -> str:
    md = FENCED_CODE_PATTERN.sub('', md or '')
    return INLINE_CODE_PATTERN.sub('', md)


def links_in_markdown(md: str) -> list[ParsedLink]:
    return links_in_text(_strip_markdown_code(md))


def links_in_document(document: dict) -> list[ParsedLink]:
    """Links in a TipTap/ProseMirror JSON document, in document order."""
    links = []
    stack = [document]
    while stack:
        node = stack.pop()
        if not isinstance(node, dict):
            continue
        node_type = node.get('type')
        if node_type in CODE_NODE_TYPES:
            continue
        if node_type == WIKILINK_NODE_TYPE:
            attrs = node.get('attrs') or {}
            link = _make_link(
                attrs.get('title'),
                attrs.get('pageTitle'),
                attrs.get('alias'),
                attrs.get('noteId'),
                attrs.get('pageId'),
            )
            if link:
                links.append(link)
            continue
        if node_type == 'text':
            marks = {mark.get('type') for mark in node.get('marks') or [] if isinstance(mark, dict)}
            if not marks & CODE_MARK_TYPES:
                links.extend(links_in_text(node.get('text') or ''))
            continue
        stack.extend(reversed(node.get('content') or []))
    return links


def merge_links(links: Iterable[ParsedLink]) -> list[ParsedLink]:
    """One entry per target and page, counting how often it occurs. Keeps first-seen order."""
    merged: dict[tuple, ParsedLink] = {}
    for link in links:
        existing = merged.get(link.identity)
        if existing is None:
            merged[link.identity] = ParsedLink(**{**link.__dict__, 'occurrences': 1})
            continue
        existing.occurrences += 1
        # A later occurrence may carry the id the first one lacked.
        existing.target_note_id = existing.target_note_id or link.target_note_id
        existing.target_page_id = existing.target_page_id or link.target_page_id
        existing.alias = existing.alias or link.alias
    return list(merged.values())


def links_in_page_content(content: Optional[dict]) -> list[ParsedLink]:
    """Links in one page's ``content`` ({json, md, html}), merged per target."""
    if not isinstance(content, dict):
        return []
    document = content.get('json')
    if isinstance(document, dict):
        return merge_links(links_in_document(document))
    md = content.get('md')
    return merge_links(links_in_markdown(md if isinstance(md, str) else ''))


def links_in_note_data(data: Optional[dict]) -> dict[str, list[ParsedLink]]:
    """Links per page id of a note's normalized ``data``."""
    pages = (data or {}).get('pages') or []
    result = {}
    for page in pages:
        if not isinstance(page, dict) or not page.get('id'):
            continue
        links = links_in_page_content(page.get('content'))
        if links:
            result[page['id']] = links
    return result
