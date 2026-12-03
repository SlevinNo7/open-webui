"""HTTP API of the wiki lint, mounted at /api/v1/notes-graph/wiki (fork:notes-graph).

- ``POST /{wiki_id}/lint`` starts a lint job (write access to the wiki's root folder).
- ``GET /{wiki_id}/lint/check`` runs the rule-based checks now, as the viewer, and stores nothing.
- ``GET /{wiki_id}/lint/latest`` is the last finished lint job with its report.
- ``GET /{wiki_id}/lint/schedule`` says when the next scheduled run is due.

Reports name only notes the viewer may read: issues about other notes are removed.
"""

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from open_webui.internal.db import get_async_session
from open_webui.models.notes import Notes
from open_webui.notes_graph.wiki import access
from open_webui.notes_graph.wiki.agent import runtime
from open_webui.notes_graph.wiki.lint import runner, scheduler
from open_webui.notes_graph.wiki.lint.checks import filter_report, run_checks
from open_webui.utils.access_control.notes import has_note_access
from open_webui.utils.auth import get_verified_user

router = APIRouter()


class LintStartForm(BaseModel):
    # None: the wiki's setting (lint_with_ai).
    ai: bool | None = None
    model: str | None = None


async def _wiki(request: Request, wiki_id: str, user, permission: str, db: AsyncSession):
    await access.check_wiki_feature(request, user, db)
    wiki, _ = await access.require_wiki(wiki_id, user, permission, db)
    return wiki


async def _readable(note_ids, user) -> set[str]:
    readable = set()
    for note_id in {n for n in note_ids if n}:
        note = await Notes.get_note_by_id(note_id)
        if note and await has_note_access(user.id, note, 'read'):
            readable.add(note_id)
    return readable


async def _job_for_viewer(job, user) -> dict:
    data = job.model_dump()
    result = dict(data.get('result') or {})
    report = result.get('rules')
    if isinstance(report, dict):
        ids = [i.get('note_id') for i in report.get('issues') or []]
        ids += [i.get('target_note_id') for i in report.get('issues') or []]
        result['rules'] = filter_report(report, await _readable(ids, user))
    page = result.get('report_page')
    if isinstance(page, dict) and page.get('id') and not await _readable([page['id']], user):
        result['report_page'] = None
    data['result'] = result
    return data


@router.post('/{wiki_id}/lint', status_code=status.HTTP_202_ACCEPTED)
async def start_lint(
    wiki_id: str,
    form: LintStartForm,
    request: Request,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    wiki = await _wiki(request, wiki_id, user, 'write', db)
    running = await runner.latest_lint_job(wiki.id)
    if running is not None and running.status in ('queued', 'running'):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail='a lint job is already running')
    try:
        job = await runner.create_lint_job(wiki, user, ai=form.ai, model=form.model)
    except runner.LintJobError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    if job.model and not getattr(request.app.state, 'MODELS', None):
        from open_webui.utils.models import get_all_models

        await get_all_models(request, user=user)
    try:
        await runner.launch_lint(request, job, user)
    except runtime.JobLimitError as e:
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=str(e))
    return job


@router.get('/{wiki_id}/lint/check')
async def check_now(
    wiki_id: str,
    request: Request,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    wiki = await _wiki(request, wiki_id, user, 'read', db)
    return await run_checks(wiki, user)


@router.get('/{wiki_id}/lint/latest')
async def latest_report(
    wiki_id: str,
    request: Request,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    """The last successful lint job, or null."""
    wiki = await _wiki(request, wiki_id, user, 'read', db)
    job = await runner.latest_lint_job(wiki.id, finished_only=True)
    return await _job_for_viewer(job, user) if job else None


@router.get('/{wiki_id}/lint/schedule')
async def get_schedule(
    wiki_id: str,
    request: Request,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    wiki = await _wiki(request, wiki_id, user, 'read', db)
    state = await scheduler.schedule_state(wiki)
    last = state.pop('last_job')
    state['last_job'] = (
        {k: getattr(last, k) for k in ('id', 'status', 'created_at', 'finished_at', 'user_id')} if last else None
    )
    return state
