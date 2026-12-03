"""Automatic ingest of subscribed knowledge bases (fork:notes-graph).

A wiki lists knowledge bases in ``config.knowledge_ids``. Files added to such a knowledge
base after it was subscribed are ingested on their own; a file whose text changed is
ingested again. Files that were in the knowledge base before it was subscribed are not
(that could be hundreds of jobs): the "Quelle hinzufügen" dialog can still add them, or
``sync_wiki(..., include_existing=True)`` does them all.

When a knowledge base is first seen, its subscription time is stored in
``wiki.config['knowledge_since'][knowledge_id]`` (epoch seconds, like ``knowledge_file.created_at``).

No upstream file is touched: a sink appended to upstream's ``events.EVENT_SINKS`` hears
``knowledge.file.added`` and ``knowledge.file.updated`` and syncs the wikis that subscribe
that knowledge base. Files reach a knowledge base on paths without an event too (upload
with ``knowledge_id``, batch add), so a sweep runs every ``SWEEP_SECONDS`` after
``system.startup.completed``.

Jobs run with the rights of the person who set up the wiki (``wiki.user_id``), and only
if that person may read the knowledge base and write to the wiki. Within one wiki, the
files are ingested one after the other.
"""

from __future__ import annotations

import asyncio
import logging
import time

from sqlalchemy import select

from open_webui.internal.db import get_async_db_context
from open_webui.models.files import Files
from open_webui.models.folders import Folders
from open_webui.models.knowledge import KnowledgeFile, Knowledges
from open_webui.models.users import Users
from open_webui.notes_graph.wiki import access
from open_webui.notes_graph.wiki.ingest.service import Busy, start_ingest, text_hash
from open_webui.notes_graph.wiki.ingest.sources import (
    IngestError,
    file_text,
    knowledge_ref,
    may_read_knowledge,
    read_knowledge_file,
)
from open_webui.notes_graph.wiki.models import WikiModel, Wikis, WikiUpdateForm
from open_webui.notes_graph.wiki.settings import effective_config, get_global_settings

log = logging.getLogger(__name__)

SWEEP_SECONDS = 15 * 60
BUSY_WAIT_SECONDS = 30
BUSY_RETRIES = 20

_running: dict[str, asyncio.Task] = {}
_again: set[str] = set()
# (wiki_id, ref, hash) whose ingest failed in this process; not retried until the text changes.
_failed: set[tuple[str, str, str]] = set()
_sweeper: asyncio.Task | None = None
# Syncs started by hand, kept referenced until they end.
_manual: set[asyncio.Task] = set()


async def wikis_subscribing(knowledge_id: str | None = None) -> list[WikiModel]:
    async with get_async_db_context() as db:
        from open_webui.notes_graph.wiki.models import Wiki

        rows = (await db.execute(select(Wiki))).scalars().all()
        wikis = [WikiModel.model_validate(row) for row in rows]
    out = []
    for wiki in wikis:
        ids = effective_config(wiki.config).knowledge_ids
        if ids and (knowledge_id is None or knowledge_id in ids):
            out.append(wiki)
    return out


async def _linked_files(knowledge_id: str) -> list[tuple[str, int]]:
    """(file_id, linked at in seconds) of a knowledge base."""
    async with get_async_db_context() as db:
        rows = await db.execute(
            select(KnowledgeFile.file_id, KnowledgeFile.created_at).where(KnowledgeFile.knowledge_id == knowledge_id)
        )
        return [(file_id, created_at or 0) for file_id, created_at in rows.all()]


async def _since(wiki: WikiModel, knowledge_ids: list[str]) -> dict[str, int]:
    """Subscription times; a knowledge base seen for the first time starts now."""
    stored = dict((wiki.config or {}).get('knowledge_since') or {})
    since = {kid: int(stored[kid]) for kid in knowledge_ids if isinstance(stored.get(kid), (int, float))}
    missing = [kid for kid in knowledge_ids if kid not in since]
    if missing or set(stored) - set(knowledge_ids):
        now = int(time.time())
        since.update({kid: now for kid in missing})
        await Wikis.update_wiki_by_id(wiki.id, WikiUpdateForm(config={'knowledge_since': since}))
    return since


def subscription_changes(stored: dict | None, config_patch) -> dict:
    """Config keys to store with a patch that changes ``knowledge_ids``: when each was subscribed.

    Called by the wiki API when a wiki is created or updated. Without it the subscription time
    was only stored by the first sync, and that sync is usually the one started by adding the
    first file, which then counted as "already there" and was never ingested.
    """
    if config_patch is None or 'knowledge_ids' not in config_patch.model_fields_set:
        return {}
    ids = list(config_patch.knowledge_ids or [])
    stored_since = dict((stored or {}).get('knowledge_since') or {})
    now = int(time.time())
    since = {kid: stored_since.get(kid, now) for kid in ids}
    if since == stored_since:
        return {}
    return {'knowledge_since': since}


async def _runner(wiki: WikiModel):
    """The user the wiki's automatic jobs run as, or None if that user may not write to the wiki."""
    user = await Users.get_user_by_id(wiki.user_id)
    if user is None:
        return None
    settings = await get_global_settings()
    async with get_async_db_context() as db:
        if not await access.may_use_wiki(user, settings, db):
            return None
        folder = await Folders.get_folder_by_id(wiki.root_folder_id, db=db)
        if folder is None or await access.folder_permission(user.id, folder, db) != 'write':
            return None
    return user


