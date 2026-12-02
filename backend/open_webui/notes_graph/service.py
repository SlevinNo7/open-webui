"""Keeps the note_link index in step with the notes (fork:notes-graph).

Links are resolved from the point of view of the source note's owner: a link
only points at a note that owner may read. Every view built on this index
(backlinks, graph, suggestions) filters again by the viewer's own read access.
"""

import asyncio
import logging
import time
import uuid
from dataclasses import dataclass, field
from typing import Optional

from open_webui.internal.db import get_async_db_context
from open_webui.models.groups import Groups
from open_webui.models.notes import Note, Notes, normalize_pages
from open_webui.notes_graph.models import NoteGraphMeta, NoteLink
from open_webui.notes_graph.parser import ParsedLink, links_in_note_data, normalize_title
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

log = logging.getLogger(__name__)

# Bump when parsing or resolution changes, so existing installations rebuild the index once.
INDEX_VERSION = '1'
INDEX_VERSION_KEY = 'index_version'
REINDEX_BATCH_SIZE = 200


async def get_group_ids(user_id: str, db: AsyncSession) -> list[str]:
    groups = await Groups.get_groups_by_member_id(user_id, db=db, include_inherited=True)
    return [group.id for group in groups]


def readable_by(stmt, user_id: str, group_ids: list[str], db: AsyncSession):
    """Restrict a ``select`` over ``Note`` to notes the user may read: owner, grants, shared folders."""
    return Notes._has_permission(db, stmt, {'user_id': user_id, 'group_ids': group_ids}, 'read')


@dataclass
class Resolver:
    """Resolves links for one source owner, caching lookups for the duration of a sync."""

    owner_id: str
    db: AsyncSession
    group_ids: Optional[list[str]] = None
    _by_id: dict = field(default_factory=dict)
    _by_key: dict = field(default_factory=dict)

    async def _groups(self) -> list[str]:
        if self.group_ids is None:
            self.group_ids = await get_group_ids(self.owner_id, self.db)
        return self.group_ids

    async def note_by_id(self, note_id: str) -> Optional[Note]:
        if note_id not in self._by_id:
            stmt = readable_by(select(Note).where(Note.id == note_id), self.owner_id, await self._groups(), self.db)
            self._by_id[note_id] = (await self.db.execute(stmt)).scalars().first()
        return self._by_id[note_id]

    async def note_by_title(self, title: str) -> Optional[Note]:
        key = normalize_title(title)
        if key not in self._by_key:
            # SQL narrows by lower(trim(title)); Python applies the exact normalization.
            stmt = select(Note).where(func.lower(func.trim(Note.title)) == title.strip().lower())
            stmt = readable_by(stmt, self.owner_id, await self._groups(), self.db)
            candidates = [note for note in (await self.db.execute(stmt)).scalars().all()]
            candidates = [note for note in candidates if normalize_title(note.title) == key]
            # Prefer the owner's own note, then the most recently edited one.
            candidates.sort(key=lambda note: (note.user_id != self.owner_id, -(note.updated_at or 0)))
            self._by_key[key] = candidates[0] if candidates else None
        return self._by_key[key]

    async def resolve(self, link: ParsedLink) -> tuple[Optional[str], Optional[str]]:
        target = None
        if link.target_note_id:
            target = await self.note_by_id(link.target_note_id)
        if target is None:
            target = await self.note_by_title(link.target_title)
        if target is None:
            return None, None
        return target.id, resolve_page_id(target, link.target_page_id, link.target_page_title)


def resolve_page_id(note: Note, page_id: Optional[str], page_title: Optional[str]) -> Optional[str]:
    if not page_id and not page_title:
        return None
    pages = normalize_pages(note.data, note.title)['pages']
    if page_id and any(page['id'] == page_id for page in pages):
        return page_id
    if page_title:
        key = normalize_title(page_title)
        for page in pages:
            if normalize_title(page.get('title') or '') == key:
                return page['id']
    return None


def _signature(row: dict) -> tuple:
    # Strings only, so signatures with unresolved (None) values still sort.
    return tuple(
        '' if row.get(column) is None else str(row.get(column))
        for column in (
            'source_page_id',
            'target_note_id',
            'target_page_id',
            'target_page_title',
            'target_title',
            'target_key',
            'alias',
            'occurrences',
        )
    )


