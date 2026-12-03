"""Import of an OKF bundle (ZIP) into a wiki folder (fork:notes-graph).

Two steps that share one planner, so the preview shows exactly what the import does:

1. ``plan_import`` reads the bundle and decides per file: a concept becomes a note with a
   ``wiki_concept`` row, a further page of an exported note becomes a page of that note,
   Markdown without ``type`` becomes a plain note or is skipped, and everything else
   (assets, ``index.md``, ``log.md``, hidden files) is not imported as a note. A concept
   conflicts with an existing note when its ``x-openwebui-id`` names a note the importer
   may edit, or when the wiki already has a concept at its path. The default conflict
   action (update, skip, copy) can be overridden per file.
2. ``apply_import`` carries the plan out: it creates folders below the target folder,
   writes notes with Markdown links to imported concepts turned into ``[[wikilinks]]``,
   stores the OKF fields (unknown keys in ``extra``), copies the bundle metadata and
   ``AGENTS.md`` into the wiki config and ``log.md`` entries into ``wiki_log``, and records
   an import job with one ``wiki_change`` per note so the import can be undone.

Conventions shared with the export (W5): ``x-openwebui-id`` is the note id,
``x-openwebui-page`` the page id of a further page (stored as ``<note>/<page>.md``),
``x-openwebui-folder`` the real folder path below the wiki root, and the body of a main
page ends with a block of links to its pages that starts with ``PAGES_MARKER``.
"""

from __future__ import annotations

import io
import logging
import posixpath
import re
import uuid
import zipfile
from dataclasses import dataclass, field
from typing import Literal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from open_webui.models.folders import Folder, FolderForm, Folders
from open_webui.models.notes import Note, NoteForm, NotePageOperation, Notes, NoteUpdateForm
from open_webui.models.tags import Tags
from open_webui.notes_graph import okf
from open_webui.notes_graph.okf import model as okf_model
from open_webui.notes_graph.okf.bundle import Bundle, Concept
from open_webui.notes_graph.okf.markdown import legacy_citations, links, parse_log
from open_webui.notes_graph.okf.paths import is_hidden
from open_webui.notes_graph.wiki.models import (
    WikiChangeForm,
    WikiConceptForm,
    WikiConceptModel,
    WikiForm,
    WikiJobForm,
    WikiLogForm,
    WikiModel,
    Wikis,
    WikiUpdateForm,
)
from open_webui.utils.access_control.folders import has_folder_access, has_folder_write_access
from open_webui.utils.access_control.notes import has_note_access

log = logging.getLogger(__name__)

MAX_ZIP_BYTES = 50 * 1024 * 1024
MAX_FILES = 5000
MAX_UNCOMPRESSED_BYTES = 200 * 1024 * 1024
MAX_FILE_BYTES = 20 * 1024 * 1024

ID_KEY = 'x-openwebui-id'
PAGE_KEY = 'x-openwebui-page'
FOLDER_KEY = 'x-openwebui-folder'
PAGES_MARKER = '<!-- x-openwebui-pages -->'
AGENTS_FILE = 'AGENTS.md'

# Frontmatter keys with a column of their own (or stored on the note); the rest goes to ``extra``.
KNOWN_KEYS = {
    'type',
    'title',
    'description',
    'status',
    'superseded_by',
    'resource',
    'stale_after',
    'generated',
    'verified',
    'sources',
    'usage_window',
    'tags',
}
OWN_KEYS = {ID_KEY, PAGE_KEY, FOLDER_KEY}

ConflictAction = Literal['update', 'skip', 'copy']
UntypedAction = Literal['note', 'skip']
CONFLICT_ACTIONS = ('update', 'skip', 'copy')


class OkfImportError(ValueError):
    """The upload cannot be imported at all (not a ZIP, too large, no access, ...)."""


# --------------------------------------------------------------------------- reading the ZIP


