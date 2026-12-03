"""Scheduled lint runs: one loop per process, one active loop per installation (fork:notes-graph).

``start(app)`` is called from one marked line in upstream's lifespan. Every worker starts
the loop, but only the holder of a lease in ``wiki_settings`` (key ``LOCK_KEY``) does any
work. The lease is taken and renewed with a compare-and-set on the row's ``updated_at``,
so it works on SQLite and PostgreSQL alike and a crashed holder is replaced once its
lease has run out.

Each tick the holder starts a lint job for every wiki whose schedule is due: the schedule
is ``daily`` or ``weekly`` (never shorter than the admin's ``min_schedule_interval_hours``)
and the last lint job of the wiki, manual or scheduled, is at least that old. A run uses
the rights of the person who set the schedule (``lint_schedule_user_id`` in the wiki's
configuration, else the person who set up the wiki). When that person may no longer use
the wiki, a failed job records why, so the next try is one interval later.
"""

from __future__ import annotations

import asyncio
import logging
import os
import socket
import time
import uuid

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from open_webui.internal.db import get_async_db_context
from open_webui.notes_graph.wiki.lint import runner
from open_webui.notes_graph.wiki.models import Wiki, WikiJobForm, WikiModel, Wikis, WikiSettings
from open_webui.notes_graph.wiki.settings import effective_config as wiki_config
from open_webui.notes_graph.wiki.settings import get_global_settings

log = logging.getLogger(__name__)

LOCK_KEY = 'lock:wiki_scheduler'
SCHEDULE_OWNER_KEY = 'lint_schedule_user_id'
INTERVAL_HOURS = {'daily': 24, 'weekly': 24 * 7}

HOUR_NS = 3600 * 1_000_000_000


def poll_seconds() -> int:
    try:
        return max(5, int(os.environ.get('WIKI_SCHEDULER_POLL_INTERVAL', '60')))
    except ValueError:
        return 60


def lease_ns() -> int:
    return max(5 * poll_seconds(), 300) * 1_000_000_000


OWNER = f'{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}'


# --------------------------------------------------------------------------- lease


async def acquire_lease(owner: str = OWNER, now_ns: int | None = None, lease: int | None = None) -> bool:
    """True if ``owner`` holds the scheduler lease now (taken, renewed or taken over)."""
    now_ns = time.time_ns() if now_ns is None else now_ns
    lease = lease_ns() if lease is None else lease
    async with get_async_db_context() as db:
        row = await db.get(WikiSettings, LOCK_KEY)
        if row is None:
            db.add(WikiSettings(key=LOCK_KEY, value={'owner': owner}, updated_at=now_ns))
            try:
                await db.commit()
                return True
            except IntegrityError:
                await db.rollback()
                return False
        holder = (row.value or {}).get('owner') if isinstance(row.value, dict) else None
        seen = row.updated_at
        if holder != owner and seen > now_ns - lease:
            return False
        result = await db.execute(
            update(WikiSettings)
            .where(WikiSettings.key == LOCK_KEY, WikiSettings.updated_at == seen)
            .values(value={'owner': owner}, updated_at=max(now_ns, seen + 1))
            .execution_options(synchronize_session=False)
        )
        await db.commit()
        return bool(result.rowcount)


async def release_lease(owner: str = OWNER) -> None:
    """Gives the lease up at shutdown, so another worker takes over at once."""
    async with get_async_db_context() as db:
        row = await db.get(WikiSettings, LOCK_KEY)
        if row is not None and isinstance(row.value, dict) and row.value.get('owner') == owner:
            await db.execute(
                update(WikiSettings)
                .where(WikiSettings.key == LOCK_KEY, WikiSettings.updated_at == row.updated_at)
                .values(value={'owner': None}, updated_at=0)
                .execution_options(synchronize_session=False)
            )
            await db.commit()


# --------------------------------------------------------------------------- schedule


def interval_hours(schedule: str, min_hours: int) -> int | None:
    hours = INTERVAL_HOURS.get(schedule)
    return None if hours is None else max(hours, min_hours)


async def schedule_state(wiki: WikiModel, now_ns: int | None = None) -> dict:
    """Schedule, owner, last lint job and when the next scheduled run is due (epoch ns)."""
    now_ns = time.time_ns() if now_ns is None else now_ns
    settings = await get_global_settings()
    config = wiki_config(wiki.config)
    hours = interval_hours(config.lint_schedule, settings.min_schedule_interval_hours)
    last = await runner.latest_lint_job(wiki.id)
    active = settings.enabled and settings.allow_schedules and hours is not None
    next_run = None
    if active:
        next_run = now_ns if last is None else last.created_at + hours * HOUR_NS
    return {
        'schedule': config.lint_schedule,
        'ai': config.lint_with_ai,
        'interval_hours': hours,
        'active': active,
        'allowed': settings.allow_schedules,
        'owner_id': (wiki.config or {}).get(SCHEDULE_OWNER_KEY) or wiki.user_id,
        'last_job': last,
        'next_run_at': next_run,
    }


