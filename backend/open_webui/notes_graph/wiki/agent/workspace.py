"""What the agent may see and change in one wiki, with the rights of one user (fork:notes-graph).

A wiki is a note folder with its subfolders. The agent sees a note only when it lies in
one of these folders *and* the user may read it (``Notes._has_permission`` through
``service.readable_by``). It changes a note only with write access (``has_note_access``)
and creates a note only in a folder the user may write to. A note the user cannot read
behaves exactly like a note that does not exist, so neither its title nor its path leaks.

A page is shown to the model as one Markdown file: OKF frontmatter built from the note
title and its ``wiki_concept`` row, then the body (the note's main page). Writes go the
other way and are recorded as ``wiki_change`` rows with a snapshot before and after.
"""

from __future__ import annotations

import copy
import logging
import re
import uuid
from typing import Any

from sqlalchemy import func, select

from open_webui.internal.db import get_async_db_context
from open_webui.models.folders import Folder, Folders
from open_webui.models.notes import Note, NoteForm, Notes, NoteUpdateForm, get_page
from open_webui.notes_graph import okf
from open_webui.notes_graph.okf import model as okf_model
from open_webui.notes_graph.service import get_group_ids, readable_by
from open_webui.notes_graph.wiki.models import (
    WikiChangeForm,
    WikiChangeModel,
    WikiConceptForm,
    WikiLogForm,
    WikiModel,
    Wikis,
)
from open_webui.utils.access_control.folders import has_folder_access
from open_webui.utils.access_control.notes import has_note_access

log = logging.getLogger(__name__)

# Concept columns that hold OKF frontmatter keys of the same name.
CONCEPT_FIELDS = (
    'type',
    'description',
    'status',
    'superseded_by',
    'resource',
    'stale_after',
    'sources',
    'generated',
    'verified',
    'usage_window',
)
# Order of keys when frontmatter is built from a concept.
FRONTMATTER_ORDER = ('type', 'title', 'description', 'status', 'superseded_by', 'resource', 'stale_after')
# Keys the agent may not set: a verification is a human's or a checker's statement, and
# ``generated`` is always the agent itself.
PROTECTED_KEYS = ('verified', 'generated')

MAX_WIKI_NOTES = 2000
SNIPPET = 160


class ToolError(Exception):
    """An error the model gets back as the tool result."""


class UndoConflict(Exception):
    """The note changed after the change being undone."""


# --------------------------------------------------------------------------- frontmatter <-> concept


def _iso(seconds: int | None) -> str | None:
    return okf.format_timestamp(seconds) if seconds is not None else None


def concept_snapshot(concept) -> dict | None:
    if concept is None:
        return None
    return {
        'path': concept.path,
        **{field: copy.deepcopy(getattr(concept, field)) for field in CONCEPT_FIELDS},
        'extra': copy.deepcopy(concept.extra) or None,
    }


def build_frontmatter(title: str, concept: dict | None) -> dict:
    """The OKF frontmatter of a page, from its note title and concept snapshot."""
    fm: dict[str, Any] = {}
    concept = concept or {}
    for key in FRONTMATTER_ORDER:
        value = title if key == 'title' else concept.get(key)
        if key == 'stale_after':
            value = _iso(value)
        if not okf_model.is_absent(value):
            fm[key] = value
    for key in ('sources', 'usage_window', 'generated', 'verified'):
        if not okf_model.is_absent(concept.get(key)):
            fm[key] = concept[key]
    for key, value in (concept.get('extra') or {}).items():
        if key not in fm and not okf_model.is_absent(value):
            fm[key] = value
    return fm


def render_page(title: str, concept: dict | None, body: str) -> str:
    return okf.Document(build_frontmatter(title, concept), body).dumps()


def split_frontmatter(fm: dict) -> tuple[str | None, dict, dict]:
    """(title, concept columns, extra keys) of a frontmatter mapping."""
    title = fm.get('title')
    columns: dict[str, Any] = {}
    extra: dict[str, Any] = {}
    for key, value in fm.items():
        if key == 'title' or okf_model.is_absent(value):
            continue
        if key in CONCEPT_FIELDS:
            if key == 'stale_after':
                try:
                    value = int(okf.parse_timestamp(value).timestamp())
                except okf.TimestampError as e:
                    raise ToolError(f'stale_after is not a valid date: {e}') from e
            elif key in ('type', 'description', 'status', 'superseded_by', 'resource'):
                value = str(value)
            columns[key] = value
        else:
            extra[key] = value
    return (str(title).strip() if not okf_model.is_absent(title) else None), columns, extra