def read_zip(data: bytes) -> dict[str, bytes]:
    """Files of a ZIP as bundle-relative paths, with size limits against ZIP bombs.

    A ZIP whose files all sit in one top-level directory (as most tools pack a folder) is
    unwrapped, unless that directory is the only thing the bundle could be rooted at
    anyway. ``__MACOSX`` and other hidden entries are dropped later by ``Bundle``.
    """
    if len(data) > MAX_ZIP_BYTES:
        raise OkfImportError(f'ZIP is larger than {MAX_ZIP_BYTES // (1024 * 1024)} MB')
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as e:
        raise OkfImportError('Not a ZIP file') from e

    entries = [info for info in archive.infolist() if not info.is_dir()]
    entries = [info for info in entries if '__MACOSX' not in info.filename.replace('\\', '/').split('/')]
    if len(entries) > MAX_FILES:
        raise OkfImportError(f'ZIP has more than {MAX_FILES} files')
    if sum(info.file_size for info in entries) > MAX_UNCOMPRESSED_BYTES:
        raise OkfImportError('ZIP is too large when unpacked')

    files: dict[str, bytes] = {}
    for info in entries:
        if info.file_size > MAX_FILE_BYTES:
            raise OkfImportError(f'{info.filename} is too large')
        with archive.open(info) as handle:
            content = handle.read(MAX_FILE_BYTES + 1)
        if len(content) > MAX_FILE_BYTES:
            raise OkfImportError(f'{info.filename} is too large')
        name = posixpath.normpath(info.filename.replace('\\', '/')).lstrip('/')
        if name in ('', '.') or name == '..' or name.startswith('../'):
            continue
        files[name] = content

    tops = {name.split('/', 1)[0] for name in files}
    if len(tops) == 1 and all('/' in name for name in files):
        top = tops.pop()
        files = {name[len(top) + 1 :]: content for name, content in files.items()}
    return files


# --------------------------------------------------------------------------- the plan


@dataclass
class ImportOptions:
    folder_id: str
    on_conflict: ConflictAction = 'update'
    untyped: UntypedAction = 'note'
    # Per bundle path: the conflict action for that file, overriding ``on_conflict``.
    overrides: dict[str, ConflictAction] = field(default_factory=dict)
    wiki_name: str | None = None


@dataclass
class ImportItem:
    path: str  # bundle path of the file
    kind: str  # concept | page | note | asset | index | log | agents | ignored | invalid
    action: str = 'skip'  # create | update | copy | skip
    title: str | None = None
    folder: str = ''  # folder path below the target folder, '' for the target itself
    concept_path: str | None = None  # path in wiki_concept (concepts only)
    note_id: str | None = None  # note that is updated or skipped (conflicts), or the page's note
    page_id: str | None = None
    conflict: str | None = None  # id | path
    reason: str | None = None
    parent: str | None = None  # bundle path of the main page (pages only)

    def to_dict(self) -> dict:
        return {key: value for key, value in self.__dict__.items()}


@dataclass
class ImportPlan:
    folder_id: str
    wiki: WikiModel | None
    wiki_name: str
    # Folder path of the target folder below the wiki root ('' when it is the root).
    prefix: str
    items: list[ImportItem]
    issues: list[okf.Issue]
    metadata: dict
    okf_version: str | None
    legacy: bool

    def by_path(self) -> dict[str, ImportItem]:
        return {item.path: item for item in self.items}

    def summary(self) -> dict:
        counts: dict[str, int] = {'create': 0, 'update': 0, 'copy': 0, 'skip': 0, 'conflicts': 0}
        for item in self.items:
            if item.kind in ('concept', 'page', 'note'):
                counts[item.action] += 1
                counts['conflicts'] += bool(item.conflict)
        return counts

    def to_dict(self) -> dict:
        return {
            'folder_id': self.folder_id,
            'wiki': {'id': self.wiki.id, 'name': self.wiki.name} if self.wiki else None,
            'wiki_name': self.wiki_name,
            'new_wiki': self.wiki is None,
            'okf_version': self.okf_version,
            'legacy': self.legacy,
            'metadata': self.metadata,
            'summary': self.summary(),
            'items': [item.to_dict() for item in self.items],
            'issues': [issue.__dict__ for issue in self.issues],
            'conformant': not any(issue.severity == 'error' for issue in self.issues),
        }


def _str(value) -> str | None:
    return None if okf_model.is_absent(value) else str(value).strip() or None


