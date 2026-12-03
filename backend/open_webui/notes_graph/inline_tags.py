"""#tags written in a note's text become the note's tags (fork:notes-graph).

Obsidian-style: ``#projekt`` or ``#projekt/alpha`` anywhere in the text tags the note.
Tags are stored with upstream's tag tables (``resource_tag``) in the owner's tags,
exactly like tags added in the tag menu, so filters and the graph see them.

Only tags this sync added are removed again when their last ``#tag`` disappears;
a tag added by hand stays. The record of synced tags lives in ``note_graph_meta``.
"""

import json
import re
from typing import Iterable, Optional

from open_webui.models.notes import Note, normalize_pages
from open_webui.models.tags import Tags, get_tag_id
from open_webui.notes_graph.parser import (
    CODE_MARK_TYPES,
    CODE_NODE_TYPES,
    WIKILINK_NODE_TYPE,
    WIKILINK_PATTERN,
    _strip_markdown_code,
)
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

# Not after a word character, '#', '&' (HTML entities) or '/' (URL fragments).
INLINE_TAG_PATTERN = re.compile(r'(?<![\w#&/])#(\w[\w/-]*)')
MAX_TAG_LENGTH = 64


def _meta_key(note_id: str) -> str:
    return f'inline_tags:{note_id}'


def tags_in_text(text: str) -> list[str]:
    text = WIKILINK_PATTERN.sub(' ', text or '')
    tags = []
    for match in INLINE_TAG_PATTERN.finditer(text):
        name = match[1].rstrip('/-')
        # '#1' or '#2024' are numbers, not tags (as in Obsidian).
        if not name or re.fullmatch(r'[\d_]+', name) or len(name) > MAX_TAG_LENGTH:
            continue
        tags.append(name)
    return tags


def tags_in_document(document: dict) -> list[str]:
    tags = []
    stack = [document]
    while stack:
        node = stack.pop()
        if not isinstance(node, dict) or node.get('type') in CODE_NODE_TYPES | {WIKILINK_NODE_TYPE}:
            continue
        if node.get('type') == 'text':
            marks = {mark.get('type') for mark in node.get('marks') or [] if isinstance(mark, dict)}
            if not marks & CODE_MARK_TYPES:
                tags.extend(tags_in_text(node.get('text') or ''))
            continue
        stack.extend(reversed(node.get('content') or []))
    return tags


def tags_in_page_content(content: Optional[dict]) -> list[str]:
    if not isinstance(content, dict):
        return []
    if isinstance(content.get('json'), dict):
        return tags_in_document(content['json'])
    md = content.get('md')
    return tags_in_text(_strip_markdown_code(md if isinstance(md, str) else ''))


def unique_tags(names: Iterable[str]) -> dict[str, str]:
    """{tag id: name as first written}, in order of appearance; 'none' is reserved."""
    result: dict[str, str] = {}
    for name in names:
        tag_id = get_tag_id(name)
        if tag_id and tag_id != 'none' and tag_id not in result:
            result[tag_id] = name
    return result


def tags_in_note_data(data: Optional[dict]) -> dict[str, str]:
    pages = (data or {}).get('pages') or []
    return unique_tags(
        name for page in pages if isinstance(page, dict) for name in tags_in_page_content(page.get('content'))
    )


async def sync_inline_tags(note_id: str, db: AsyncSession) -> None:
    from open_webui.notes_graph.service import get_meta, set_meta

    note = (await db.execute(select(Note).where(Note.id == note_id))).scalars().first()
    if note is None:
        return
    inline = tags_in_note_data(normalize_pages(note.data, note.title))
    raw = await get_meta(_meta_key(note_id), db=db)
    synced: list[str] = json.loads(raw) if raw else []
    if not inline and not synced:
        return

    current = {tag.id for tag in await Tags.get_tags_by_resource('note', note_id, db=db)}
    added = [tag_id for tag_id in inline if tag_id not in current]
    removed = [tag_id for tag_id in synced if tag_id not in inline and tag_id in current]
    for tag_id in added:
        await Tags.add_tag_to_resource('note', note_id, inline[tag_id], note.user_id, db=db)
    for tag_id in removed:
        await Tags.remove_tag_from_resource('note', note_id, tag_id, note.user_id, db=db)

    # Keep owning a synced tag while its #tag is still written; never claim one added by hand.
    record = sorted({tag_id for tag_id in synced if tag_id in inline} | set(added))
    if record != sorted(synced):
        await set_meta(_meta_key(note_id), json.dumps(record), db=db)


async def forget_inline_tags(note_id: str, db: AsyncSession) -> None:
    from open_webui.notes_graph.models import NoteGraphMeta

    row = await db.get(NoteGraphMeta, _meta_key(note_id))
    if row is not None:
        await db.delete(row)
        await db.commit()
