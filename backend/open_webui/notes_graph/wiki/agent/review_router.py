"""HTTP API for the history of a wiki and the review of proposals (fork:notes-graph).

Mounted next to the agent router at /api/v1/notes-graph/wiki. Reading the history needs read
access to the wiki, and only changes of notes the viewer may read are listed
(``review.visible_changes``). Accepting and rejecting needs write access to the wiki and to
the note. Undo lives in the agent router (``/changes/{id}/undo``, ``/jobs/{id}/undo``).
"""

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from open_webui.constants import ERROR_MESSAGES
from open_webui.internal.db import get_async_session
from open_webui.models.notes import Notes
from open_webui.notes_graph.wiki import access
from open_webui.notes_graph.wiki.agent import review
from open_webui.notes_graph.wiki.agent.config import effective_config
from open_webui.notes_graph.wiki.models import ChangeStatus, WikiModel, Wikis
from open_webui.utils.access_control.notes import has_note_access
from open_webui.utils.auth import get_verified_user

router = APIRouter()


class ReviewForm(BaseModel):
    decision: Literal['accept', 'reject']
    # Either these proposals or every open proposal of a job (or of the wiki, if neither is given).
    change_ids: list[str] | None = None
    job_id: str | None = None
    force: bool = False


async def _wiki(request: Request, wiki_id: str, user, permission: str, db: AsyncSession) -> tuple[WikiModel, str]:
    await access.check_wiki_feature(request, user, db)
    return await access.require_wiki(wiki_id, user, permission, db)


async def _visible_change(wiki: WikiModel, change_id: str, user, permission: str):
    change = await Wikis.get_change_by_id(change_id)
    if change is None or change.wiki_id != wiki.id or not await review.visible_changes([change], user, permission):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)
    return change


def _errors(e: Exception) -> HTTPException:
    if isinstance(e, review.UndoConflict):
        return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e))
    if isinstance(e, PermissionError):
        return HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.ACCESS_PROHIBITED)
    return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))


@router.get('/{wiki_id}/history')
async def get_history(
    request: Request,
    wiki_id: str,
    note_id: str | None = None,
    job_id: str | None = None,
    status_filter: ChangeStatus | None = Query(default=None, alias='status'),
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    """Changes of the wiki (or of one note or job), newest first, without their snapshots."""
    wiki, permission = await _wiki(request, wiki_id, user, 'read', db)
    changes = await Wikis.get_changes(
        wiki.id, note_id=note_id, job_id=job_id, status=status_filter, skip=skip, limit=limit
    )
    visible = await review.visible_changes(changes, user, permission)
    return {
        'items': [review.summary(c) for c in visible],
        'autonomy': (await effective_config(wiki, db))['autonomy'],
        'can_review': permission == 'write',
        # Lets the client page on although some rows were hidden.
        'next_skip': skip + len(changes) if len(changes) == limit else None,
    }


@router.get('/notes/{note_id}/history')
async def get_note_history(
    request: Request,
    note_id: str,
    limit: int = Query(default=50, ge=1, le=200),
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    """Wiki changes of one note, for the note editor. Empty when the note is in no wiki."""
    await access.check_wiki_feature(request, user, db)
    note = await Notes.get_note_by_id(note_id, db=db)
    if note is None or not await has_note_access(user.id, note, 'read', db=db):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)
    changes = await Wikis.get_changes_by_note_id(note_id, limit=limit, db=db)
    if not changes:
        return {'wiki_id': None, 'items': [], 'pending': 0}
    # A note belongs to one wiki; changes of other wikis (after a move) are left out.
    wiki_id = changes[0].wiki_id
    try:
        _, permission = await access.require_wiki(wiki_id, user, 'read', db)
    except HTTPException:
        return {'wiki_id': None, 'items': [], 'pending': 0}
    items = [review.summary(c) for c in changes if c.wiki_id == wiki_id]
    return {
        'wiki_id': wiki_id,
        'items': items,
        'pending': sum(1 for i in items if i['status'] == 'pending'),
        'can_review': permission == 'write',
    }


@router.get('/{wiki_id}/changes/{change_id}')
async def get_change(
    request: Request,
    wiki_id: str,
    change_id: str,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    """One change with its line diff (frontmatter and body, before → after)."""
    wiki, permission = await _wiki(request, wiki_id, user, 'read', db)
    return review.detail(await _visible_change(wiki, change_id, user, permission))


@router.post('/{wiki_id}/changes/{change_id}/accept')
async def accept_change(
    request: Request,
    wiki_id: str,
    change_id: str,
    force: bool = False,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    wiki, permission = await _wiki(request, wiki_id, user, 'write', db)
    change = await _visible_change(wiki, change_id, user, permission)
    try:
        return review.summary(await review.accept_change(wiki, change, user, force=force))
    except (review.UndoConflict, PermissionError, ValueError) as e:
        raise _errors(e)


@router.post('/{wiki_id}/changes/{change_id}/reject')
async def reject_change(
    request: Request,
    wiki_id: str,
    change_id: str,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    wiki, permission = await _wiki(request, wiki_id, user, 'write', db)
    change = await _visible_change(wiki, change_id, user, permission)
    try:
        return review.summary(await review.reject_change(wiki, change, user))
    except (PermissionError, ValueError) as e:
        raise _errors(e)


@router.post('/{wiki_id}/review')
async def review_changes(
    request: Request,
    wiki_id: str,
    form: ReviewForm,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    """Accepts or rejects several open proposals at once; conflicts are skipped and reported."""
    wiki, permission = await _wiki(request, wiki_id, user, 'write', db)
    if form.change_ids is not None:
        changes = [c for c in [await Wikis.get_change_by_id(i) for i in form.change_ids[:500]] if c]
        changes = [c for c in changes if c.wiki_id == wiki.id]
    else:
        changes = await Wikis.get_changes(wiki.id, job_id=form.job_id, status='pending', limit=500)
    changes = await review.visible_changes(changes, user, permission)
    return await review.review_many(wiki, changes, user, form.decision, force=form.force)