def _folder_of(path: str, fm: dict | None) -> str:
    """Folder path for a file: ``x-openwebui-folder`` if given, else its directory."""
    declared = _str((fm or {}).get(FOLDER_KEY))
    if declared is not None:
        parts = [part.strip() for part in declared.replace('\\', '/').split('/')]
        if all(part and part not in ('.', '..') for part in parts):
            return '/'.join(parts)
    return posixpath.dirname(path)


def _untyped_title(path: str, body: str) -> str:
    match = re.search(r'^#\s+(.+?)\s*#*\s*$', body, re.M)
    if match:
        return match.group(1).strip()
    return posixpath.basename(path)[:-3].replace('-', ' ').replace('_', ' ')


def _join(*parts: str) -> str:
    return '/'.join(part for part in parts if part)


async def _folder_path(folder_id: str, stop_at: str, db: AsyncSession) -> str | None:
    """Folder names from ``stop_at`` (exclusive) down to ``folder_id``; None if not below it."""
    names: list[str] = []
    seen: set[str] = set()
    current = folder_id
    while current and current not in seen:
        if current == stop_at:
            return '/'.join(reversed(names))
        seen.add(current)
        folder = await Folders.get_folder_by_id(current, db=db)
        if folder is None:
            return None
        names.append(folder.name)
        current = folder.parent_id
    return None


async def _wiki_for_folder(folder_id: str, db: AsyncSession) -> tuple[WikiModel | None, str]:
    """The wiki the folder belongs to (its own or an ancestor's) and the folder's path in it."""
    seen: set[str] = set()
    current = folder_id
    while current and current not in seen:
        seen.add(current)
        wiki = await Wikis.get_wiki_by_root_folder_id(current, db=db)
        if wiki is not None:
            return wiki, await _folder_path(folder_id, current, db) or ''
        folder = await Folders.get_folder_by_id(current, db=db)
        current = folder.parent_id if folder else None
    return None, ''


async def _writable_note(note_id: str, user, db: AsyncSession):
    note = await Notes.get_note_by_id(note_id, db=db)
    if note is None:
        return None
    if user.role == 'admin' or note.user_id == user.id or await has_note_access(user.id, note, 'write', db):
        return note
    return None


