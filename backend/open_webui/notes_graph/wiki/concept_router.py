"""OKF properties of a wiki note for the note editor (fork:notes-graph).

Mounted into the notes graph router, so the paths live under /api/v1/notes-graph.
Reading needs read access to the note, changing and confirming need write access,
exactly like editing the note itself.
"""

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from open_webui.constants import ERROR_MESSAGES
from open_webui.internal.db import get_async_session
from open_webui.models.notes import Notes
from open_webui.models.users import Users
from open_webui.notes_graph.wiki import access, concepts
from open_webui.notes_graph.wiki.models import Wikis
from open_webui.routers.notes import check_notes_access
from open_webui.utils.access_control.notes import has_note_access
from open_webui.utils.auth import get_verified_user

router = APIRouter()


async def _note(id: str, user, db: AsyncSession, permission: str):
    await check_notes_access(user, db=db)
    note = await Notes.get_note_by_id(id, db=db)
    if not note:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)
    if user.role != 'admin' and not await has_note_access(user.id, note, permission, db):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.DEFAULT())
    return note


async def _can_write(note, user, db) -> bool:
    return user.role == 'admin' or await has_note_access(user.id, note, 'write', db)


async def _with_names(result: dict, db) -> dict:
    """Adds ``actor_names``: display names for ``human:<user id>`` actors, so the bar never shows raw ids."""
    concept = result.get('concept') or {}
    actors = [(concept.get('generated') or {}).get('by') if isinstance(concept.get('generated'), dict) else None]
    actors.append((result.get('last_verified') or {}).get('by'))
    ids = {a.removeprefix('human:') for a in actors if isinstance(a, str) and a.startswith('human:')}
    users = await Users.get_users_by_user_ids(list(ids), db=db) if ids else []
    result['actor_names'] = {f'human:{u.id}': u.name for u in users}
    return result


async def _wiki_feature_on(request: Request, user, db) -> bool:
    """Whether wikis are switched on and allowed for the user (``access.check_wiki_feature``)."""
    try:
        await access.check_wiki_feature(request, user, db)
    except HTTPException:
        return False
    return True


def _not_in_wiki():
    return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail='This note is not part of a wiki')


@router.get('/notes/{id}/concept')
async def get_note_concept(
    request: Request, id: str, user=Depends(get_verified_user), db: AsyncSession = Depends(get_async_session)
):
    """``{"wiki": null}`` for a note outside any wiki, or when wikis are off for the user."""
    note = await _note(id, user, db, 'read')
    if not await _wiki_feature_on(request, user, db):
        return {'wiki': None}
    found = await concepts.find_wiki_for_note(note, db=db)
    if found is None:
        return {'wiki': None}
    wiki, _ = found
    concept = await Wikis.get_concept_by_note_id(note.id, db=db)
    if concept is not None and concept.wiki_id != wiki.id:
        concept = None
    return await _with_names(concepts.describe(wiki, concept, await _can_write(note, user, db)), db)


@router.post('/notes/{id}/concept')
async def update_note_concept(
    request: Request,
    id: str,
    form_data: concepts.ConceptPropertiesForm,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    note = await _note(id, user, db, 'write')
    await access.check_wiki_feature(request, user, db)
    result = await concepts.update_properties(note, form_data, user, db=db)
    if result is None:
        raise _not_in_wiki()
    return await _with_names(concepts.describe(*result, can_write=True), db)


@router.post('/notes/{id}/concept/verify')
async def verify_note_concept(
    request: Request, id: str, user=Depends(get_verified_user), db: AsyncSession = Depends(get_async_session)
):
    note = await _note(id, user, db, 'write')
    await access.check_wiki_feature(request, user, db)
    result = await concepts.verify(note, user, db=db)
    if result is None:
        raise _not_in_wiki()
    return await _with_names(concepts.describe(*result, can_write=True), db)