def normalize_path(path: str) -> str:
    """A concept path: slugified segments without ``.md``, e.g. ``datenbanken/postgresql``."""
    path = (path or '').strip().replace('\\', '/')
    if path.lower().endswith('.md'):
        path = path[:-3]
    segments = [okf.slugify(s) for s in path.split('/') if s.strip() and s.strip() not in ('.', '..')]
    if not segments:
        raise ToolError('path is empty')
    return '/'.join(segments)


def parse_content(content: Any, max_chars: int) -> tuple[dict, str, bool]:
    """(frontmatter patch without protected keys, body, has frontmatter) of a page the model wrote."""
    if not isinstance(content, str):
        raise ToolError('content must be a string')
    if len(content) > max_chars:
        raise ToolError(f'content is longer than {max_chars} characters')
    doc = okf.Document.parse(content)
    if doc.error:
        raise ToolError(f'frontmatter is invalid: {doc.error}')
    if not doc.has_frontmatter:
        return {}, content, False
    return {k: v for k, v in doc.data.items() if k not in PROTECTED_KEYS}, doc.body.lstrip('\n'), True


def merge_frontmatter(before: dict | None, patch: dict, title: str | None) -> tuple[str | None, dict]:
    """(new title or None, new concept) after merging ``patch`` into the page's frontmatter.

    The concept's ``path`` is the old one (None for a page without concept); ``verified`` and
    ``generated`` stay as they were.
    """
    old = (before or {}).get('concept') or {}
    fm = build_frontmatter('', old)
    fm.pop('title', None)
    for key, value in patch.items():
        if value is None:
            fm.pop(key, None)
        else:
            fm[key] = value
    new_title, columns, extra = split_frontmatter({**fm, 'title': patch.get('title', title)})
    concept = {
        'path': old.get('path'),
        **{field: columns.get(field) for field in CONCEPT_FIELDS},
        'extra': extra or None,
    }
    concept['verified'] = old.get('verified')
    concept['generated'] = old.get('generated')
    return new_title, concept


# --------------------------------------------------------------------------- snapshots


def _main_md(note) -> str:
    try:
        return get_page(note.data, 'main')['content'].get('md') or ''
    except Exception:
        return (note.data or {}).get('content', {}).get('md') or ''


async def snapshot(note_id: str, db=None) -> dict | None:
    """Title, body and concept of a note, the unit a change records and undo restores."""
    note = await Notes.get_note_by_id(note_id, db=db)
    if note is None:
        return None
    concept = await Wikis.get_concept_by_note_id(note_id, db=db)
    return {
        'title': note.title,
        'md': _main_md(note),
        'folder_id': note.folder_id,
        'concept': concept_snapshot(concept),
    }


_NOT_TEXT = re.compile(r'[\W_]+')


def text_fingerprint(md: str | None) -> str:
    """The words of a text without Markdown punctuation and whitespace.

    The note editor rewrites agent-written Markdown when it first opens a note (headings,
    line breaks, ``[^key]`` footnotes become plain text). Such a rewrite is not an edit:
    undo and the "generated by" bookkeeping compare fingerprints, not raw Markdown.
    """
    return _NOT_TEXT.sub('', md or '').casefold()


def _same(a: dict | None, b: dict | None) -> bool:
    if a is None or b is None:
        return a is b
    return (
        a.get('title') == b.get('title')
        and a.get('concept') == b.get('concept')
        and text_fingerprint(a.get('md')) == text_fingerprint(b.get('md'))
    )


async def _emit_note_updated(note) -> None:
    """Tells open editors to reload, like upstream's note tools do. Best effort."""
    try:
        from open_webui.socket.main import sio

        await sio.emit('events', {'data': {'type': 'note:updated', 'data': note.model_dump()}}, to=f'note:{note.id}')
    except Exception:  # pragma: no cover - no socket server in tests
        log.debug('note:updated not sent for %s', note.id)


async def _write_note(note_id: str, title: str | None, md: str | None):
    form: dict[str, Any] = {}
    if title is not None:
        form['title'] = title
    if md is not None:
        form['data'] = {'content': {'md': md}}
        form['page_id'] = 'main'
    note = await Notes.update_note_by_id(note_id, NoteUpdateForm(**form))
    if note is not None:
        await _emit_note_updated(note)
    return note