async def plan_import(bundle: Bundle, user, options: ImportOptions, db: AsyncSession | None = None) -> ImportPlan:  # noqa: C901
    """Decides what an import does. Reads only; raises ``OkfImportError`` without write access."""
    folder = await Folders.get_folder_by_id(options.folder_id, db=db)
    if folder is None or not await has_folder_access(user.id, folder, 'write', db):
        raise OkfImportError('No write access to the target folder')
    if options.on_conflict not in CONFLICT_ACTIONS:
        raise OkfImportError(f'Unknown conflict action {options.on_conflict!r}')

    wiki, prefix = await _wiki_for_folder(options.folder_id, db)
    # Notes named by x-openwebui-id are only updated inside the target wiki (or the target
    # folder when it is no wiki yet): importing a bundle into another folder makes a copy
    # instead of rewriting the wiki it was exported from.
    scope_root = wiki.root_folder_id if wiki else folder.id
    async with _session(db) as session:
        from open_webui.notes_graph.wiki.access import descendant_folder_ids

        scope = {scope_root, *await descendant_folder_ids(scope_root, session)}
    metadata = bundle.metadata
    wiki_name = wiki.name if wiki else (options.wiki_name or _str(metadata.get('title')) or folder.name)

    items: list[ImportItem] = []
    concepts: dict[str, Concept] = {}
    for path in sorted(bundle.files):
        if is_hidden(path):
            items.append(ImportItem(path, 'ignored', reason='hidden'))
        elif path in bundle.decode_errors:
            items.append(ImportItem(path, 'invalid', reason='not UTF-8'))
        elif path in bundle.indexes:
            items.append(ImportItem(path, 'index', reason='generated from the wiki'))
        elif path in bundle.logs:
            items.append(ImportItem(path, 'log', reason='entries go to the wiki log'))
        elif path == AGENTS_FILE:
            items.append(ImportItem(path, 'agents', reason='wiki instructions'))
        elif path in bundle.concepts:
            concepts[path] = bundle.concepts[path]
        elif path in bundle.other_markdown:
            doc = bundle.documents[path]
            if doc.error:
                items.append(ImportItem(path, 'invalid', reason=doc.error))
            elif options.untyped == 'skip':
                items.append(ImportItem(path, 'note', reason='Markdown without "type"'))
            else:
                items.append(
                    ImportItem(
                        path,
                        'note',
                        action='create',
                        title=_untyped_title(path, doc.body),
                        folder=_folder_of(path, doc.data),
                    )
                )
        else:
            items.append(ImportItem(path, 'asset', reason='attachments are not imported yet'))

    # Main pages first, so the further pages of a note can find it.
    mains: dict[str, ImportItem] = {}  # x-openwebui-id -> main page item
    pages: list[tuple[str, Concept]] = []
    for path, concept in concepts.items():
        fm = concept.frontmatter
        if _str(fm.get(PAGE_KEY)) and _str(fm.get(ID_KEY)):
            pages.append((path, concept))
            continue
        item = ImportItem(
            path,
            'concept',
            title=concept.title,
            folder=_folder_of(path, fm),
            concept_path=_join(prefix, concept.id),
        )
        items.append(item)
        note_id = _str(fm.get(ID_KEY))
        if note_id:
            mains.setdefault(note_id, item)

    taken_ids: set[str] = set()
    for item in items:
        if item.kind == 'note' and item.action == 'create':
            # Plain Markdown has no concept path: it matches a note of the same title in its folder.
            existing = await _note_in_folder(options.folder_id, item.folder, item.title, user, taken_ids, db)
            if existing is not None:
                taken_ids.add(existing.id)
                item.conflict, item.note_id = 'path', existing.id
                item.action = options.overrides.get(item.path, options.on_conflict)
                if item.action not in CONFLICT_ACTIONS:
                    raise OkfImportError(f'Unknown conflict action {item.action!r} for {item.path}')
                if item.action == 'skip':
                    item.title = existing.title
            continue
        if item.kind != 'concept':
            continue
        note_id = _str(concepts[item.path].frontmatter.get(ID_KEY))
        existing = None
        if note_id and note_id not in taken_ids:
            existing = await _writable_note(note_id, user, db)
            if existing is not None and existing.folder_id not in scope:
                existing = None
            if existing is not None:
                item.conflict = 'id'
        if existing is None and wiki is not None:
            by_path = await Wikis.get_concept_by_path(wiki.id, item.concept_path, db=db)
            if by_path is not None and by_path.note_id not in taken_ids:
                existing = await _writable_note(by_path.note_id, user, db)
                if existing is not None:
                    item.conflict = 'path'
                else:
                    item.reason = 'the concept at this path belongs to a note you cannot edit'
        if existing is None:
            item.action = 'create'
            continue
        taken_ids.add(existing.id)
        item.note_id = existing.id
        item.action = options.overrides.get(item.path, options.on_conflict)
        if item.action not in CONFLICT_ACTIONS:
            raise OkfImportError(f'Unknown conflict action {item.action!r} for {item.path}')
        if item.action == 'skip':
            item.title = existing.title

    for path, concept in pages:
        fm = concept.frontmatter
        main = mains.get(_str(fm.get(ID_KEY)))
        page_title = concept.title
        if main is None:
            # The main page is not in the bundle: the page becomes a note of its own.
            items.append(
                ImportItem(
                    path,
                    'concept',
                    action='create',
                    title=page_title,
                    folder=_folder_of(path, fm),
                    concept_path=_join(prefix, concept.id),
                    reason='its note is not in the bundle',
                )
            )
            continue
        items.append(
            ImportItem(
                path,
                'page',
                action=main.action,
                title=page_title,
                folder=main.folder,
                note_id=main.note_id,
                page_id=_str(fm.get(PAGE_KEY)),
                parent=main.path,
            )
        )

    # A copy, or a new concept whose path another note holds, needs a free path.
    if wiki is not None:
        for item in items:
            if item.kind == 'concept' and item.action in ('create', 'copy'):
                item.concept_path = await _free_path(wiki.id, item.concept_path, items, db)

    items.sort(key=lambda item: item.path)
    return ImportPlan(
        folder_id=options.folder_id,
        wiki=wiki,
        wiki_name=wiki_name,
        prefix=prefix,
        items=items,
        issues=bundle.validate(),
        metadata=metadata,
        okf_version=bundle.okf_version,
        legacy=bundle.legacy,
    )