async def pending_files(wiki: WikiModel, user, include_existing: bool = False) -> list[tuple[str, str]]:
    """(knowledge_id, file_id) of subscribed files that wait for an ingest."""
    config = effective_config(wiki.config)
    since = await _since(wiki, config.knowledge_ids)
    out = []
    for knowledge_id in config.knowledge_ids:
        knowledge = await Knowledges.get_knowledge_by_id(knowledge_id)
        if knowledge is None or not await may_read_knowledge(knowledge, user):
            continue
        for file_id, linked_at in await _linked_files(knowledge_id):
            ref = knowledge_ref(knowledge_id, file_id)
            earlier = await Wikis.get_sources_by_ref(wiki.id, 'knowledge', ref)
            if not earlier and not include_existing and linked_at <= since[knowledge_id]:
                continue
            file = await Files.get_file_by_id(file_id)
            if file is None:
                continue
            try:
                digest = text_hash(await file_text(file, user))
            except IngestError:
                continue  # still processing, failed, or empty: the next sync looks again
            if any(source.hash == digest for source in earlier) or (wiki.id, ref, digest) in _failed:
                continue
            out.append((knowledge_id, file_id))
    return out


async def sync_wiki(request, wiki: WikiModel, user=None, include_existing: bool = False) -> list[dict]:
    """Ingests the waiting files of one wiki one after the other. Returns what was started."""
    user = user or await _runner(wiki)
    if user is None:
        log.info('wiki %s: no user may run automatic ingests', wiki.id)
        return []
    started = []
    for knowledge_id, file_id in await pending_files(wiki, user, include_existing):
        try:
            found = await read_knowledge_file(knowledge_id, file_id, user)
        except IngestError:
            continue
        result = None
        for _ in range(BUSY_RETRIES):
            try:
                result = await start_ingest(request, wiki, user, found)
                break
            except Busy:
                await asyncio.sleep(BUSY_WAIT_SECONDS)
            except (IngestError, ValueError) as e:
                log.warning('wiki %s: automatic ingest of %s failed: %s', wiki.id, found.ref, e)
                _failed.add((wiki.id, found.ref, text_hash(found.text)))
                break
        if result is None or result['status'] != 'started':
            continue
        started.append(result)
        job = await _wait_for_job(result['job'].id)
        if job is None or job.status != 'succeeded':
            _failed.add((wiki.id, found.ref, text_hash(found.text)))
    return started


async def _wait_for_job(job_id: str, poll: float = 2.0):
    from open_webui.notes_graph.wiki.agent import runtime

    while True:
        task = runtime._tasks.get(job_id)
        if task is not None:
            await asyncio.wait({task})
        job = await Wikis.get_job_by_id(job_id)
        if job is None or job.status not in ('queued', 'running'):
            return job
        await asyncio.sleep(poll)


def schedule_sync(request, wiki: WikiModel) -> asyncio.Task | None:
    """Syncs the wiki in the background; a sync that is already running runs once more afterwards."""
    if wiki.id in _running:
        _again.add(wiki.id)
        return _running[wiki.id]

    async def _run():
        try:
            while True:
                _again.discard(wiki.id)
                current = await Wikis.get_wiki_by_id(wiki.id)
                if current is None:
                    return
                await sync_wiki(request, current)
                if wiki.id not in _again:
                    return
        except Exception:
            log.exception('wiki %s: knowledge sync failed', wiki.id)
        finally:
            _running.pop(wiki.id, None)

    try:
        task = asyncio.get_running_loop().create_task(_run())
    except RuntimeError:
        return None
    _running[wiki.id] = task
    return task


async def on_knowledge_changed(request, knowledge_id: str) -> None:
    for wiki in await wikis_subscribing(knowledge_id):
        schedule_sync(request, wiki)


async def sweep(request) -> None:
    for wiki in await wikis_subscribing():
        schedule_sync(request, wiki)


async def _sweep_forever(request) -> None:
    while True:
        try:
            await sweep(request)
        except Exception:
            log.exception('wiki knowledge sweep failed')
        await asyncio.sleep(SWEEP_SECONDS)


class WikiIngestEventSink:
    """Appended to upstream's event sinks; never raises into upstream."""

    async def handle_event(self, request, event) -> None:
        global _sweeper
        try:
            name = getattr(event, 'event', None)
            if name in ('knowledge.file.added', 'knowledge.file.updated'):
                knowledge_id = (getattr(event, 'data', None) or {}).get('knowledge_id')
                if knowledge_id and request is not None:
                    await on_knowledge_changed(request, knowledge_id)
            elif name == 'system.startup.completed' and request is not None and _sweeper is None:
                _sweeper = asyncio.get_running_loop().create_task(_sweep_forever(request))
            elif name == 'system.shutdown.started' and _sweeper is not None:
                _sweeper.cancel()
                _sweeper = None
        except Exception:
            log.exception('wiki ingest event sink failed')


def install_event_sink() -> None:
    from open_webui import events

    if not any(isinstance(sink, WikiIngestEventSink) for sink in events.EVENT_SINKS):
        events.EVENT_SINKS.append(WikiIngestEventSink())
