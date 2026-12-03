"""Entry points that upstream's note model calls (fork:notes-graph).

Indexing must never break saving a note: errors are logged and swallowed, and
the next save or a reindex repairs the index.
"""

import logging
from typing import Optional

from sqlalchemy.ext.asyncio import AsyncSession

log = logging.getLogger(__name__)


async def on_note_saved(note_id: str, db: Optional[AsyncSession] = None) -> None:
    from open_webui.internal.db import get_async_db_context
    from open_webui.notes_graph.inline_tags import sync_inline_tags
    from open_webui.notes_graph.service import sync_note

    try:
        await sync_note(note_id, db=db)
    except Exception as e:
        log.exception(f'Could not update links of note {note_id}: {e}')
        if db is not None:
            await db.rollback()

    try:
        async with get_async_db_context(db) as session:
            await sync_inline_tags(note_id, session)
    except Exception as e:
        log.exception(f'Could not update inline tags of note {note_id}: {e}')
        if db is not None:
            await db.rollback()


async def on_note_deleted(note_id: str, db: Optional[AsyncSession] = None) -> None:
    from open_webui.internal.db import get_async_db_context
    from open_webui.notes_graph.inline_tags import forget_inline_tags
    from open_webui.notes_graph.service import remove_note

    try:
        await remove_note(note_id, db=db)
        async with get_async_db_context(db) as session:
            await forget_inline_tags(note_id, session)
    except Exception as e:
        log.exception(f'Could not remove links of note {note_id}: {e}')
        if db is not None:
            await db.rollback()


async def on_note_edited(previous, saved, user_id: Optional[str]) -> None:
    """A person saved a note through the editor (REST or collaboration).

    When the title or text changed and the note lies in a wiki, its OKF ``generated``
    becomes this person. Runs in its own session: callers may hold none.
    """
    if not user_id:
        return
    from open_webui.models.users import Users
    from open_webui.notes_graph.wiki.concepts import content_changed, mark_generated_by_human

    try:
        if not content_changed(previous, saved):
            return
        user = await Users.get_user_by_id(user_id)
        if user is not None:
            await mark_generated_by_human(saved, user)
    except Exception as e:
        log.exception(f'Could not update the wiki properties of note {getattr(saved, "id", None)}: {e}')