async def _note_in_folder(target_id: str, path: str, title: str, user, taken: set[str], db):
    """A note the user may edit with this title in the folder at ``path`` below the target."""
    folder_id = target_id
    async with _session(db) as session:
        for name in [part for part in path.split('/') if part]:
            stmt = select(Folder.id).where(Folder.parent_id == folder_id, func.lower(Folder.name) == name.lower())
            folder_id = (await session.execute(stmt)).scalars().first()
            if folder_id is None:
                return None
        stmt = select(Note.id).where(Note.folder_id == folder_id, Note.title == title)
        candidates = (await session.execute(stmt)).scalars().all()
    for note_id in candidates:
        if note_id not in taken:
            note = await _writable_note(note_id, user, db)
            if note is not None:
                return note
    return None


async def _free_path(wiki_id: str, path: str, items: list[ImportItem], db) -> str:
    claimed = {i.concept_path for i in items if i.kind == 'concept' and i.action == 'update'}
    candidate, n = path, 1
    while candidate in claimed or await Wikis.get_concept_by_path(wiki_id, candidate, db=db) is not None:
        n += 1
        candidate = f'{path}-{n}'
    return candidate


# --------------------------------------------------------------------------- body conversion

_WIKILINK_UNSAFE = re.compile(r'[\[\]|#\n]')


def strip_pages_block(body: str) -> str:
    index = body.find(PAGES_MARKER)
    return body if index == -1 else body[:index].rstrip() + '\n'


def wikilink(title: str, page: str | None, text: str) -> str | None:
    """``[[Title]]``, ``[[Title#Page]]`` or with ``|alias``; None if the title cannot be written."""
    if _WIKILINK_UNSAFE.search(title) or (page and _WIKILINK_UNSAFE.search(page)):
        return None
    target = f'{title}#{page}' if page else title
    shown = ' '.join(text.split())
    defaults = {title.casefold(), target.casefold()}
    if page:
        defaults.add(f'{title} \u203a {page}'.casefold())  # how the editor and the export show it
        defaults.add(f'{title} > {page}'.casefold())
    if not shown or shown.casefold() in defaults or ']' in shown or '\n' in shown:
        return f'[[{target}]]'
    return f'[[{target}|{shown}]]'


def convert_links(body: str, from_path: str, bundle: Bundle, targets: dict[str, tuple[str, str | None]]) -> str:
    """Turns Markdown links to imported notes into wikilinks; other links stay as they are.

    ``targets`` maps a bundle path to (note title, page title or None).
    """
    out: list[str] = []
    last = 0
    for link in links(body):
        resolved = bundle.resolve(link.target, from_path)
        if not resolved.in_bundle or resolved.is_dir or resolved.path not in targets:
            continue
        title, page = targets[resolved.path]
        replacement = wikilink(title, page, link.text)
        if replacement is None:
            continue
        out.append(body[last : link.start])
        out.append(replacement)
        last = link.end
    out.append(body[last:])
    return ''.join(out)


def concept_fields(concept: Concept, bundle: Bundle) -> WikiConceptForm:
    """OKF fields for ``wiki_concept``, with the v0.2/v0.1 fallbacks; unknown keys go to ``extra``."""
    fm = dict(concept.frontmatter)
    legacy = bundle.legacy

    generated = fm.get('generated')
    if legacy and okf_model.is_absent(generated) and not okf_model.is_absent(fm.get('timestamp')):
        generated = {'at': fm.pop('timestamp')}
    sources = fm.get('sources')
    if okf_model.is_absent(sources):
        sources = legacy_citations(concept.body) or None

    def path_value(key: str, value):
        """A path field resolved with the v0.2 root fallback, rewritten relative to the file."""
        if not isinstance(value, str) or not legacy:
            return value
        resolved = bundle.resolve(value, concept.path, path_field=True)
        plain = okf.resolve(value, concept.path)
        if resolved.in_bundle and plain.path != resolved.path:
            return okf.relative_link(concept.path, resolved.path, resolved.fragment)
        return value

    if isinstance(sources, list):
        sources = [
            {**s, 'resource': path_value('resource', s['resource'])} if isinstance(s, dict) and 'resource' in s else s
            for s in sources
        ]

    stale_after = None
    if not okf_model.is_absent(fm.get('stale_after')):
        try:
            stale_after = int(okf_model.parse_timestamp(fm['stale_after']).timestamp())
        except okf_model.TimestampError:
            stale_after = None

    extra = {key: value for key, value in fm.items() if key not in KNOWN_KEYS and key not in OWN_KEYS}
    if stale_after is None and not okf_model.is_absent(fm.get('stale_after')):
        extra['stale_after'] = fm['stale_after']  # malformed: keep it as it was

    return WikiConceptForm(
        type=_str(fm.get('type')),
        description=_str(fm.get('description')),
        status=_str(fm.get('status')),
        superseded_by=_str(path_value('superseded_by', fm.get('superseded_by'))),
        resource=_str(path_value('resource', fm.get('resource'))),
        stale_after=stale_after,
        generated=generated if not okf_model.is_absent(generated) else None,
        verified=fm.get('verified') if not okf_model.is_absent(fm.get('verified')) else None,
        sources=sources if not okf_model.is_absent(sources) else None,
        usage_window=fm.get('usage_window') if not okf_model.is_absent(fm.get('usage_window')) else None,
        extra=extra or None,
    )


