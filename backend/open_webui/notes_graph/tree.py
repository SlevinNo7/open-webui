"""Folder tree of the notes the viewer may read (fork:notes-graph).

Builds on upstream's note folders (``note.folder_id`` pointing at ``folder``). A folder is
listed when the viewer may read it (own folder, a grant, or a shared ancestor), and a note
when the viewer may read the note. A readable note in a folder the viewer cannot see goes to
the root, so neither the folder's name nor its id is given away.
"""

from open_webui.models.folders import Folder
from open_webui.models.notes import Note
from open_webui.notes_graph.service import get_group_ids, readable_by
from open_webui.utils.access_control.folders import accessible_folder_ids
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

MAX_TREE_NOTES = 5000


async def get_tree(viewer_id: str, db: AsyncSession, include_folders: bool = True) -> dict:
    group_ids = await get_group_ids(viewer_id, db)

    folders: dict[str, dict] = {}
    if include_folders:
        readable_folders = accessible_folder_ids(viewer_id, group_ids, 'read')
        writable = set((await db.execute(accessible_folder_ids(viewer_id, group_ids, 'write'))).scalars().all())
        rows = (
            await db.execute(
                select(Folder.id, Folder.parent_id, Folder.user_id, Folder.name, Folder.meta).where(
                    Folder.id.in_(readable_folders)
                )
            )
        ).all()
        folders = {
            row.id: {
                'id': row.id,
                'parent_id': row.parent_id,
                'name': row.name,
                'icon': (row.meta or {}).get('icon'),
                'own': row.user_id == viewer_id,
                'write': row.user_id == viewer_id or row.id in writable,
            }
            for row in rows
        }
        # A parent the viewer cannot see, or a parent loop, puts the folder at the root.
        for folder in folders.values():
            if folder['parent_id'] not in folders:
                folder['parent_id'] = None
        for folder in folders.values():
            seen = {folder['id']}
            current = folder['parent_id']
            while current is not None and current not in seen:
                seen.add(current)
                current = folders[current]['parent_id']
            if current is not None:
                folder['parent_id'] = None

    notes = (
        await db.execute(
            readable_by(
                select(Note.id, Note.title, Note.folder_id, Note.user_id, Note.updated_at),
                viewer_id,
                group_ids,
                db,
            )
            .order_by(Note.updated_at.desc())
            .limit(MAX_TREE_NOTES)
        )
    ).all()

    return {
        'folders': sorted(folders.values(), key=lambda folder: (folder['name'] or '').lower()),
        'notes': [
            {
                'id': row.id,
                'title': row.title,
                'folder_id': row.folder_id if row.folder_id in folders else None,
                'own': row.user_id == viewer_id,
                'updated_at': row.updated_at,
            }
            for row in notes
        ],
        'truncated': len(notes) >= MAX_TREE_NOTES,
    }