async def sync_note(note_id: str, db: Optional[AsyncSession] = None) -> None:
    """Rebuild the outgoing links of one note and resolve links that were waiting for it."""
    async with get_async_db_context(db) as db:
        note = (await db.execute(select(Note).where(Note.id == note_id))).scalars().first()
        if note is None:
            await remove_note(note_id, db=db)
            return

        data = normalize_pages(note.data, note.title)
        resolver = Resolver(owner_id=note.user_id, db=db)
        now = time.time_ns()
        rows = []
        for page_id, links in links_in_note_data(data).items():
            for link in links:
                target_note_id, target_page_id = await resolver.resolve(link)
                rows.append(
                    {
                        'source_note_id': note.id,
                        'source_page_id': page_id,
                        'target_note_id': target_note_id,
                        'target_page_id': target_page_id,
                        'target_page_title': link.target_page_title,
                        'target_title': link.target_title,
                        'target_key': link.target_key,
                        'alias': link.alias,
                        'occurrences': link.occurrences,
                    }
                )

        existing = (await db.execute(select(NoteLink).where(NoteLink.source_note_id == note.id))).scalars().all()
        existing_signatures = sorted(
            _signature({column: getattr(row, column) for column in NoteLink.__table__.columns.keys()})
            for row in existing
        )
        if existing_signatures != sorted(_signature(row) for row in rows):
            await db.execute(delete(NoteLink).where(NoteLink.source_note_id == note.id))
            for row in rows:
                db.add(NoteLink(id=str(uuid.uuid4()), created_at=now, **row))
            await db.commit()

        await resolve_waiting_links(note, db=db)


async def resolve_waiting_links(note: Note, db: AsyncSession) -> int:
    """Point unresolved links with this note's title at it, where their owner may read it."""
    key = normalize_title(note.title)
    if not key:
        return 0
    rows = (
        await db.execute(
            select(NoteLink, Note.user_id)
            .join(Note, Note.id == NoteLink.source_note_id)
            .where(NoteLink.target_note_id.is_(None), NoteLink.target_key == key)
        )
    ).all()
    resolved = 0
    readable_for: dict[str, bool] = {}
    for link, owner_id in rows:
        if owner_id not in readable_for:
            readable_for[owner_id] = await Resolver(owner_id=owner_id, db=db).note_by_id(note.id) is not None
        if not readable_for[owner_id]:
            continue
        link.target_note_id = note.id
        link.target_page_id = resolve_page_id(note, None, link.target_page_title)
        resolved += 1
    if resolved:
        await db.commit()
    return resolved


async def remove_note(note_id: str, db: Optional[AsyncSession] = None) -> None:
    """Drop a deleted note's outgoing links; links to it become unresolved again."""
    async with get_async_db_context(db) as db:
        await db.execute(delete(NoteLink).where(NoteLink.source_note_id == note_id))
        await db.execute(
            update(NoteLink)
            .where(NoteLink.target_note_id == note_id)
            .values(target_note_id=None, target_page_id=None)
            .execution_options(synchronize_session=False)
        )
        await db.commit()


async def reindex_all(db: Optional[AsyncSession] = None) -> int:
    """Rebuild the whole index. Safe to run at any time; every note is synced on its own."""
    async with get_async_db_context(db) as db:
        note_ids = (await db.execute(select(Note.id).order_by(Note.created_at))).scalars().all()
        known = set(note_ids)
        stale = (await db.execute(select(NoteLink.source_note_id).distinct())).scalars().all()
        for note_id in stale:
            if note_id not in known:
                await remove_note(note_id, db=db)
        for start in range(0, len(note_ids), REINDEX_BATCH_SIZE):
            for note_id in note_ids[start : start + REINDEX_BATCH_SIZE]:
                try:
                    await sync_note(note_id, db=db)
                except Exception as e:
                    await db.rollback()
                    log.warning(f'Could not index links of note {note_id}: {e}')
        # Second pass: links written before their target's sync ran now resolve too.
        for note in (await db.execute(select(Note))).scalars().all():
            await resolve_waiting_links(note, db=db)
        await set_meta(INDEX_VERSION_KEY, INDEX_VERSION, db=db)
        return len(note_ids)


async def get_meta(key: str, db: Optional[AsyncSession] = None) -> Optional[str]:
    async with get_async_db_context(db) as db:
        row = await db.get(NoteGraphMeta, key)
        return row.value if row else None


async def set_meta(key: str, value: str, db: Optional[AsyncSession] = None) -> None:
    async with get_async_db_context(db) as db:
        row = await db.get(NoteGraphMeta, key)
        if row is None:
            db.add(NoteGraphMeta(key=key, value=value, updated_at=time.time_ns()))
        else:
            row.value = value
            row.updated_at = time.time_ns()
        await db.commit()


_index_ready = False
_index_lock = asyncio.Lock()


async def ensure_index(db: Optional[AsyncSession] = None) -> None:
    """Build the index once per index version, e.g. for notes that existed before the fork."""
    global _index_ready
    if _index_ready:
        return
    async with _index_lock:
        if _index_ready:
            return
        if await get_meta(INDEX_VERSION_KEY, db=db) != INDEX_VERSION:
            count = await reindex_all(db=db)
            log.info(f'Notes graph index built for {count} notes')
        _index_ready = True