# --------------------------------------------------------------------------- applying


@dataclass
class _Writer:
    user: object
    plan: ImportPlan
    bundle: Bundle
    db: AsyncSession | None
    wiki: WikiModel | None = None
    job_id: str | None = None
    folders: dict[str, str] = field(default_factory=dict)  # folder path below target -> folder id
    result: dict = field(default_factory=lambda: {'created': [], 'updated': [], 'skipped': [], 'failed': []})

    async def folder_id(self, path: str) -> str:
        """Finds or creates the folder at ``path`` below the target folder."""
        if not path:
            return self.plan.folder_id
        if path in self.folders:
            return self.folders[path]
        parent_path, _, name = path.rpartition('/')
        parent_id = await self.folder_id(parent_path)
        async with _session(self.db) as db:
            stmt = select(Folder).where(Folder.parent_id == parent_id, func.lower(Folder.name) == name.lower())
            existing = (await db.execute(stmt)).scalars().first()
        if existing is not None:
            folder_id = existing.id
        else:
            created = await Folders.insert_new_folder(self.user.id, FolderForm(name=name), parent_id, db=self.db)
            if created is None:
                raise OkfImportError(f'Could not create folder {path}')
            folder_id = created.id
        self.folders[path] = folder_id
        return folder_id


def _session(db):
    from open_webui.internal.db import get_async_db_context

    return get_async_db_context(db)


def _snapshot(note, concept: WikiConceptModel | None) -> dict:
    """The note in the format of ``agent.workspace.snapshot`` (what undo restores), plus all pages."""
    from open_webui.notes_graph.wiki.agent.workspace import _main_md, concept_snapshot

    data = note.data or {}
    return {
        'title': note.title,
        'md': _main_md(note),
        'folder_id': note.folder_id,
        'concept': concept_snapshot(concept),
        'pages': [
            {'id': page['id'], 'title': page.get('title'), 'md': (page.get('content') or {}).get('md') or ''}
            for page in data.get('pages') or []
        ],
    }


async def _set_page(note_id: str, page_id: str | None, title: str, md: str, db) -> None:
    """Writes one further page of a note, creating it when it does not exist."""
    note = await Notes.get_note_by_id(note_id, db=db)
    data = note.data or {}
    existing = next((p for p in data.get('pages') or [] if p['id'] == page_id), None)
    if existing is None:
        try:
            new_id = str(uuid.UUID(page_id)) if page_id else str(uuid.uuid4())
        except ValueError:
            new_id = str(uuid.uuid4())
        if any(p['id'] == new_id for p in data.get('pages') or []):
            new_id = str(uuid.uuid4())
        operation = NotePageOperation(
            action='create', new_id=new_id, title=title[:200] or 'Page', revision=data.get('pages_revision', 0)
        )
        await Notes.update_note_by_id(note_id, NoteUpdateForm(page_operation=operation), db=db)
        page_id = new_id
    elif (existing.get('title') or '') != title and title:
        operation = NotePageOperation(
            action='rename', page_id=page_id, title=title[:200], revision=data.get('pages_revision', 0)
        )
        await Notes.update_note_by_id(note_id, NoteUpdateForm(page_operation=operation), db=db)
    await Notes.update_note_by_id(
        note_id,
        NoteUpdateForm(data={'content': {'json': None, 'html': '', 'md': md}}, page_id=page_id),
        db=db,
    )


