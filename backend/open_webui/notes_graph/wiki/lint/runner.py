"""Lint jobs: rule-based checks, an optional agent pass and the report page (fork:notes-graph).

A lint job is a ``wiki_job`` of kind ``lint``. It runs with the rights of the user who
started it, or for a scheduled run of the user who set up the schedule.

1. The rule-based checks (``checks.run_checks``) run without a model.
2. With ``ai`` the agent runtime runs the same job with a lint prompt that contains the
   findings of step 1. The model looks for contradictions, topics without a page,
   outdated claims and missing links. With autonomy ``autonomous`` it may fix simple
   problems itself; every such change is a ``wiki_change`` and can be undone.
3. The report is written as the page ``Prüfbericht`` (concept path ``pruefbericht``) in
   the wiki's root folder, also as a ``wiki_change`` of the job, and one ``wiki_log``
   entry sums it up. The full report is in the job's ``result['rules']``.

The job registers in the agent runtime's task table, so ``runtime.cancel_job`` and the
limit of concurrent jobs work for lint jobs as for any other.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from sqlalchemy import select, update

from open_webui.internal.db import get_async_db_context
from open_webui.notes_graph.wiki.agent import runtime
from open_webui.notes_graph.wiki.agent.config import effective_config as agent_config
from open_webui.notes_graph.wiki.agent.workspace import ToolError, WikiWorkspace
from open_webui.notes_graph.wiki.lint.checks import (
    ERROR,
    INFO,
    LABELS,
    LINT_ACTOR,
    REPORT_MARK,
    REPORT_PATH,
    WARNING,
    run_checks,
)
from open_webui.notes_graph.wiki.models import WikiJob, WikiJobForm, WikiJobModel, WikiLogForm, WikiModel, Wikis
from open_webui.notes_graph.wiki.settings import effective_config as wiki_config

log = logging.getLogger(__name__)

REPORT_TITLE = 'Prüfbericht'
REPORT_TYPE = 'Bericht'
# Issues of one code listed on the report page; the rest is counted.
MAX_LISTED_PER_CODE = 50
# Findings passed to the model in the lint prompt.
MAX_PROMPT_ISSUES = 60

LINT_PROMPT = """Lint this wiki: check its quality and consistency.

The rule-based checks already found the problems below. They are in the report already, \
so do not list them again.
{findings}

Look for what rules cannot find:
1. Contradictions: pages that state different facts about the same thing.
2. Missing pages: topics, people or terms several pages mention that have no page of their own.
3. Outdated claims: statements a newer source or a newer page has overtaken.
4. Links: related pages that should link each other, and pages that should be merged.

{autonomy}

Finish with a report in Markdown, in the language of the wiki's pages, with exactly these \
sections: "## Widersprüche", "## Fehlende Seiten", "## Überholte Aussagen", \
"## Links und Zusammenführungen", "## Geändert". Name pages as [[Title]]. Write "Keine." \
under a section with nothing to report."""

AUTONOMOUS = """You may fix simple problems directly with wiki_write: add missing [[links]] and \
missing descriptions. Do not create pages for missing topics, do not merge pages and do not \
resolve contradictions yourself: report them. List every page you changed under "## Geändert"."""

REPORT_ONLY = """Do not change any page in this job: only read and report. Write "Keine." under \
"## Geändert"."""


class LintJobError(ValueError):
    """A lint job cannot be started (no model for the AI pass, model not allowed)."""


# --------------------------------------------------------------------------- jobs


async def lint_options(wiki: WikiModel) -> dict:
    """Schedule, AI pass and model of the wiki's lint, with the defaults filled in."""
    config = await agent_config(wiki)
    stored = wiki_config(wiki.config)
    return {
        'schedule': stored.lint_schedule,
        'ai': stored.lint_with_ai,
        'model': config.get('model'),
        'allowed_models': config.get('allowed_models') or [],
        'autonomy': config.get('autonomy'),
        'report_page': (wiki.config or {}).get('lint_report_page', True) is not False,
    }


async def create_lint_job(
    wiki: WikiModel, user, *, ai: bool | None = None, model: str | None = None, trigger: str = 'manual'
) -> WikiJobModel:
    """Stores a queued lint job. ``ai=None`` takes the wiki's setting.

    Raises ``LintJobError`` when the AI pass was asked for explicitly but has no usable model.
    Without an explicit ask a missing model only turns the AI pass off (noted in the input).
    """
    options = await lint_options(wiki)
    want_ai = options['ai'] if ai is None else ai
    model_id = model or options['model']
    note = None
    if want_ai:
        if not model_id:
            if ai:
                raise LintJobError('no model is configured for this wiki')
            want_ai, note = False, 'no model is configured; rule-based checks only'
        elif options['allowed_models'] and model_id not in options['allowed_models']:
            raise LintJobError(f'model {model_id} is not allowed for wikis')
    data: dict[str, Any] = {'trigger': trigger, 'ai': bool(want_ai)}
    if note:
        data['note'] = note
    return await Wikis.insert_new_job(
        wiki.id, user.id, WikiJobForm(kind='lint', model=model_id if want_ai else None, input=data)
    )


