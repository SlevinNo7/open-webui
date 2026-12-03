"""History, diffs and the review of proposals of the wiki agent (fork:notes-graph).

Every write of the agent is a ``wiki_change`` with a snapshot before and after. With the
autonomy 'autonomous' it is applied at once (status ``applied``). With 'suggest' (every
change) or 'draft' (changes to pages that existed before the job) it waits as ``pending``
until a human accepts it (it is applied and becomes ``applied``, so it can be undone like any
other) or rejects it (``rejected``, the note is not touched).

A proposal for a page that does not exist yet has the placeholder note id ``proposed:<uuid>``;
accepting it creates the note and stores the real id in the change.
"""

from __future__ import annotations

import difflib
import time

from open_webui.models.folders import Folders
from open_webui.models.notes import NoteForm, Notes
from open_webui.notes_graph.wiki.agent.workspace import (
    UndoConflict,
    _same,
    _write_concept,
    normalize_path,
    render_page,
    restore,
    snapshot,
)
from open_webui.notes_graph.wiki.models import WikiChangeModel, WikiModel, Wikis
from open_webui.utils.access_control.folders import has_folder_access
from open_webui.utils.access_control.notes import has_note_access

PROPOSED_PREFIX = 'proposed:'
MAX_DIFF_LINES = 2000


class ReviewConflict(UndoConflict):
    """The page changed since the proposal was made, or its path is taken now."""


# --------------------------------------------------------------------------- diff


def _render(state: dict | None) -> list[str]:
    if state is None:
        return []
    return render_page(state.get('title') or '', state.get('concept'), state.get('md') or '').splitlines()


def diff_lines(before: dict | None, after: dict | None, context: int = 3) -> list[dict]:
    """A unified line diff of the two states as OKF pages (frontmatter and body).

    Each entry is ``{'op': ' '|'+'|'-'|'@', 'text': ...}``; '@' starts a hunk.
    """
    out: list[dict] = []
    a, b = _render(before), _render(after)
    for line in difflib.unified_diff(a, b, lineterm='', n=context):
        if line.startswith(('---', '+++')):
            continue
        op = '@' if line.startswith('@@') else line[:1]
        out.append({'op': op, 'text': line if op == '@' else line[1:]})
        if len(out) >= MAX_DIFF_LINES:
            out.append({'op': '@', 'text': '…'})
            break
    return out


def diff_stats(before: dict | None, after: dict | None) -> dict:
    added = removed = 0
    for line in difflib.ndiff(_render(before), _render(after)):
        if line.startswith('+ '):
            added += 1
        elif line.startswith('- '):
            removed += 1
    return {'added': added, 'removed': removed}


def summary(change: WikiChangeModel) -> dict:
    """A change without its snapshots, for lists: title, path, line counts."""
    state = change.after or change.before or {}
    concept = state.get('concept') or {}
    before_title = (change.before or {}).get('title')
    return {
        'id': change.id,
        'job_id': change.job_id,
        'wiki_id': change.wiki_id,
        'note_id': None if change.note_id.startswith(PROPOSED_PREFIX) else change.note_id,
        'action': change.action,
        'status': change.status,
        'actor': change.actor,
        'created_at': change.created_at,
        'title': state.get('title'),
        'old_title': before_title if before_title and before_title != state.get('title') else None,
        'path': concept.get('path'),
        'reviewed': (change.after or {}).get('reviewed'),
        'stats': diff_stats(change.before, change.after),
    }


def detail(change: WikiChangeModel) -> dict:
    return {**summary(change), 'diff': diff_lines(change.before, change.after)}


# --------------------------------------------------------------------------- visibility


async def visible_changes(changes: list[WikiChangeModel], user, wiki_permission: str) -> list[WikiChangeModel]:
    """The changes the user may see.

    A change of an existing note is visible to whoever may read the note. A proposal for a new
    page is visible to everyone who may review it (write access to the wiki) and to the user
    of its job. A change of a deleted note only to whoever made it.
    """
    notes: dict[str, bool | None] = {}
    job_users: dict[str, str | None] = {}

    async def job_user(job_id: str | None) -> str | None:
        if not job_id:
            return None
        if job_id not in job_users:
            job = await Wikis.get_job_by_id(job_id)
            job_users[job_id] = job.user_id if job else None
        return job_users[job_id]

    out = []
    for change in changes:
        if change.note_id.startswith(PROPOSED_PREFIX):
            if wiki_permission == 'write' or await job_user(change.job_id) == user.id:
                out.append(change)
            continue
        if change.note_id not in notes:
            note = await Notes.get_note_by_id(change.note_id)
            notes[change.note_id] = None if note is None else await has_note_access(user.id, note, 'read')
        readable = notes[change.note_id]
        if readable or (
            readable is None and (change.actor == f'human:{user.id}' or await job_user(change.job_id) == user.id)
        ):
            out.append(change)
    return out


# --------------------------------------------------------------------------- review


def _reviewed(user, decision: str) -> dict:
    return {'by': f'human:{user.id}', 'at': time.time_ns(), 'decision': decision}