def schedule_owner_changes(config_patch, user) -> dict:
    """Config keys to store with a patch that sets the lint schedule: who set it.

    Called by the wiki API when a wiki is created or updated.
    """
    if config_patch is None or 'lint_schedule' not in config_patch.model_fields_set:
        return {}
    if config_patch.lint_schedule in (None, 'off'):
        return {}
    return {SCHEDULE_OWNER_KEY: user.id}


async def due_wikis(now_ns: int | None = None) -> list[WikiModel]:
    now_ns = time.time_ns() if now_ns is None else now_ns
    settings = await get_global_settings()
    if not settings.enabled or not settings.allow_schedules:
        return []
    async with get_async_db_context() as db:
        wikis = [WikiModel.model_validate(row) for row in (await db.execute(select(Wiki))).scalars()]
    due = []
    for wiki in wikis:
        hours = interval_hours(wiki_config(wiki.config).lint_schedule, settings.min_schedule_interval_hours)
        if hours is None:
            continue
        last = await runner.latest_lint_job(wiki.id)
        if last is None or (last.status not in ('queued', 'running') and last.created_at + hours * HOUR_NS <= now_ns):
            due.append(wiki)
    return due


async def _schedule_user(wiki: WikiModel):
    """The person a scheduled run acts for, or (None, reason)."""
    from open_webui.models.folders import Folders
    from open_webui.models.users import Users
    from open_webui.notes_graph.wiki import access

    user_id = (wiki.config or {}).get(SCHEDULE_OWNER_KEY) or wiki.user_id
    user = await Users.get_user_by_id(user_id)
    if user is None:
        return None, 'the person who set the schedule no longer exists'
    async with get_async_db_context() as db:
        settings = await get_global_settings(db=db)
        if not await access.may_use_wiki(user, settings, db):
            return None, 'the person who set the schedule may no longer use wikis'
        folder = await Folders.get_folder_by_id(wiki.root_folder_id, db=db)
        if folder is None or await access.folder_permission(user.id, folder, db) != 'write':
            return None, 'the person who set the schedule has no write access to the wiki folder'
    return user, None


def build_request(app):
    """A minimal request for the model call of a scheduled run (like upstream's automations)."""
    from starlette.datastructures import Headers
    from starlette.requests import Request

    scope = {
        'type': 'http',
        'asgi': {'version': '3.0', 'spec_version': '2.0'},
        'method': 'POST',
        'path': '/api/v1/notes-graph/wiki/internal/lint',
        'query_string': b'',
        'headers': Headers({}).raw,
        'client': ('', 0),
        'server': ('127.0.0.1', 80),
        'scheme': 'http',
        'app': app,
    }
    request = Request(scope)
    request.state.token = None
    request.state.enable_api_keys = False
    return request


async def run_due(app, now_ns: int | None = None, *, completion=None) -> list[str]:
    """Starts a lint job for every due wiki; returns the job ids (started or failed at once)."""
    job_ids = []
    for wiki in await due_wikis(now_ns):
        try:
            user, reason = await _schedule_user(wiki)
            if user is None:
                job = await Wikis.insert_new_job(
                    wiki.id,
                    (wiki.config or {}).get(SCHEDULE_OWNER_KEY) or wiki.user_id,
                    WikiJobForm(kind='lint', input={'trigger': 'schedule'}),
                )
                await Wikis.finish_job(job.id, 'failed', result={'stop_reason': 'error', 'error': reason})
                log.warning('wiki %s: scheduled lint skipped: %s', wiki.id, reason)
                job_ids.append(job.id)
                continue
            job = await runner.create_lint_job(wiki, user, trigger='schedule')
            job_ids.append(job.id)
            request = build_request(app) if app is not None else None
            if job.model and request is not None and not getattr(app.state, 'MODELS', None):
                from open_webui.utils.models import get_all_models

                await get_all_models(request, user=user)
            await runner.launch_lint(request, job, user, completion=completion)
        except Exception:
            log.exception('wiki %s: scheduled lint failed to start', wiki.id)
    return job_ids


async def tick(app, *, completion=None) -> list[str]:
    if not await acquire_lease():
        return []
    return await run_due(app, completion=completion)


async def loop(app) -> None:
    log.info('Wiki scheduler started (poll interval %ss, worker %s)', poll_seconds(), OWNER)
    try:
        while True:
            try:
                await tick(app)
            except Exception:
                log.exception('Wiki scheduler error')
            await asyncio.sleep(poll_seconds())
    except asyncio.CancelledError:
        try:
            await release_lease()
        except Exception:
            pass
        raise


def start(app) -> asyncio.Task | None:
    """Starts the loop; ``WIKI_SCHEDULER=false`` keeps a worker out of it."""
    if os.environ.get('WIKI_SCHEDULER', 'true').lower() in ('0', 'false', 'no', 'off'):
        return None
    return asyncio.create_task(loop(app))