async def launch_lint(request, job: WikiJobModel, user, *, completion=None) -> asyncio.Task:
    """Runs the lint job in the background of this process (shares the agent's job limit)."""
    wiki = await Wikis.get_wiki_by_id(job.wiki_id)
    config = await agent_config(wiki) if wiki else {'max_concurrent_jobs': 1}
    if len(runtime._tasks) >= config['max_concurrent_jobs']:
        await Wikis.finish_job(job.id, 'failed', result={'stop_reason': 'busy', 'error': 'too many jobs running'})
        raise runtime.JobLimitError('too many wiki jobs are running')
    runtime._cancel_events[job.id] = asyncio.Event()
    task = asyncio.create_task(run_lint(request, job.id, user, completion=completion))
    runtime._tasks[job.id] = task

    def _done(t: asyncio.Task, job_id: str = job.id) -> None:
        runtime._tasks.pop(job_id, None)
        runtime._cancel_events.pop(job_id, None)
        if not t.cancelled() and t.exception() is not None:
            log.error('wiki lint job %s crashed: %s', job_id, t.exception())

    task.add_done_callback(_done)
    return task


async def latest_lint_job(wiki_id: str, finished_only: bool = False) -> WikiJobModel | None:
    async with get_async_db_context() as db:
        stmt = select(WikiJob).where(WikiJob.wiki_id == wiki_id, WikiJob.kind == 'lint')
        if finished_only:
            stmt = stmt.where(WikiJob.status == 'succeeded')
        row = (await db.execute(stmt.order_by(WikiJob.created_at.desc()).limit(1))).scalars().first()
        return WikiJobModel.model_validate(row) if row else None


async def _set_job_fields(job_id: str, **values) -> None:
    async with get_async_db_context() as db:
        await db.execute(
            update(WikiJob).where(WikiJob.id == job_id).values(**values).execution_options(synchronize_session=False)
        )
        await db.commit()


async def _cancelled(job_id: str) -> bool:
    event = runtime._cancel_events.get(job_id)
    if event is not None and event.is_set():
        return True
    job = await Wikis.get_job_by_id(job_id)
    return job is None or job.status in ('cancelled', 'failed')


# --------------------------------------------------------------------------- run


async def run_lint(request, job_id: str, user, *, completion=None) -> WikiJobModel | None:  # noqa: C901
    """Runs a queued lint job to its end and returns it."""
    job = await Wikis.get_job_by_id(job_id)
    if job is None or job.status != 'queued':
        return job
    wiki = await Wikis.get_wiki_by_id(job.wiki_id)
    if wiki is None:
        return await Wikis.finish_job(job_id, 'failed', result={'error': 'wiki not found'})
    options = await lint_options(wiki)
    data = dict(job.input or {})
    ai = bool(data.get('ai'))

    try:
        if not ai:
            job = await Wikis.start_job(job_id)
            if job is None:
                return await Wikis.get_job_by_id(job_id)
        report = await run_checks(wiki, user)
    except Exception as e:
        log.exception('wiki lint job %s: checks failed', job_id)
        return await Wikis.finish_job(job_id, 'failed', result={'stop_reason': 'error', 'error': str(e)})

    answer = None
    if ai:
        if await _cancelled(job_id):
            return await Wikis.finish_job(job_id, 'cancelled', result={'stop_reason': 'cancelled', 'rules': report})
        data['prompt'] = lint_prompt(report, options['autonomy'])
        await _set_job_fields(job_id, input=data)
        job = await runtime.run_job(request, job_id, user, completion=completion)
        if job is None:
            return None
        answer = (job.result or {}).get('answer') if job.status == 'succeeded' else None
    elif await _cancelled(job_id):
        return await Wikis.finish_job(job_id, 'cancelled', result={'stop_reason': 'cancelled', 'rules': report})

    page, page_error = None, None
    if options['report_page'] and job.status in ('running', 'succeeded'):
        try:
            page = await write_report_page(wiki, user, job_id, report, answer=answer, ai_job=job if ai else None)
        except ToolError as e:
            page_error = str(e)
        except Exception as e:  # the report stays in the job even if the page cannot be written
            log.exception('wiki lint job %s: report page failed', job_id)
            page_error = str(e) or type(e).__name__

    entry = None
    try:
        entry = await Wikis.insert_new_log_entry(
            wiki.id,
            WikiLogForm(
                folder_id=wiki.root_folder_id,
                kind='Lint',
                text=summary_line(report) + (' Mit KI-Prüfung.' if ai and answer else ''),
                note_ids=[page['id']] if page else [],
                actor=LINT_ACTOR,
            ),
        )
    except Exception:
        log.exception('wiki lint job %s: log entry failed', job_id)

    extra = {
        'rules': report,
        'report_page': page,
        'trigger': data.get('trigger'),
        'lint_actor': LINT_ACTOR,
    }
    if page_error:
        extra['report_page_error'] = page_error
    if entry is not None:
        extra['log_id'] = entry.id
    if ai:
        current = await Wikis.get_job_by_id(job_id)
        await _set_job_fields(job_id, result={**((current.result if current else None) or {}), **extra})
        return await Wikis.get_job_by_id(job_id)
    result = {'stop_reason': 'done', 'answer': None, 'steps': 0, 'tool_calls': [], 'changes': [], **extra}
    if page and page.get('change_id'):
        result['changes'] = [page['change_id']]
        result['pages'] = [page['id']]
    return await Wikis.finish_job(job_id, 'succeeded', result=result) or await Wikis.get_job_by_id(job_id)