async def _write_concept(wiki_id: str, note_id: str, concept: dict | None) -> None:
    if concept is None:
        await Wikis.delete_concept_by_note_id(note_id)
        return
    await Wikis.upsert_concept(
        wiki_id,
        note_id,
        WikiConceptForm(
            path=concept['path'],
            **{field: concept.get(field) for field in CONCEPT_FIELDS},
            extra=concept.get('extra') or None,
        ),
    )


async def restore(wiki_id: str, note_id: str, state: dict | None) -> None:
    """Makes the note look like ``state``; ``None`` deletes it."""
    if state is None:
        await Notes.delete_note_by_id(note_id)
        await Wikis.delete_concept_by_note_id(note_id)
        return
    await _write_note(note_id, state['title'], state['md'])
    await _write_concept(wiki_id, note_id, state.get('concept'))


# --------------------------------------------------------------------------- workspace


class WikiWorkspace:
    """The tools' view of one wiki for one user. Not shared between jobs."""

    def __init__(
        self,
        wiki: WikiModel,
        user,
        *,
        actor: str,
        job_id: str | None = None,
        config: dict | None = None,
    ):
        from open_webui.notes_graph.wiki.agent.config import DEFAULTS

        self.wiki = wiki
        self.user = user
        self.actor = actor
        self.job_id = job_id
        self.config = {**DEFAULTS, **(config or {})}
        self.changed_notes: set[str] = set()
        self.change_ids: list[str] = []
        # Autonomy 'suggest' and 'draft': this job's open proposals by note id, or by
        # 'path:<concept path>' for a page that does not exist yet.
        self.proposals: dict[str, WikiChangeModel] = {}
        self.proposal_ids: list[str] = []
        self.created_notes: set[str] = set()
        self.log_ids: list[str] = []
        self._group_ids: list[str] | None = None

    # -- visibility

    def _folder_ids_select(self):
        folders = select(Folder.id).where(Folder.id == self.wiki.root_folder_id).cte('wiki_folders', recursive=True)
        # UNION (not UNION ALL) ends even on a parent loop.
        folders = folders.union(select(Folder.id).join(folders, Folder.parent_id == folders.c.id))
        return select(folders.c.id)

    async def _readable_notes(self, db, where=None, limit: int = MAX_WIKI_NOTES) -> list[Note]:
        if self._group_ids is None:
            self._group_ids = await get_group_ids(self.user.id, db)
        stmt = select(Note).where(Note.folder_id.in_(self._folder_ids_select()))
        if where is not None:
            stmt = stmt.where(where)
        stmt = readable_by(stmt, self.user.id, self._group_ids, db)
        stmt = stmt.order_by(Note.updated_at.desc()).limit(limit)
        return list((await db.execute(stmt)).scalars().all())

    async def _concepts_by_note(self, note_ids: list[str]) -> dict[str, Any]:
        concepts = await Wikis.get_concepts_by_wiki_id(self.wiki.id)
        wanted = set(note_ids)
        return {c.note_id: c for c in concepts if c.note_id in wanted}

    async def resolve(self, ref: str) -> tuple[Any, Any] | None:
        """(note, concept) for a concept path, a note id or a title; None if unknown or not readable."""
        ref = (ref or '').strip()
        if not ref:
            return None
        candidates: list[str] = []
        stripped = ref.lstrip('/')
        if stripped.lower().endswith('.md'):
            stripped = stripped[:-3]
        for path in dict.fromkeys([stripped, _try_normalize(stripped)]):
            if path:
                concept = await Wikis.get_concept_by_path(self.wiki.id, path)
                if concept:
                    candidates.append(concept.note_id)
        candidates.append(ref)
        async with get_async_db_context() as db:
            for note_id in candidates:
                notes = await self._readable_notes(db, Note.id == note_id, limit=1)
                if notes:
                    return notes[0], await Wikis.get_concept_by_note_id(notes[0].id)
            notes = await self._readable_notes(db, func.lower(Note.title) == ref.lower(), limit=1)
            if notes:
                return notes[0], await Wikis.get_concept_by_note_id(notes[0].id)
        return None

    # -- tools: reading

    async def index(self) -> dict:
        """Every readable page of the wiki: path, title, type, description, status."""
        async with get_async_db_context() as db:
            notes = await self._readable_notes(db)
        concepts = await self._concepts_by_note([n.id for n in notes])
        pages = []
        for note in notes:
            concept = concepts.get(note.id)
            entry = {'path': concept.path if concept else None, 'id': note.id, 'title': note.title}
            if concept:
                for key in ('type', 'description', 'status'):
                    if getattr(concept, key):
                        entry[key] = getattr(concept, key)
            pages.append(entry)
        for key, change in self.proposals.items():
            if key.startswith('path:'):
                pages.append({'path': key[5:], 'id': None, 'title': change.after['title'], 'proposed': True})
        pages.sort(key=lambda p: (p['path'] is None, p['path'] or '', (p['title'] or '').lower()))
        return {'wiki': self.wiki.name, 'pages': pages, 'truncated': len(notes) >= MAX_WIKI_NOTES}

    async def search(self, query: str, limit: int = 10) -> dict:
        """Readable pages whose title, path, description or text contain the query words."""
        terms = [t for t in (query or '').lower().split() if t]
        if not terms:
            raise ToolError('query is empty')
        limit = max(1, min(int(limit or 10), 50))
        async with get_async_db_context() as db:
            notes = await self._readable_notes(db)
        concepts = await self._concepts_by_note([n.id for n in notes])
        hits = []
        for note in notes:
            concept = concepts.get(note.id)
            title = (note.title or '').lower()
            head = ' '.join(
                filter(None, [title, concept.path if concept else '', concept.description if concept else ''])
            )
            text = ((note.data or {}).get('search_text') or _main_md(note)).lower()
            score = 0
            for term in terms:
                if term in head.lower():
                    score += 3
                if term in text:
                    score += 1 + min(text.count(term), 5) / 10
            if score <= 0:
                continue
            md = _main_md(note)
            pos = max(0, min((md.lower().find(t) for t in terms if t in md.lower()), default=0) - 40)
            snippet = ('…' if pos else '') + md[pos : pos + SNIPPET].replace('\n', ' ')
            hits.append(
                (
                    score,
                    {
                        'path': concept.path if concept else None,
                        'id': note.id,
                        'title': note.title,
                        'description': concept.description if concept else None,
                        'snippet': snippet,
                    },
                )
            )
        hits.sort(key=lambda h: -h[0])
        return {'results': [h[1] for h in hits[:limit]]}

    def _proposal_for(self, ref: str, note) -> WikiChangeModel | None:
        """This job's open proposal for a page, so the agent keeps working on its own version."""
        if note is not None:
            return self.proposals.get(note.id)
        path = _try_normalize((ref or '').strip().lstrip('/'))
        return self.proposals.get(f'path:{path}') if path else None

    async def read(self, page: str) -> dict:
        found = await self.resolve(page)
        proposal = self._proposal_for(page, found[0] if found else None)
        if proposal is not None:
            after = proposal.after
            return {
                'path': after['concept']['path'],
                'id': None if found is None else found[0].id,
                'content': render_page(after['title'], after['concept'], after['md']),
                'proposed': True,
                'subpages': [],
            }
        if found is None:
            raise ToolError(f'page not found: {page}')
        note, concept = found
        pages = (note.data or {}).get('pages') or []
        return {
            'path': concept.path if concept else None,
            'id': note.id,
            'content': render_page(note.title, concept_snapshot(concept), _main_md(note)),
            # Other pages of a multi-page note are listed, the agent edits the main page only.
            'subpages': [p.get('title') for p in pages if p.get('id') != 'main'],
        }

    # -- tools: writing

    async def _target_folder(self, path: str) -> str:
        """The deepest existing wiki folder named like the path's directories; else the root."""
        folder_id = self.wiki.root_folder_id
        async with get_async_db_context() as db:
            for segment in path.split('/')[:-1]:
                rows = (await db.execute(select(Folder).where(Folder.parent_id == folder_id))).scalars().all()
                match = next((f for f in rows if okf.slugify(f.name or '') == segment), None)
                if match is None:
                    break
                folder_id = match.id
        return folder_id

    async def _free_path(self, path: str) -> str:
        candidate, n = path, 1
        while await Wikis.get_concept_by_path(self.wiki.id, candidate):
            n += 1
            candidate = f'{path}-{n}'
        return candidate

    async def write(self, path: str, content: str, title: str | None = None) -> dict:
        """Creates or changes one page from Markdown with optional frontmatter.

        Frontmatter keys are merged into the page's frontmatter; a key set to null is removed.
        ``verified`` and ``generated`` cannot be set; ``generated`` records this agent.
        """
        patch, body, has_frontmatter = parse_content(content, self.config['max_page_chars'])
        found = await self.resolve(path)
        note = found[0] if found else None
        proposal = self._proposal_for(path, note)
        key = note.id if note else (proposal.id if proposal else None)
        if (key is None or key not in self.changed_notes) and len(self.changed_notes) >= self.config[
            'max_pages_per_job'
        ]:
            raise ToolError('page limit of this job reached')

        before = proposal.before if proposal else (await snapshot(note.id) if note else None)
        # The state the agent last saw: its own proposal, else the page itself.
        base = proposal.after if proposal else before
        new_title, new_concept = merge_frontmatter(base, patch, title)
        new_title = await self._settle_title_and_path(path, note, base, new_title, new_concept)
        if base is not None and _same(base, {'title': new_title, 'md': body, 'concept': new_concept}):
            return {'status': 'unchanged', 'path': new_concept['path'], 'id': note.id if note else None}

        new_concept['generated'] = {'by': self.actor, 'at': okf.format_timestamp()}
        if self._needs_review(note):
            return await self._propose(note, proposal, before, new_title, body, new_concept)
        if note is None:
            note = await self._create_note(new_concept['path'], new_title, body)
            self.created_notes.add(note.id)
            action = 'create'
        else:
            if not await has_note_access(self.user.id, note, 'write'):
                raise ToolError(f'no write access to page: {path}')
            await _write_note(note.id, new_title, body)
            old_status = ((before or {}).get('concept') or {}).get('status')
            action = 'deprecate' if new_concept['status'] == 'deprecated' != old_status else 'update'
        return await self._record(note.id, action, before, new_concept)

    async def _settle_title_and_path(self, path: str, note, base: dict | None, title: str | None, concept: dict) -> str:
        """Fills in the concept path (and type and status of a new page); returns the title."""
        if base is not None and note is None:
            # This job's proposal for a page that does not exist yet.
            concept['path'] = base['concept']['path']
            return title or base['title']
        if note is None:
            concept['path'] = normalize_path(path)
            if await Wikis.get_concept_by_path(self.wiki.id, concept['path']):
                # The path exists, but its note is not readable for this user.
                raise ToolError(f'page cannot be created: {path}')
            concept['type'] = concept['type'] or self.config['default_type']
            if self.autonomy == 'draft':
                # New pages are drafts until a human marks them stable.
                concept['status'] = 'draft'
            return title or concept['path'].rsplit('/', 1)[-1].replace('-', ' ').capitalize()
        title = title or base['title']
        if not concept['path']:
            # A plain note in the wiki folder becomes a concept on its first write.
            stem = title if path.strip() == note.id else path
            concept['path'] = await self._free_path(normalize_path(stem))
        return title

    # -- autonomy

    @property
    def autonomy(self) -> str:
        return self.config.get('autonomy') or 'autonomous'

    def _needs_review(self, note) -> bool:
        """'suggest': every change is a proposal. 'draft': new pages are written directly as
        drafts, changes to pages that existed before this job are proposals."""
        if self.autonomy == 'suggest':
            return True
        if self.autonomy == 'draft':
            return note is not None and note.id not in self.created_notes
        return False

    async def _propose(self, note, proposal, before, title: str, body: str, concept: dict) -> dict:
        """Stores the change as a pending ``wiki_change`` instead of writing the note."""
        if note is not None:
            if not await has_note_access(self.user.id, note, 'write'):
                raise ToolError(f'no write access to page: {concept["path"]}')
            folder_id = note.folder_id
        else:
            folder_id = await self._writable_folder(concept['path'])
        after = {'title': title, 'md': body, 'folder_id': folder_id, 'concept': concept}
        old_status = ((before or {}).get('concept') or {}).get('status')
        if before is None:
            action = 'create'
        else:
            action = 'deprecate' if concept['status'] == 'deprecated' != old_status else 'update'

        if proposal is not None:
            change = await Wikis.update_change(proposal.id, 'pending', {'after': after})
            if change is None:
                raise ToolError('the proposal for this page was already reviewed; read the page again')
        else:
            change = await Wikis.insert_new_change(
                self.wiki.id,
                WikiChangeForm(
                    job_id=self.job_id,
                    # A page that does not exist yet gets its id when the proposal is accepted.
                    note_id=note.id if note is not None else f'proposed:{uuid.uuid4()}',
                    action=action,
                    before=before,
                    after=after,
                    actor=self.actor,
                ),
                status='pending',
            )
            self.proposal_ids.append(change.id)
        self.proposals[note.id if note is not None else f'path:{concept["path"]}'] = change
        self.changed_notes.add(note.id if note is not None else change.id)
        return {
            'status': 'proposed',
            'path': concept['path'],
            'id': note.id if note is not None else None,
            'note': 'A human reviews this change before it is applied.',
        }

    async def _writable_folder(self, path: str) -> str:
        folder_id = await self._target_folder(path)
        folder = await Folders.get_folder_by_id(folder_id)
        if folder is None or not await has_folder_access(self.user.id, folder, 'write', None):
            raise ToolError('no write access to the wiki folder')
        return folder_id

    async def _create_note(self, path: str, title: str, body: str):
        folder_id = await self._writable_folder(path)
        note = await Notes.insert_new_note(
            self.user.id,
            NoteForm(title=title, data={'content': {'md': body}}, folder_id=folder_id, access_grants=[]),
        )
        if note is None:
            raise ToolError('page could not be created')
        return note

    async def _record(self, note_id: str, action: str, before: dict | None, concept: dict) -> dict:
        await _write_concept(self.wiki.id, note_id, concept)
        change = await Wikis.insert_new_change(
            self.wiki.id,
            WikiChangeForm(
                job_id=self.job_id,
                note_id=note_id,
                action=action,
                before=before,
                after=await snapshot(note_id),
                actor=self.actor,
            ),
        )
        self.changed_notes.add(note_id)
        self.change_ids.append(change.id)
        return {'status': 'created' if action == 'create' else 'updated', 'path': concept['path'], 'id': note_id}

    async def write_log(self, text: str, kind: str = 'Update', pages: list[str] | None = None) -> dict:
        text = (text or '').strip()
        if not text:
            raise ToolError('text is empty')
        note_ids = []
        for page in pages or []:
            found = await self.resolve(page)
            if found:
                note_ids.append(found[0].id)
        entry = await Wikis.insert_new_log_entry(
            self.wiki.id,
            WikiLogForm(
                folder_id=self.wiki.root_folder_id,
                kind=(kind or 'Update').strip()[:40],
                text=text[:2000],
                note_ids=note_ids,
                actor=self.actor,
            ),
        )
        self.log_ids.append(entry.id)
        return {'status': 'logged', 'date': entry.date}


