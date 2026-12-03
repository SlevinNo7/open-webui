"""HTTP API of the wiki agent, mounted at /api/v1/notes-graph/wiki (fork:notes-graph).

Starting a job needs write access to the wiki's root folder, reading jobs and changes
needs read access. Changes are listed only for notes the viewer may read. Undo needs
write access to the note.
"""

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from open_webui.constants import ERROR_MESSAGES
from open_webui.internal.db import get_async_session
from open_webui.models.notes import Notes
from open_webui.notes_graph.wiki import access
from open_webui.notes_graph.wiki.agent import runtime
from open_webui.notes_graph.wiki.agent.workspace import UndoConflict, undo_change, undo_job
from open_webui.notes_graph.wiki.models import WikiModel, Wikis
from open_webui.utils.access_control.notes import has_note_access
from open_webui.utils.auth import get_verified_user

router = APIRouter()


class JobStartForm(BaseModel):
    kind: str = 'query'
    prompt: str
    model: str | None = None


async def _wiki(request: Request, wiki_id: str, user, permission: str, db: AsyncSession) -> WikiModel:
    await access.check_wiki_feature(request, user, db)
    wiki, _ = await access.require_wiki(wiki_id, user, permission, db)
    return wiki


async def _job(wiki: WikiModel, job_id: str):
    job = await Wikis.get_job_by_id(job_id)
    if job is None or job.wiki_id != wiki.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)
    return job


async def _readable_changes(changes, user) -> list[dict]:
    readable: dict[str, bool] = {}
    job_users: dict[str, str | None] = {}
    out = []
    for change in changes:
        if change.note_id not in readable:
            note = await Notes.get_note_by_id(change.note_id)
            readable[change.note_id] = bool(note) and await has_note_access(user.id, note, 'read')
        visible = readable[change.note_id]
        if not visible:
            # A deleted note: only whoever made the change sees it (the job's user or the reverting user).
            if change.job_id and change.job_id not in job_users:
                job = await Wikis.get_job_by_id(change.job_id)
                job_users[change.job_id] = job.user_id if job else None
            note_exists = await Notes.get_note_by_id(change.note_id) is not None
            visible = not note_exists and (
                change.actor == f'human:{user.id}' or (change.job_id and job_users.get(change.job_id) == user.id)
            )
        if visible:
            out.append(change.model_dump())
    return out


@router.post('/{wiki_id}/jobs', status_code=status.HTTP_202_ACCEPTED)
async def start_job(
    wiki_id: str,
    form: JobStartForm,
    request: Request,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    wiki = await _wiki(request, wiki_id, user, 'read' if form.kind in runtime.READ_ONLY_KINDS else 'write', db)
    try:
        job = await runtime.create_job(wiki, user, form.kind, form.prompt, form.model)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    if not getattr(request.app.state, 'MODELS', None):
        from open_webui.utils.models import get_all_models

        await get_all_models(request, user=user)
    try:
        await runtime.launch(request, job, user)
    except runtime.JobLimitError as e:
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=str(e))
    return job


@router.get('/{wiki_id}/jobs')
async def list_jobs(
    request: Request,
    wiki_id: str,
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    wiki = await _wiki(request, wiki_id, user, 'read', db)
    return await Wikis.get_jobs_by_wiki_id(wiki.id, skip=skip, limit=limit)


@router.get('/{wiki_id}/jobs/{job_id}')
async def get_job(
    request: Request,
    wiki_id: str,
    job_id: str,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    wiki = await _wiki(request, wiki_id, user, 'read', db)
    job = await _job(wiki, job_id)
    changes = await _readable_changes(await Wikis.get_changes_by_job_id(job.id), user)
    return {**job.model_dump(), 'changes': changes}


@router.post('/{wiki_id}/jobs/{job_id}/cancel')
async def cancel_job(
    request: Request,
    wiki_id: str,
    job_id: str,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    wiki = await _wiki(request, wiki_id, user, 'read', db)
    job = await _job(wiki, job_id)
    if job.user_id != user.id and user.role != 'admin':
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.ACCESS_PROHIBITED)
    cancelled = await runtime.cancel_job(job.id)
    return cancelled or await Wikis.get_job_by_id(job.id)


@router.post('/{wiki_id}/jobs/{job_id}/undo')
async def undo_whole_job(
    request: Request,
    wiki_id: str,
    job_id: str,
    force: bool = False,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    wiki = await _wiki(request, wiki_id, user, 'write', db)
    job = await _job(wiki, job_id)
    if job.status in ('queued', 'running'):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail='job is still running')
    return await undo_job(job.id, user, force=force)


@router.get('/{wiki_id}/changes')
async def list_changes(
    request: Request,
    wiki_id: str,
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    wiki = await _wiki(request, wiki_id, user, 'read', db)
    return await _readable_changes(await Wikis.get_changes_by_wiki_id(wiki.id, skip=skip, limit=limit), user)


@router.post('/{wiki_id}/changes/{change_id}/undo')
async def undo_single_change(
    request: Request,
    wiki_id: str,
    change_id: str,
    force: bool = False,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    wiki = await _wiki(request, wiki_id, user, 'read', db)
    change = await Wikis.get_change_by_id(change_id)
    if change is None or change.wiki_id != wiki.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)
    try:
        return await undo_change(change, user, force=force)
    except UndoConflict as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e))
    except PermissionError:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.ACCESS_PROHIBITED)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))


# History, diffs and the review of proposals (step W9).
from open_webui.notes_graph.wiki.agent.review_router import router as review_router  # noqa: E402

router.include_router(review_router)