# --------------------------------------------------------------------------- texts


def summary_line(report: dict) -> str:
    counts = report.get('counts') or {}
    return (
        f'Prüfung von {report.get("pages", 0)} Seiten: {counts.get(ERROR, 0)} Fehler, '
        f'{counts.get(WARNING, 0)} Warnungen, {counts.get(INFO, 0)} Hinweise.'
    )


def lint_prompt(report: dict, autonomy: str | None) -> str:
    issues = report.get('issues') or []
    lines = [f'- {i.get("title") or i.get("path")}: {i.get("message")}' for i in issues[:MAX_PROMPT_ISSUES]]
    if len(issues) > MAX_PROMPT_ISSUES:
        lines.append(f'- … and {len(issues) - MAX_PROMPT_ISSUES} more')
    findings = '\n'.join(lines) if lines else '- none'
    return LINT_PROMPT.format(findings=findings, autonomy=AUTONOMOUS if autonomy == 'autonomous' else REPORT_ONLY)


def _link(title: str) -> str:
    # Wikilinks keep the report navigable; the report page itself is excluded from all checks.
    title = (title or '').replace('[', '(').replace(']', ')').replace('|', '/').strip()
    return f'[[{title}]]' if title else '(ohne Titel)'


def render_report(report: dict, answer: str | None = None, ai_job: WikiJobModel | None = None) -> str:  # noqa: C901
    """The body of the report page in Markdown (German, like the wiki's default instructions)."""
    counts = report.get('counts') or {}
    out = [
        f'Stand: {report.get("checked_at", "")} · {summary_line(report)}',
        '',
        'Diese Seite schreibt die Wiki-Prüfung (Lint) bei jedem Lauf neu. Änderungen von Hand gehen dabei verloren.',
        '',
    ]
    issues = report.get('issues') or []
    if not issues:
        out += ['Die regelbasierte Prüfung hat nichts gefunden.', '']
    by_code: dict[str, list[dict]] = {}
    for issue in issues:
        by_code.setdefault(issue['code'], []).append(issue)
    order = list(LABELS) + sorted(code for code in by_code if code not in LABELS)
    for code in order:
        items = by_code.get(code)
        if not items:
            continue
        out.append(f'## {LABELS.get(code, code)} ({len(items)})')
        out.append('')
        for issue in items[:MAX_LISTED_PER_CODE]:
            out.append(f'- {_link(issue.get("title"))}: {issue.get("message")}')
        if len(items) > MAX_LISTED_PER_CODE:
            out.append(f'- … und {len(items) - MAX_LISTED_PER_CODE} weitere')
        out.append('')
    if report.get('truncated'):
        out += ['Es gab mehr Befunde, als hier Platz haben.', '']
    if report.get('mentions_skipped'):
        out += ['Unverlinkte Erwähnungen wurden wegen der Größe des Wikis nicht geprüft.', '']
    if ai_job is not None:
        out += ['# KI-Prüfung', '']
        if answer:
            out += [answer.strip(), '']
        else:
            reason = (ai_job.result or {}).get('stop_reason') or ai_job.status
            out += [f'Die KI-Prüfung ist nicht fertig geworden ({reason}).', '']
    if counts.get(ERROR):
        out += ['Fehler machen den Export als OKF-Bundle nicht konform.', '']
    return '\n'.join(out).rstrip() + '\n'


async def write_report_page(
    wiki: WikiModel, user, job_id: str, report: dict, *, answer: str | None = None, ai_job=None
) -> dict:
    """Creates or replaces the report page; returns its id, path and the change id."""
    workspace = WikiWorkspace(wiki, user, actor=LINT_ACTOR, job_id=job_id, config={'max_pages_per_job': 1})
    body = render_report(report, answer=answer, ai_job=ai_job)
    content = (
        f'---\ntype: {REPORT_TYPE}\n'
        'description: Automatischer Prüfbericht des Wikis (Lint).\n'
        f'{REPORT_MARK}: true\n---\n{body}'
    )
    result = await workspace.write(REPORT_PATH, content, title=REPORT_TITLE)
    return {
        'id': result['id'],
        'path': result['path'],
        'status': result['status'],
        'change_id': workspace.change_ids[-1] if workspace.change_ids else None,
    }
