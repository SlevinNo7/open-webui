"""Rule-based checks of a wiki, without a model (fork:notes-graph).

The checks see the wiki with the rights of one user, through ``WikiWorkspace``: a note the
user cannot read is neither checked nor named in an issue. Every issue names the page it
is about; ``note_id`` lets the API filter issues for another viewer again.

Checks:

- the OKF validator (``okf.Bundle.validate``) over the pages rendered as an in-memory
  bundle: frontmatter, missing ``type`` and ``description``, timestamps, footnotes, broken
  Markdown links and ``superseded_by`` on a page that is not deprecated
- ``[[wikilinks]]`` without a target (from the link index ``note_link``)
- orphans: pages no other page of the wiki links to
- ``stale_after`` reached
- ``deprecated`` without ``superseded_by``, and ``superseded_by`` naming no page
- pages changed after their last verification
- unlinked mentions: a page names another page's title without linking it

The lint report page itself is never checked and its links count for nothing.
"""

from __future__ import annotations

import datetime as dt
import time
from dataclasses import asdict, dataclass

from sqlalchemy import select

from open_webui.internal.db import get_async_db_context
from open_webui.notes_graph import okf
from open_webui.notes_graph.models import NoteLink
from open_webui.notes_graph.okf import model as okf_model
from open_webui.notes_graph.queries import _mention_spans
from open_webui.notes_graph.wiki.agent.workspace import WikiWorkspace, _main_md, concept_snapshot, render_page
from open_webui.notes_graph.wiki.models import WikiModel

ERROR, WARNING, INFO = 'error', 'warning', 'info'
SEVERITY_ORDER = {ERROR: 0, WARNING: 1, INFO: 2}

LINT_ACTOR = 'process:wiki-lint'
# The report page: its concept path and the frontmatter key that marks it.
REPORT_PATH = 'pruefbericht'
REPORT_MARK = 'x-openwebui-lint-report'

MAX_ISSUES = 500
# Unlinked mentions compare every page with every title; above this size they are skipped.
MAX_PAGES_FOR_MENTIONS = 400
MAX_MENTION_ISSUES = 100
# A verification made within this many seconds of the last change still covers it.
VERIFY_SLACK_SECONDS = 5

# OKF validator codes that say nothing about a wiki in the database (no export yet).
IGNORED_OKF_CODES = {'no-root-index', 'no-okf-version', 'link-outside-bundle'}

# German labels of the issue codes, in the order the report lists them.
LABELS: dict[str, str] = {
    'frontmatter-invalid': 'Ungültige Frontmatter',
    'broken-wikilink': 'Wikilinks ohne Ziel',
    'broken-link': 'Links ohne Ziel',
    'not-a-concept': 'Seiten ohne Typ',
    'stale': 'Prüfdatum überschritten',
    'deprecated-without-successor': 'Veraltet ohne Nachfolger',
    'superseded-by-missing': 'Nachfolger nicht gefunden',
    'superseded-not-deprecated': 'Nachfolger ohne Status „veraltet“',
    'changed-since-verified': 'Seit der Bestätigung geändert',
    'orphan': 'Verwaiste Seiten',
    'unlinked-mention': 'Unverlinkte Erwähnungen',
    'no-description': 'Seiten ohne Beschreibung',
}


@dataclass
class LintIssue:
    code: str
    severity: str
    note_id: str
    title: str
    path: str | None
    message: str
    # The other page of the issue (link target, successor, mentioned page), if any.
    target: str | None = None
    target_note_id: str | None = None
    source: str = 'rules'  # 'okf' for issues of the OKF validator

    def to_dict(self) -> dict:
        return asdict(self)


def is_report(concept) -> bool:
    if concept is None:
        return False
    return concept.path == REPORT_PATH or bool((concept.extra or {}).get(REPORT_MARK))


def _seconds(value) -> float | None:
    try:
        return okf.parse_timestamp(value).timestamp()
    except (okf.TimestampError, TypeError, ValueError):
        return None


def _date(seconds: float) -> str:
    return dt.datetime.fromtimestamp(seconds, dt.UTC).strftime('%Y-%m-%d')


