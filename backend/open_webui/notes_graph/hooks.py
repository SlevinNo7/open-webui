"""Entry points that upstream's note model calls (fork:notes-graph).

Indexing must never break saving a note: errors are logged and swallowed, and
the next save or a reindex repairs the index.
"""

import logging
from typing import Optional

from sqlalchemy.ext.asyncio import AsyncSession

log = logging.getLogger(__name__)


async def on_note_saved(note_id: str, db: Optional[AsyncSession] = None) -> None:
    from open_webui.notes_graph.service import sync_note

    try:
        await sync_note(note_id, db=db)
    except Exception as e:
        log.exception(f'Could not update links of note {note_id}: {e}')
        if db is not None:
            await db.rollback()


async def on_note_deleted(note_id: str, db: Optional[AsyncSession] = None) -> None:
    from open_webui.notes_graph.service import remove_note

    try:
        await remove_note(note_id, db=db)
    except Exception as e:
        log.exception(f'Could not remove links of note {note_id}: {e}')
        if db is not None:
            await db.rollback()