async def apply_import(
    bundle: Bundle, plan: ImportPlan, user, db: AsyncSession | None = None, filename: str | None = None
) -> dict:
    """Carries out a plan from ``plan_import`` (made for the same bundle and user)."""
    if not await has_folder_write_access(user.id, plan.folder_id, db=db):
        raise OkfImportError('No write access to the target folder')

    writer = _Writer(user, plan, bundle, db)
    wiki = plan.wiki
    if wiki is None:
        wiki = await Wikis.insert_new_wiki(user.id, WikiForm(root_folder_id=plan.folder_id, name=plan.wiki_name), db=db)
    writer.wiki = wiki

    job = await Wikis.insert_new_job(
        wiki.id, user.id, WikiJobForm(kind='import', input={'filename': filename, **plan.summary()}), db=db
    )
    await Wikis.start_job(job.id, db=db)
    writer.job_id = job.id

    try:
        await _apply_notes(writer)
        await _apply_wiki_files(writer)
    except Exception as e:
        log.exception(f'OKF import into wiki {wiki.id} failed: {e}')
        await Wikis.finish_job(job.id, 'failed', result={**writer.result, 'error': str(e)}, db=db)
        raise

    result = {**writer.result, 'wiki_id': wiki.id, 'job_id': job.id}
    await Wikis.finish_job(job.id, 'succeeded', result=result, db=db)
    return result


async def _apply_notes(w: _Writer) -> None:  # noqa: C901
    plan, bundle, db, user = w.plan, w.bundle, w.db, w.user

    # Link targets: every file that is (or stays) a note after the import.
    targets: dict[str, tuple[str, str | None]] = {}
    for item in plan.items:
        if item.kind in ('concept', 'note') and (item.action != 'skip' or item.note_id):
            targets[item.path] = (item.title, None)
    for item in plan.items:
        if item.kind == 'page' and item.parent in targets:
            targets[item.path] = (targets[item.parent][0], item.title)

    def body_of(path: str) -> str:
        doc = bundle.documents[path]
        return convert_links(strip_pages_block(doc.body).lstrip('\n'), path, bundle, targets)

    note_ids: dict[str, str] = {}  # main page path -> note id
    for item in plan.items:
        if item.kind not in ('concept', 'note'):
            continue
        if item.action == 'skip':
            if item.note_id:
                note_ids[item.path] = item.note_id
            w.result['skipped'].append(item.path)
            continue
        try:
            folder_id = await w.folder_id(item.folder)
            md = body_of(item.path)
            concept = bundle.concepts.get(item.path)
            tags = okf_model.tags(concept.frontmatter) if concept else []

            if item.action == 'update':
                note = await Notes.get_note_by_id(item.note_id, db=db)
                before = _snapshot(note, await Wikis.get_concept_by_note_id(note.id, db=db))
                await Notes.update_note_by_id(
                    note.id,
                    NoteUpdateForm(
                        title=item.title, data={'content': {'json': None, 'html': '', 'md': md}}, page_id='main'
                    ),
                    db=db,
                )
                note_id, owner_id, action = note.id, note.user_id, 'update'
            else:
                before = None
                note = await Notes.insert_new_note(
                    user.id,
                    NoteForm(
                        title=item.title,
                        data={'content': {'json': None, 'html': '', 'md': md}},
                        folder_id=folder_id,
                        access_grants=[],
                    ),
                    db=db,
                )
                note_id, owner_id, action = note.id, user.id, 'create'
            note_ids[item.path] = note_id

            if tags or (concept is not None and action == 'update'):
                await Tags.set_resource_tags('note', note_id, tags, owner_id, db=db)
            if concept is not None:
                form = concept_fields(concept, bundle)
                form.path = item.concept_path
                await Wikis.upsert_concept(w.wiki.id, note_id, form, db=db)

            w.result['created' if action == 'create' else 'updated'].append(item.path)
            w.result.setdefault('notes', {})[item.path] = note_id
            # Pages follow right after, so the change snapshot includes them.
            for page in (i for i in plan.items if i.kind == 'page' and i.parent == item.path):
                await _set_page(note_id, page.page_id, page.title, body_of(page.path), db)
                w.result['created' if action == 'create' else 'updated'].append(page.path)

            after_note = await Notes.get_note_by_id(note_id, db=db)
            await Wikis.insert_new_change(
                w.wiki.id,
                WikiChangeForm(
                    job_id=w.job_id,
                    note_id=note_id,
                    action=action,
                    before=before,
                    after=_snapshot(after_note, await Wikis.get_concept_by_note_id(note_id, db=db)),
                    actor=f'human:{user.id}',
                ),
                db=db,
            )
        except OkfImportError:
            raise
        except Exception as e:
            log.exception(f'Could not import {item.path}: {e}')
            if db is not None:
                await db.rollback()
            w.result['failed'].append({'path': item.path, 'error': str(e)})

    for item in plan.items:
        if item.kind == 'page' and item.action == 'skip':
            w.result['skipped'].append(item.path)