async def run_checks(wiki: WikiModel, user, *, now: float | None = None) -> dict:  # noqa: C901
    """Checks the wiki as ``user`` sees it and returns the report as a dict."""
    now = time.time() if now is None else now
    workspace = WikiWorkspace(wiki, user, actor=LINT_ACTOR)
    async with get_async_db_context() as db:
        notes = await workspace._readable_notes(db)
    concepts = await workspace._concepts_by_note([n.id for n in notes])
    notes = [n for n in notes if not is_report(concepts.get(n.id))]
    by_id = {n.id: n for n in notes}

    issues: list[LintIssue] = []

    def add(code, severity, note, message, *, target=None, target_note_id=None, source='rules'):
        concept = concepts.get(note.id)
        issues.append(
            LintIssue(
                code=code,
                severity=severity,
                note_id=note.id,
                title=note.title or '',
                path=concept.path if concept else None,
                message=message,
                target=target,
                target_note_id=target_note_id,
                source=source,
            )
        )

    # ---- OKF validator over the pages as a bundle
    files: dict[str, str] = {}
    file_note: dict[str, str] = {}
    for note in notes:
        concept = concepts.get(note.id)
        if concept is not None:
            path = f'{concept.path}.md'
        else:
            # A plain note in the wiki folder: rendered with its title only, so the validator reports it.
            path = f'_ohne-typ/{okf.slugify(note.title or "", fallback="note")}-{note.id[:8]}.md'
        files[path] = render_page(note.title or '', concept_snapshot(concept), _main_md(note))
        file_note[path] = note.id
    bundle = okf.Bundle.from_files(files)
    for issue in bundle.validate(now=dt.datetime.fromtimestamp(now, dt.UTC)):
        if issue.code in IGNORED_OKF_CODES or issue.path not in file_note:
            continue
        note = by_id[file_note[issue.path]]
        if issue.code == 'not-a-concept':
            add('not-a-concept', WARNING, note, 'Die Seite hat keinen OKF-Typ (type).', source='okf')
            continue
        add(issue.code, issue.severity, note, issue.message, source='okf')

    # ---- link index: wikilinks of the wiki's pages
    ids = list(by_id)
    links: list = []
    if ids:
        async with get_async_db_context() as db:
            for start in range(0, len(ids), 500):
                chunk = ids[start : start + 500]
                stmt = select(NoteLink).where(NoteLink.source_note_id.in_(chunk))
                links += list((await db.execute(stmt)).scalars().all())
    incoming: dict[str, set[str]] = {}
    linked_pairs: set[tuple[str, str]] = set()
    for link in links:
        if link.target_note_id is None:
            add(
                'broken-wikilink',
                WARNING,
                by_id[link.source_note_id],
                f'Der Wikilink auf „{link.target_title}“ hat kein Ziel.',
                target=link.target_title,
            )
            continue
        linked_pairs.add((link.source_note_id, link.target_note_id))
        if link.target_note_id != link.source_note_id:
            incoming.setdefault(link.target_note_id, set()).add(link.source_note_id)

    # ---- concept fields
    concept_paths = {c.path: c.note_id for nid, c in concepts.items() if nid in by_id}
    titles = {(n.title or '').strip().lower(): n.id for n in notes if n.title}
    for note in notes:
        concept = concepts.get(note.id)
        if concept is None:
            continue
        fm = {'status': concept.status, 'superseded_by': concept.superseded_by}
        status = okf_model.effective_status(fm)

        if concept.stale_after is not None and concept.stale_after <= now:
            add('stale', WARNING, note, f'Das Prüfdatum (stale_after) ist am {_date(concept.stale_after)} abgelaufen.')

        if status == 'deprecated':
            if okf_model.is_absent(concept.superseded_by):
                add(
                    'deprecated-without-successor',
                    WARNING,
                    note,
                    'Die Seite ist veraltet, nennt aber keinen Nachfolger.',
                )
            else:
                target = _successor(str(concept.superseded_by), concept.path, concept_paths, titles)
                if target is None:
                    add(
                        'superseded-by-missing',
                        WARNING,
                        note,
                        f'Der Nachfolger „{concept.superseded_by}“ ist keine Seite des Wikis.',
                        target=str(concept.superseded_by),
                    )
                else:
                    # A successor link keeps the old page reachable.
                    incoming.setdefault(note.id, set()).add(target)

        events = okf_model.verification_events({'verified': concept.verified})
        if events:
            verified_at = max(e.at for e in events).timestamp()
            changed = [(note.updated_at or 0) / 1_000_000_000]
            generated = concept.generated if isinstance(concept.generated, dict) else {}
            generated_at = _seconds(generated.get('at')) if generated.get('at') else None
            if generated_at is not None:
                changed.append(generated_at)
            if max(changed) > verified_at + VERIFY_SLACK_SECONDS:
                add(
                    'changed-since-verified',
                    INFO,
                    note,
                    f'Die Seite wurde nach der letzten Bestätigung ({_date(verified_at)}) geändert.',
                )

    # ---- orphans
    if len(notes) > 1:
        for note in notes:
            concept = concepts.get(note.id)
            if concept is not None and okf_model.effective_status({'status': concept.status}) == 'deprecated':
                continue
            if not incoming.get(note.id):
                add('orphan', INFO, note, 'Keine andere Seite des Wikis verlinkt auf diese Seite.')

    # ---- unlinked mentions
    mentions_skipped = len(notes) > MAX_PAGES_FOR_MENTIONS
    if not mentions_skipped:
        found = 0
        bodies = {n.id: _main_md(n) for n in notes}
        for target in notes:
            title = ' '.join((target.title or '').split())
            if len(title) < 3:
                continue
            for source in notes:
                if source.id == target.id or (source.id, target.id) in linked_pairs:
                    continue
                if title.lower() not in bodies[source.id].lower():
                    continue
                if _mention_spans(bodies[source.id], title):
                    add(
                        'unlinked-mention',
                        INFO,
                        source,
                        f'Die Seite erwähnt „{title}“, ohne darauf zu verlinken.',
                        target=title,
                        target_note_id=target.id,
                    )
                    found += 1
            if found >= MAX_MENTION_ISSUES:
                break

    issues.sort(key=lambda i: (SEVERITY_ORDER.get(i.severity, 3), i.code, (i.title or '').lower(), i.message))
    counts = {ERROR: 0, WARNING: 0, INFO: 0}
    for issue in issues:
        counts[issue.severity] = counts.get(issue.severity, 0) + 1
    return {
        'checked_at': okf.format_timestamp(dt.datetime.fromtimestamp(now, dt.UTC)),
        'pages': len(notes),
        'counts': counts,
        'issues': [i.to_dict() for i in issues[:MAX_ISSUES]],
        'truncated': len(issues) > MAX_ISSUES,
        'mentions_skipped': mentions_skipped,
    }


def _successor(value: str, from_path: str, concept_paths: dict[str, str], titles: dict[str, str]) -> str | None:
    """Note id of the page ``superseded_by`` names: a relative or root path, a concept path or a title."""
    value = value.strip()
    if not value:
        return None
    from_file = f'{from_path}.md'
    for from_root in (False, True):
        resolved = okf.resolve(value, from_file, from_root=from_root)
        if resolved.in_bundle and resolved.path.endswith('.md') and resolved.path[:-3] in concept_paths:
            return concept_paths[resolved.path[:-3]]
    bare = value.lstrip('/').removesuffix('.md')
    if bare in concept_paths:
        return concept_paths[bare]
    return titles.get(value.lower())


def filter_report(report: dict, readable_note_ids: set[str]) -> dict:
    """The report with only the issues about notes the viewer may read (counts recomputed)."""
    issues = [
        i
        for i in report.get('issues') or []
        if i.get('note_id') in readable_note_ids
        and (not i.get('target_note_id') or i['target_note_id'] in readable_note_ids)
    ]
    counts = {ERROR: 0, WARNING: 0, INFO: 0}
    for issue in issues:
        counts[issue['severity']] = counts.get(issue['severity'], 0) + 1
    return {**report, 'issues': issues, 'counts': counts}
