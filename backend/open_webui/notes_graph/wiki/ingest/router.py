"""HTTP API to add sources to a wiki, mounted at /api/v1/notes-graph/wiki (fork:notes-graph).

Adding a source needs write access to the wiki (its root folder) and read access to the
source itself. Listing sources needs read access to the wiki. Job progress and the report
come from the agent's job API (``GET /{wiki_id}/jobs/{job_id}``).
"""

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncSession

from open_webui.internal.db import get_async_session
from open_webui.notes_graph.wiki import access
from open_webui.notes_graph.wiki.ingest import auto, sources
from open_webui.notes_graph.wiki.ingest.service import Busy, citation_key, start_ingest
from open_webui.notes_graph.wiki.models import WikiModel, Wikis
from open_webui.notes_graph.wiki.settings import effective_config
from open_webui.utils.auth import get_verified_user

router = APIRouter()


class SourceAddForm(BaseModel):
    model_config = ConfigDict(extra='forbid')

    kind: Literal['file', 'knowledge', 'url', 'chat', 'note']
    file_id: str | None = None
    knowledge_id: str | None = None
    url: str | None = None
    chat_id: str | None = None
    message_id: str | None = None
    note_id: str | None = None
    model: str | None = None
    # Ingest again even if the same text was ingested before.
    force: bool = False
    # Language of the report, e.g. "de-DE".
    lang: str | None = None


class SyncForm(BaseModel):
    model_config = ConfigDict(extra='forbid')

    # Also files that were in the knowledge bases before they were subscribed.
    include_existing: bool = False


def _need(value: str | None, name: str) -> str:
    if not value:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f'{name} is required')
    return value


async def _wiki(request: Request, wiki_id: str, user, permission: str, db: AsyncSession):
    settings = await access.check_wiki_feature(request, user, db)
    wiki, actual = await access.require_wiki(wiki_id, user, permission, db)
    return wiki, actual, settings


def _source_out(source, user) -> dict:
    data = source.model_dump()
    data['citation'] = citation_key(source.id)
    if source.kind == 'chat' and source.user_id != user.id:
        # Someone else's chat: the wiki cites it, but its id and title stay private.
        data.update(ref=None, title='Chat')
    return data


async def read_source(request: Request, form: SourceAddForm, wiki: WikiModel, user, settings):
    config = effective_config(wiki.config, settings)
    if form.kind == 'file':
        return await sources.read_file(_need(form.file_id, 'file_id'), user)
    if form.kind == 'knowledge':
        return await sources.read_knowledge_file(
            _need(form.knowledge_id, 'knowledge_id'), _need(form.file_id, 'file_id'), user
        )
    if form.kind == 'url':
        return await sources.read_url(request, _need(form.url, 'url'), settings, config)
    if form.kind == 'chat':
        return await sources.read_chat(_need(form.chat_id, 'chat_id'), form.message_id, user, config)
    return await sources.read_note(_need(form.note_id, 'note_id'), user)


@router.post('/{wiki_id}/sources', status_code=status.HTTP_202_ACCEPTED)
async def add_source(
    request: Request,
    wiki_id: str,
    form: SourceAddForm,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    """Reads the source and starts its ingest job.

    Answers ``{status: 'started', source, job}``, or ``{status: 'unchanged', source, job: null}``
    when the same text is already in the wiki.
    """
    wiki, _, settings = await _wiki(request, wiki_id, user, 'write', db)
    try:
        found = await read_source(request, form, wiki, user, settings)
        result = await start_ingest(request, wiki, user, found, model=form.model, force=form.force, lang=form.lang)
    except sources.IngestError as e:
        raise HTTPException(status_code=e.status_code, detail=e.detail)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except Busy as e:
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=str(e))
    return {**result, 'source': _source_out(result['source'], user)}


@router.get('/{wiki_id}/sources')
async def list_sources(
    request: Request,
    wiki_id: str,
    skip: int = 0,
    limit: int = 100,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    wiki, _, _ = await _wiki(request, wiki_id, user, 'read', db)
    limit = max(1, min(limit, 500))
    items = await Wikis.get_sources_by_wiki_id(wiki.id, skip=max(0, skip), limit=limit)
    return [_source_out(source, user) for source in items]


@router.post('/{wiki_id}/sources/sync', status_code=status.HTTP_202_ACCEPTED)
async def sync_sources(
    request: Request,
    wiki_id: str,
    form: SyncForm,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    """Ingests the waiting files of the subscribed knowledge bases, as the calling user, in the background."""
    wiki, _, _ = await _wiki(request, wiki_id, user, 'write', db)
    pending = await auto.pending_files(wiki, user, form.include_existing)
    if pending:
        import asyncio

        task = asyncio.get_running_loop().create_task(auto.sync_wiki(request, wiki, user, form.include_existing))
        auto._manual.add(task)
        task.add_done_callback(auto._manual.discard)
    return {'pending': len(pending)}