async def _apply_wiki_files(w: _Writer) -> None:  # noqa: C901
    plan, bundle, db = w.plan, w.bundle, w.db

    # Root index.md: title is the wiki name, description and license have keys of their own,
    # okf_version is written by the export; the rest is kept for the next export.
    config: dict = {}
    metadata = dict(plan.metadata)
    metadata.pop('okf_version', None)
    metadata.pop('title', None)
    for key in ('description', 'license'):
        value = metadata.pop(key, None)
        if not okf_model.is_absent(value):
            config[key] = value
    if metadata:
        config['okf_bundle'] = {**((w.wiki.config or {}).get('okf_bundle') or {}), **metadata}
    agents = bundle.files.get(AGENTS_FILE)
    if agents is not None:
        try:
            config['instructions'] = agents.decode('utf-8')
        except UnicodeDecodeError:
            pass
    if config:
        w.wiki = await Wikis.update_wiki_by_id(w.wiki.id, WikiUpdateForm(config=config), db=db) or w.wiki

    existing = {
        (entry.folder_id, entry.date, entry.kind, entry.text)
        for entry in await Wikis.get_log_by_wiki_id(w.wiki.id, limit=100_000, db=db)
    }
    added = 0
    for path in bundle.logs:
        directory = posixpath.dirname(path)
        folder_id = await w.folder_id(directory)
        days, _ = parse_log(bundle.files[path].decode('utf-8', errors='replace'))
        for day in reversed(days):  # oldest first, so entries keep their order
            for entry in day.entries:
                kind = entry.kind or 'Note'
                key = (folder_id, day.date.isoformat(), kind, entry.text)
                if key in existing:
                    continue
                existing.add(key)
                await Wikis.insert_new_log_entry(
                    w.wiki.id,
                    WikiLogForm(folder_id=folder_id, date=day.date.isoformat(), kind=kind, text=entry.text),
                    db=db,
                )
                added += 1
    w.result['log_entries'] = added

    summary = plan.summary()
    await Wikis.insert_new_log_entry(
        w.wiki.id,
        WikiLogForm(
            folder_id=plan.folder_id,
            kind='Import',
            text=(
                f'Imported OKF bundle: {summary["create"]} created, {summary["update"]} updated, '
                f'{summary["copy"]} copied, {summary["skip"]} skipped.'
            ),
            note_ids=list((w.result.get('notes') or {}).values()) or None,
            actor=f'human:{w.user.id}',
        ),
        db=db,
    )


async def import_zip(data: bytes, user, options: ImportOptions, db=None, filename: str | None = None) -> dict:
    bundle = Bundle.from_files(read_zip(data))
    plan = await plan_import(bundle, user, options, db=db)
    return {'plan': plan.to_dict(), 'result': await apply_import(bundle, plan, user, db=db, filename=filename)}


__all__ = [
    'ImportItem',
    'ImportOptions',
    'ImportPlan',
    'OkfImportError',
    'apply_import',
    'concept_fields',
    'convert_links',
    'import_zip',
    'plan_import',
    'read_zip',
    'strip_pages_block',
    'wikilink',
]
