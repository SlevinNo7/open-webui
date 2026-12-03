"""Who may use the wiki feature and a given wiki (fork:notes-graph).

A wiki has the rights of its root folder, like the folder tree (``notes_graph.tree``): whoever
may read the folder may read the wiki, whoever may write to it may change the wiki's settings.
Grants on a subfolder do not reach the wiki itself, the same way they do not reach the parent
folder. Single notes keep their own grants; every note a wiki API returns is still filtered
with ``Notes._has_permission``.

Other wiki steps (editor, export, import, agent) use ``require_wiki`` and ``check_wiki_feature``
so the rules live in one place.
"""

from typing import Literal

from fastapi import HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from open_webui.constants import ERROR_MESSAGES
from open_webui.models.folders import Folder, FolderModel, Folders
from open_webui.notes_graph.service import get_group_ids
from open_webui.notes_graph.wiki.models import WikiModel, Wikis
from open_webui.notes_graph.wiki.settings import WikiGlobalSettings, get_global_settings
from open_webui.routers.folders import check_folders_permission
from open_webui.routers.notes import check_notes_access
from open_webui.utils.access_control.folders import accessible_folder_ids, has_folder_access

Permission = Literal['read', 'write']


def _forbidden(detail: str | None = None) -> HTTPException:
    return HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=detail or ERROR_MESSAGES.ACCESS_PROHIBITED)


def _not_found() -> HTTPException:
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)


async def may_use_wiki(user, settings: WikiGlobalSettings, db: AsyncSession) -> bool:
    """The admin switch and group restriction, without the notes and folders permissions."""
    if not settings.enabled:
        return False
    if user.role == 'admin' or settings.access == 'all':
        return True
    return bool(set(settings.group_ids) & set(await get_group_ids(user.id, db)))


async def check_wiki_feature(request: Request, user, db: AsyncSession) -> WikiGlobalSettings:
    """Raises 403 unless notes, folders and wikis are on and allowed for the user."""
    await check_notes_access(user, db=db)
    await check_folders_permission(request, user, db=db)
    settings = await get_global_settings(db=db)
    if not settings.enabled:
        raise _forbidden(ERROR_MESSAGES.FEATURE_DISABLED('Wiki'))
    if not await may_use_wiki(user, settings, db):
        raise _forbidden()
    return settings


async def folder_permission(user_id: str, folder: FolderModel, db: AsyncSession) -> Permission | None:
    if await has_folder_access(user_id, folder, 'write', db):
        return 'write'
    if await has_folder_access(user_id, folder, 'read', db):
        return 'read'
    return None


async def ancestor_folder_ids(folder: FolderModel, db: AsyncSession) -> list[str]:
    """The folder's parents, nearest first. Stops at a missing parent or a loop."""
    ids: list[str] = []
    seen = {folder.id}
    parent_id = folder.parent_id
    while parent_id and parent_id not in seen:
        seen.add(parent_id)
        parent = await Folders.get_folder_by_id(parent_id, db=db)
        if not parent:
            break
        ids.append(parent.id)
        parent_id = parent.parent_id
    return ids


async def descendant_folder_ids(folder_id: str, db: AsyncSession) -> list[str]:
    """Every folder below the folder, at any depth (without the folder itself)."""
    tree = select(Folder.id).where(Folder.parent_id == folder_id).cte('wiki_subfolders', recursive=True)
    # UNION (not UNION ALL) terminates even if a parent loop exists.
    tree = tree.union(select(Folder.id).join(tree, Folder.parent_id == tree.c.id))
    return [row for row in (await db.execute(select(tree.c.id))).scalars().all() if row != folder_id]


async def get_wiki_for_folder(folder: FolderModel, db: AsyncSession) -> WikiModel | None:
    """The wiki the folder belongs to: rooted at the folder itself or at one of its parents."""
    for folder_id in [folder.id, *await ancestor_folder_ids(folder, db)]:
        wiki = await Wikis.get_wiki_by_root_folder_id(folder_id, db=db)
        if wiki:
            return wiki
    return None


async def require_wiki(id: str, user, permission: Permission, db: AsyncSession) -> tuple[WikiModel, Permission]:
    """The wiki, if the user has ``permission`` on its root folder; 404 if the user may not see it at all.

    Returns the wiki and the user's actual permission ('read' or 'write').
    """
    wiki = await Wikis.get_wiki_by_id(id, db=db)
    if not wiki:
        raise _not_found()
    folder = await Folders.get_folder_by_id(wiki.root_folder_id, db=db)
    actual = await folder_permission(user.id, folder, db) if folder else None
    if actual is None:
        # Do not tell whether a wiki the user cannot see exists.
        raise _not_found()
    if permission == 'write' and actual != 'write':
        raise _forbidden()
    return wiki, actual


async def readable_wikis(user_id: str, db: AsyncSession) -> list[tuple[WikiModel, Permission]]:
    """Wikis whose root folder the user may read, with the user's permission on each."""
    group_ids = await get_group_ids(user_id, db)
    readable = set((await db.execute(accessible_folder_ids(user_id, group_ids, 'read'))).scalars().all())
    if not readable:
        return []
    writable = set((await db.execute(accessible_folder_ids(user_id, group_ids, 'write'))).scalars().all())
    wikis = await Wikis.get_wikis_by_root_folder_ids(sorted(readable), db=db)
    return [
        (wiki, 'write' if wiki.root_folder_id in writable else 'read')
        for wiki in sorted(wikis, key=lambda wiki: wiki.name.lower())
    ]