async def _free_path(wiki_id: str, path: str) -> str:
    candidate, n = path, 1
    while await Wikis.get_concept_by_path(wiki_id, candidate):
        n += 1
        candidate = f'{path}-{n}'
    return candidate


async def accept_change(wiki: WikiModel, change: WikiChangeModel, user, *, force: bool = False) -> WikiChangeModel:
    """Applies a pending proposal; afterwards it is an ordinary applied change that can be undone.

    Raises ``ReviewConflict`` when the page changed since the proposal (unless ``force``),
    ``PermissionError`` without write access, ``ValueError`` when the change is not pending.
    """
    if change.status != 'pending':
        raise ValueError(f'change is {change.status}, not pending')
    proposed = {k: v for k, v in change.after.items() if k != 'reviewed'}
    if change.note_id.startswith(PROPOSED_PREFIX):
        return await _accept_new_page(wiki, change, proposed, user, force)
    return await _accept_update(wiki, change, proposed, user, force)


async def _claim(change: WikiChangeModel) -> None:
    """Marks the proposal applied first, so two reviewers cannot apply it twice."""
    if await Wikis.update_change(change.id, 'pending', {'status': 'applied'}) is None:
        raise ValueError('change was already reviewed')


async def _accept_new_page(wiki: WikiModel, change: WikiChangeModel, proposed: dict, user, force: bool):
    folder = await Folders.get_folder_by_id(proposed.get('folder_id') or wiki.root_folder_id)
    folder = folder or await Folders.get_folder_by_id(wiki.root_folder_id)
    if folder is None or not await has_folder_access(user.id, folder, 'write', None):
        raise PermissionError('no write access to the wiki folder')
    concept = dict(proposed['concept'])
    path = normalize_path(concept['path'])
    if await Wikis.get_concept_by_path(wiki.id, path):
        if not force:
            raise ReviewConflict(f'a page with the path {path} exists now')
        path = await _free_path(wiki.id, path)
    concept['path'] = path
    await _claim(change)
    try:
        note = await Notes.insert_new_note(
            user.id,
            NoteForm(
                title=proposed['title'],
                data={'content': {'md': proposed['md']}},
                folder_id=folder.id,
                access_grants=[],
            ),
        )
        await _write_concept(wiki.id, note.id, concept)
    except Exception:
        await Wikis.update_change(change.id, 'applied', {'status': 'pending'})
        raise
    after = {**(await snapshot(note.id)), 'reviewed': _reviewed(user, 'accepted')}
    return await Wikis.update_change(change.id, 'applied', {'note_id': note.id, 'before': None, 'after': after})


async def _accept_update(wiki: WikiModel, change: WikiChangeModel, proposed: dict, user, force: bool):
    note = await Notes.get_note_by_id(change.note_id)
    if note is None:
        raise ReviewConflict('the page was deleted after the proposal')
    if not await has_note_access(user.id, note, 'write'):
        raise PermissionError('no write access to the page')
    current = await snapshot(note.id)
    if not _same(current, change.before) and not force:
        raise ReviewConflict('the page was changed after the proposal')
    await _claim(change)
    await restore(wiki.id, note.id, proposed)
    after = {**(await snapshot(note.id)), 'reviewed': _reviewed(user, 'accepted')}
    # ``before`` is the page as it was right before accepting, so undo restores exactly that.
    return await Wikis.update_change(change.id, 'applied', {'before': current, 'after': after})


async def reject_change(wiki: WikiModel, change: WikiChangeModel, user) -> WikiChangeModel:
    """Discards a pending proposal; the page stays as it is."""
    if change.status != 'pending':
        raise ValueError(f'change is {change.status}, not pending')
    if not change.note_id.startswith(PROPOSED_PREFIX):
        note = await Notes.get_note_by_id(change.note_id)
        if note is not None and not await has_note_access(user.id, note, 'write'):
            raise PermissionError('no write access to the page')
    after = {**(change.after or {}), 'reviewed': _reviewed(user, 'rejected')}
    rejected = await Wikis.update_change(change.id, 'pending', {'status': 'rejected', 'after': after})
    if rejected is None:
        raise ValueError('change was already reviewed')
    return rejected


async def review_many(
    wiki: WikiModel, changes: list[WikiChangeModel], user, decision: str, *, force: bool = False
) -> dict:
    """Accepts or rejects several proposals, oldest first. A conflict skips only that proposal."""
    done, skipped = [], []
    for change in sorted(changes, key=lambda c: (c.created_at, c.id)):
        if change.status != 'pending':
            continue
        try:
            if decision == 'accept':
                result = await accept_change(wiki, change, user, force=force)
            else:
                result = await reject_change(wiki, change, user)
            done.append(summary(result))
        except (UndoConflict, PermissionError, ValueError) as e:
            skipped.append({'change_id': change.id, 'title': (change.after or {}).get('title'), 'reason': str(e)})
    return {'done': done, 'skipped': skipped}