def _try_normalize(path: str) -> str | None:
    try:
        return normalize_path(path)
    except ToolError:
        return None


# --------------------------------------------------------------------------- undo


async def undo_change(change: WikiChangeModel, user, *, force: bool = False) -> WikiChangeModel:
    """Restores the state before ``change`` and records the revert as a change of its own.

    Raises ``UndoConflict`` when the note no longer looks like right after the change
    (someone edited it since), unless ``force``. Raises ``PermissionError`` without write
    access to the note, ``ValueError`` when the change cannot be undone.
    """
    if change.status != 'applied':
        raise ValueError(
            'change was already reverted' if change.status == 'reverted' else f'change is {change.status}, not applied'
        )
    if change.action == 'revert':
        raise ValueError('a revert cannot be undone; change the page instead')

    note = await Notes.get_note_by_id(change.note_id)
    if note is not None and not await has_note_access(user.id, note, 'write'):
        raise PermissionError('no write access to the page')
    current = await snapshot(change.note_id) if note is not None else None

    if note is None:
        if change.before is not None:
            raise UndoConflict('the page was deleted after the change')
        # Created and deleted since: nothing left to undo.
        await Wikis.mark_change_reverted(change.id)
        return change
    if not _same(current, change.after) and not force:
        raise UndoConflict('the page was changed after this change')

    note_id = change.note_id
    await restore(change.wiki_id, note_id, change.before)
    after = await snapshot(note_id)

    if not await Wikis.mark_change_reverted(change.id):
        raise ValueError('change was already reverted')
    return await Wikis.insert_new_change(
        change.wiki_id,
        WikiChangeForm(
            note_id=note_id,
            action='revert',
            before=current,
            after=after,
            actor=f'human:{user.id}',
        ),
    )


async def undo_job(job_id: str, user, *, force: bool = False) -> dict:
    """Undoes the applied changes of a job, newest first. Stops at the first conflict."""
    reverted, skipped = [], []
    for change in reversed(await Wikis.get_changes_by_job_id(job_id)):
        if change.status != 'applied':
            continue
        try:
            revert = await undo_change(change, user, force=force)
            reverted.append({'change_id': change.id, 'revert_id': revert.id})
        except (UndoConflict, PermissionError, ValueError) as e:
            skipped.append({'change_id': change.id, 'note_id': change.note_id, 'reason': str(e)})
            break
    return {'reverted': reverted, 'skipped': skipped}
