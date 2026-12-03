"""Export of a wiki as an OKF v0.3 bundle in a ZIP file (fork:notes-graph).

``build_bundle`` is pure: it turns notes already loaded and filtered into the files of
a bundle. ``export_wiki`` loads what the viewer may read and calls it. Conventions,
which the import (``notes_graph.wiki.import_``) reads back:

- One concept per note. Its path is ``wiki_concept.path`` (stable across moves and
  renames), else the slugs of its folders and title. Further pages of a note are
  concepts at ``<note path>/<page slug>.md`` with ``x-openwebui-page: <page id>``.
- Every concept carries ``x-openwebui-id`` (the note id) and, below the wiki root,
  ``x-openwebui-folder`` with the real folder names (``A/B``), because directory names
  are slugs and need not match the folder.
- The main page links its further pages in a block that starts at the line
  ``<!-- x-openwebui-pages -->`` and runs to the end of the file.
- ``[[Wikilinks]]`` to exported notes become relative Markdown links; the link text
  is the alias, else the title, for pages ``Title › Page``. Links to notes the viewer
  may not read (or that are not exported) become plain text. Links whose target does
  not exist stay literal ``[[...]]`` text.
- ``index.md`` in every directory (frontmatter only at the root), ``log.md`` at the
  root from ``wiki_log``, ``AGENTS.md`` at the root from the wiki instructions.
"""

from __future__ import annotations

import datetime as dt
import io
import posixpath
import re
import zipfile
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote

from open_webui.notes_graph import okf
from open_webui.notes_graph.okf.bundle import ERROR, Issue
from open_webui.notes_graph.okf.frontmatter import Document, dump_value
from open_webui.notes_graph.okf.markdown import IndexEntry, IndexSection, LogDay, LogEntry, render_index, render_log
from open_webui.notes_graph.okf.paths import is_hidden, relative_link, slugify
from open_webui.notes_graph.parser import (
    FENCED_CODE_PATTERN,
    INLINE_CODE_PATTERN,
    WIKILINK_PATTERN,
    normalize_title,
)
from open_webui.notes_graph.wiki.models import WikiConceptModel, WikiLogModel, WikiModel

__all__ = [
    'DEFAULT_TYPE',
    'ExportError',
    'ExportNote',
    'ExportOptions',
    'ExportResult',
    'PAGES_MARKER',
    'build_bundle',
    'convert_wikilinks',
    'export_options',
    'export_wiki',
    'zip_files',
]

DEFAULT_TYPE = 'Concept'
PAGES_MARKER = '<!-- x-openwebui-pages -->'
PAGE_SEPARATOR = ' › '
ID_KEY = 'x-openwebui-id'
PAGE_KEY = 'x-openwebui-page'
FOLDER_KEY = 'x-openwebui-folder'
# Fixed timestamp of every ZIP entry, so the same wiki always gives the same bytes.
ZIP_DATE = (2000, 1, 1, 0, 0, 0)

# Concept fields in the order they are written; the rest of ``extra`` follows.
_CONCEPT_FIELDS = (
    'type',
    'title',
    'description',
    'tags',
    'status',
    'superseded_by',
    'resource',
    'generated',
    'verified',
    'stale_after',
    'sources',
    'usage_window',
)


class ExportError(Exception):
    """The generated bundle is not conformant; ``issues`` holds the errors."""

    def __init__(self, issues: list[Issue]):
        self.issues = issues
        super().__init__('; '.join(f'{i.path}: {i.message}' for i in issues[:5]))


@dataclass
class ExportOptions:
    include_drafts: bool = True
    include_deprecated: bool = True
    link_style: str = 'relative'  # relative | root


def export_options(config: dict | None) -> ExportOptions:
    """Options from ``wiki.config['export']``; missing values take the defaults."""
    raw = (config or {}).get('export') or {}
    defaults = ExportOptions()
    style = raw.get('link_style', defaults.link_style)
    return ExportOptions(
        include_drafts=bool(raw.get('include_drafts', defaults.include_drafts)),
        include_deprecated=bool(raw.get('include_deprecated', defaults.include_deprecated)),
        link_style=style if style in ('relative', 'root') else defaults.link_style,
    )


@dataclass
class ExportNote:
    id: str
    title: str
    # Folder names from the wiki root down to the note's folder; empty at the root.
    folders: list[str] = field(default_factory=list)
    # Normalized pages: dicts with id, title and content ({md, ...}), main first.
    pages: list[dict] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    concept: WikiConceptModel | None = None
    # Resolved wikilinks: page id -> (target key, page key) -> (note id, page id or None).
    links: dict[str, dict[tuple[str, str], tuple[str, str | None]]] = field(default_factory=dict)


@dataclass
class ExportResult:
    files: dict[str, str]
    issues: list[Issue]
    notes: int


# --------------------------------------------------------------------------- wikilinks


def _code_spans(text: str) -> list[tuple[int, int]]:
    spans = [m.span() for m in FENCED_CODE_PATTERN.finditer(text)]

    def inside(pos: int) -> bool:
        return any(start <= pos < end for start, end in spans)

    spans += [m.span() for m in INLINE_CODE_PATTERN.finditer(text) if not inside(m.start())]
    return sorted(spans)


def _escape_link_text(text: str) -> str:
    return re.sub(r'([\[\]\\])', r'\\\1', text)


def convert_wikilinks(md: str, resolve: Callable[[str, str | None, str | None], tuple[str, str | None]]) -> str:
    """Replaces ``[[Title#Page|Alias]]`` outside code by what ``resolve`` returns.

    ``resolve(title, page_title, alias)`` gives ``('link', href)``, ``('text', None)``
    for plain text or ``('keep', None)`` to leave the wikilink as it is.
    """
    if not md or '[[' not in md:
        return md or ''
    spans = _code_spans(md)
    out: list[str] = []
    pos = 0
    for start, end in spans + [(len(md), len(md))]:
        out.append(_convert_segment(md[pos:start], resolve))
        out.append(md[start:end])
        pos = end
    return ''.join(out)


def _display(title: str, page_title: str | None, alias: str | None) -> str:
    if alias:
        return alias
    return f'{title}{PAGE_SEPARATOR}{page_title}' if page_title else title


def _convert_segment(text: str, resolve) -> str:
    def replace(match: re.Match) -> str:
        title = match[1].strip()
        page_title = (match[2] or '').strip() or None
        alias = (match[3] or '').strip() or None
        kind, href = resolve(title, page_title, alias)
        if kind == 'keep':
            return match[0]
        display = _display(title, page_title, alias)
        if kind == 'text':
            return display
        return f'[{_escape_link_text(display)}]({href})'

    return WIKILINK_PATTERN.sub(replace, text)


# --------------------------------------------------------------------------- paths


def _clean_concept_path(path: str | None) -> str | None:
    """A usable bundle path (without ``.md``) from ``wiki_concept.path``, or None."""
    if not path:
        return None
    path = path.replace('\\', '/').strip().strip('/')
    if path.endswith('.md'):
        path = path[:-3]
    parts = [p for p in path.split('/') if p]
    if not parts or any(p in ('.', '..') for p in parts) or is_hidden('/'.join(parts)):
        return None
    if parts[-1] in ('index', 'log', 'AGENTS'):
        parts[-1] += '-1'
    return '/'.join(parts)


class _Paths:
    def __init__(self):
        self.taken: set[str] = {'index.md', 'log.md', 'AGENTS.md'}

    def claim(self, stem: str) -> str:
        candidate, n = f'{stem}.md', 2
        while candidate in self.taken:
            candidate = f'{stem}-{n}.md'
            n += 1
        self.taken.add(candidate)
        return candidate


# --------------------------------------------------------------------------- frontmatter


def _stale_after(value: int | None) -> str | None:
    return okf.format_timestamp(value) if value else None


def _frontmatter(note: ExportNote, title: str, href_for_path: Callable[[str], str | None]) -> dict:
    concept = note.concept
    data: dict[str, Any] = {}
    if concept is not None:
        values = {
            'type': concept.type or DEFAULT_TYPE,
            'title': title,
            'description': concept.description,
            'tags': note.tags or None,
            'status': concept.status,
            'superseded_by': href_for_path(concept.superseded_by) if concept.superseded_by else None,
            'resource': concept.resource,
            'generated': concept.generated,
            'verified': concept.verified,
            'stale_after': _stale_after(concept.stale_after),
            'sources': concept.sources,
            'usage_window': concept.usage_window,
        }
    else:
        values = {'type': DEFAULT_TYPE, 'title': title, 'tags': note.tags or None}
    for key in _CONCEPT_FIELDS:
        if values.get(key) not in (None, '', [], {}):
            data[key] = values[key]
    for key, value in ((concept.extra if concept else None) or {}).items():
        if key not in data and not str(key).startswith('x-openwebui-') and value is not None:
            data[key] = value
    return data


# --------------------------------------------------------------------------- bundle


def build_bundle(  # noqa: C901
    wiki: WikiModel,
    notes: list[ExportNote],
    log: list[WikiLogModel] | None = None,
    options: ExportOptions | None = None,
) -> ExportResult:
    """The files of the bundle for notes the viewer may read. Raises ``ExportError`` if not conformant."""
    options = options or export_options(wiki.config)
    config = wiki.config or {}

    exported: list[ExportNote] = []
    for note in notes:
        status = note.concept.status if note.concept else None
        if status == 'draft' and not options.include_drafts:
            continue
        if status == 'deprecated' and not options.include_deprecated:
            continue
        exported.append(note)

    # Main paths first (concept paths before derived ones, so stored paths win), then pages.
    paths = _Paths()
    main_path: dict[str, str] = {}
    page_path: dict[tuple[str, str], str] = {}

    def derived(note: ExportNote) -> str:
        return '/'.join([slugify(f, fallback='folder') for f in note.folders] + [slugify(note.title, fallback='note')])

    ordered = sorted(
        exported,
        key=lambda n: (_clean_concept_path(n.concept.path if n.concept else None) is None, n.folders, n.title, n.id),
    )
    for note in ordered:
        stem = _clean_concept_path(note.concept.path if note.concept else None) or derived(note)
        main_path[note.id] = paths.claim(stem)
    for note in ordered:
        base = main_path[note.id][:-3]
        for page in note.pages[1:]:
            page_path[(note.id, page['id'])] = paths.claim(
                f'{base}/{slugify(page.get("title") or "", fallback="page")}'
            )

    by_id = {note.id: note for note in exported}
    by_title: dict[str, ExportNote] = {}
    for note in sorted(exported, key=lambda n: n.id):
        by_title.setdefault(normalize_title(note.title), note)

    def href(from_file: str, to_file: str) -> str:
        if options.link_style == 'root':
            return '/' + quote(to_file, safe='/-._~')
        return relative_link(from_file, to_file)

    def target_file(note: ExportNote, page_id: str | None, page_title: str | None) -> str:
        if page_id and (note.id, page_id) in page_path:
            return page_path[(note.id, page_id)]
        if page_title:
            key = normalize_title(page_title)
            for page in note.pages[1:]:
                if normalize_title(page.get('title') or '') == key:
                    return page_path[(note.id, page['id'])]
        return main_path[note.id]

    def resolver(note: ExportNote, page_id: str, from_file: str):
        index = note.links.get(page_id, {})

        def resolve(title: str, page_title: str | None, alias: str | None):
            entry = index.get((normalize_title(title), normalize_title(page_title or '')))
            if entry is None and page_title:
                entry = index.get((normalize_title(title), ''))
            if entry is not None:
                target_id, target_page = entry
                target = by_id.get(target_id)
                if target is None:
                    return 'text', None  # exists, but not readable or not in this export
                return 'link', href(from_file, target_file(target, target_page, page_title))
            target = by_title.get(normalize_title(title))
            if target is not None:
                return 'link', href(from_file, target_file(target, None, page_title))
            return 'keep', None

        return resolve

    def path_href(from_file: str):
        def convert(value: str) -> str | None:
            target = by_id.get(value)
            if target is None:
                for note in exported:
                    concept_path = _clean_concept_path(note.concept.path if note.concept else None)
                    if concept_path and concept_path == _clean_concept_path(value):
                        target = note
                        break
            return href(from_file, main_path[target.id]) if target is not None else value

        return convert

    files: dict[str, str] = {}
    entries: dict[str, list[tuple[str, IndexEntry]]] = {}  # directory -> entries
    dir_names: dict[str, str] = {}

    def add_entry(file: str, title: str, description: str | None) -> None:
        directory = posixpath.dirname(file)
        entries.setdefault(directory, []).append(
            (title.casefold(), IndexEntry(title, href(posixpath.join(directory, 'index.md'), file), description))
        )

    for note in ordered:
        file = main_path[note.id]
        main = note.pages[0] if note.pages else {'id': 'main', 'content': {}}
        data = _frontmatter(note, note.title, path_href(file))
        data[ID_KEY] = note.id
        if note.folders:
            data[FOLDER_KEY] = '/'.join(note.folders)
        body = convert_wikilinks(_page_md(main), resolver(note, main.get('id', 'main'), file))
        subpages = [(page, page_path[(note.id, page['id'])]) for page in note.pages[1:]]
        if subpages:
            lines = [PAGES_MARKER, '']
            for page, sub_file in subpages:
                text = _escape_link_text(f'{note.title}{PAGE_SEPARATOR}{page.get("title") or ""}')
                lines.append(f'* [{text}]({href(file, sub_file)})')
            body = body.rstrip('\n') + ('\n\n' if body.strip() else '') + '\n'.join(lines) + '\n'
        files[file] = _document(data, body)
        add_entry(file, note.title, data.get('description'))

        # Directories that match the slugs of the note's folders get the real folder names.
        parts = posixpath.dirname(file).split('/') if posixpath.dirname(file) else []
        for i, name in enumerate(note.folders[: len(parts)]):
            if parts[i] != slugify(name, fallback='folder'):
                break
            dir_names.setdefault('/'.join(parts[: i + 1]), name)

        if subpages:
            dir_names.setdefault(file[:-3], note.title)
        for page, sub_file in subpages:
            page_title = page.get('title') or ''
            sub = {
                'type': data.get('type', DEFAULT_TYPE),
                'title': page_title,
                ID_KEY: note.id,
                PAGE_KEY: page['id'],
            }
            if note.folders:
                sub[FOLDER_KEY] = '/'.join(note.folders)
            sub_body = convert_wikilinks(_page_md(page), resolver(note, page['id'], sub_file))
            files[sub_file] = _document(sub, sub_body)
            add_entry(sub_file, page_title or note.title, None)

    # index.md in every directory on the way to a concept.
    directories = {''}
    for file in list(files):
        parts = file.split('/')[:-1]
        for i in range(len(parts)):
            directories.add('/'.join(parts[: i + 1]))
    root_fm = _root_frontmatter(wiki, config)
    for directory in sorted(directories):
        index_file = posixpath.join(directory, 'index.md') if directory else 'index.md'
        heading = wiki.name if not directory else dir_names.get(directory, directory.rsplit('/', 1)[-1])
        sections = [
            IndexSection(heading, [entry for _, entry in sorted(entries.get(directory, []), key=lambda e: e[0])])
        ]
        children = sorted(d for d in directories if d and posixpath.dirname(d) == directory)
        if children:
            sections.append(
                IndexSection(
                    'Folders',
                    [
                        IndexEntry(
                            dir_names.get(child, child.rsplit('/', 1)[-1]), href(index_file, f'{child}/index.md')
                        )
                        for child in children
                    ],
                )
            )
        text = render_index(sections, root_fm if not directory else None)
        if not text.strip():
            text = f'# {heading}\n'
        elif not directory and not any(s.entries for s in sections):
            text += f'# {heading}\n'
        files[index_file] = text

    log_text = _render_log(log or [], by_id, main_path, href)
    if log_text:
        files['log.md'] = log_text

    instructions = config.get('instructions')
    if isinstance(instructions, str) and instructions.strip():
        files['AGENTS.md'] = instructions if instructions.endswith('\n') else instructions + '\n'

    bundle = okf.Bundle.from_files(files)
    issues = bundle.validate()
    errors = [issue for issue in issues if issue.severity == ERROR]
    if errors:
        raise ExportError(errors)
    return ExportResult(files=files, issues=issues, notes=len(exported))


def _page_md(page: dict) -> str:
    content = page.get('content') or {}
    md = content.get('md') if isinstance(content, dict) else None
    return md if isinstance(md, str) else ''


def _document(data: dict, body: str) -> str:
    body = body.lstrip('\n')
    return Document(data, '\n' + body if body else '').dumps()


def _root_frontmatter(wiki: WikiModel, config: dict) -> str:
    data: dict[str, Any] = {}
    bundle_meta = config.get('okf_bundle')
    if isinstance(bundle_meta, dict):
        data.update({k: v for k, v in bundle_meta.items() if v is not None})
    data['okf_version'] = okf.OKF_VERSION
    data['title'] = wiki.name
    for key in ('description', 'license'):
        value = config.get(key)
        if isinstance(value, str) and value.strip():
            data[key] = value.strip()
        elif key in data and not data[key]:
            data.pop(key)
    ordered = {k: data[k] for k in ('okf_version', 'title', 'description', 'license') if k in data}
    ordered.update({k: v for k, v in data.items() if k not in ordered})
    return ''.join(dump_value(k, v) for k, v in ordered.items())


def _render_log(log: list[WikiLogModel], by_id: dict, main_path: dict, href) -> str | None:
    days: dict[str, list[LogEntry]] = {}
    for row in log:
        note_ids = row.note_ids or []
        # An entry about a note the viewer cannot read is left out entirely.
        if any(note_id not in by_id for note_id in note_ids):
            continue
        text = row.text.replace('\n', ' ').strip()
        links = [f'[{_escape_link_text(by_id[n].title)}]({href("log.md", main_path[n])})' for n in note_ids]
        if links:
            text = f'{text} ({", ".join(links)})'
        kind = (row.kind or '').strip()
        days.setdefault(row.date, []).append(LogEntry(text, kind[:1].upper() + kind[1:] if kind else None))
    if not days:
        return None
    return render_log([LogDay(dt.date.fromisoformat(day), items) for day, items in days.items()])


def zip_files(files: dict[str, str]) -> bytes:
    """The bundle as ZIP bytes; entries sorted, with a fixed date, so equal bundles give equal bytes."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(files):
            info = zipfile.ZipInfo(path, date_time=ZIP_DATE)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            archive.writestr(info, files[path].encode('utf-8'))
    return buffer.getvalue()


# --------------------------------------------------------------------------- loading


async def export_wiki(wiki: WikiModel, viewer_id: str, db) -> ExportResult:
    """Loads the wiki's notes the viewer may read and builds the bundle."""
    from sqlalchemy import select

    from open_webui.models.folders import Folder
    from open_webui.models.notes import Note, normalize_pages
    from open_webui.models.tags import Tags
    from open_webui.notes_graph.models import NoteLink
    from open_webui.notes_graph.service import get_group_ids, readable_by
    from open_webui.notes_graph.wiki.models import Wikis

    # Folder subtree of the wiki root (loops end at the first repeat).
    folders: dict[str, tuple[str | None, str]] = {}
    frontier = [wiki.root_folder_id]
    root = (await db.execute(select(Folder.id, Folder.name).where(Folder.id == wiki.root_folder_id))).first()
    if root is None:
        return build_bundle(wiki, [], [], export_options(wiki.config))
    folders[root.id] = (None, root.name)
    while frontier:
        rows = (
            await db.execute(select(Folder.id, Folder.parent_id, Folder.name).where(Folder.parent_id.in_(frontier)))
        ).all()
        frontier = [row.id for row in rows if row.id not in folders]
        for row in rows:
            folders.setdefault(row.id, (row.parent_id, row.name or ''))

    def folder_names(folder_id: str) -> list[str]:
        names: list[str] = []
        seen: set[str] = set()
        while folder_id and folder_id != wiki.root_folder_id and folder_id not in seen:
            seen.add(folder_id)
            parent, name = folders[folder_id]
            names.append(name)
            folder_id = parent
        return list(reversed(names))

    group_ids = await get_group_ids(viewer_id, db)
    rows = (
        (await db.execute(readable_by(select(Note).where(Note.folder_id.in_(list(folders))), viewer_id, group_ids, db)))
        .scalars()
        .all()
    )
    note_ids = [row.id for row in rows]
    concepts = {c.note_id: c for c in await Wikis.get_concepts_by_wiki_id(wiki.id, db=db)}
    tags = await Tags.get_tags_by_resources('note', note_ids, db=db) if note_ids else {}

    link_rows = []
    for start in range(0, len(note_ids), 500):
        link_rows += (
            (await db.execute(select(NoteLink).where(NoteLink.source_note_id.in_(note_ids[start : start + 500]))))
            .scalars()
            .all()
        )
    links: dict[str, dict[str, dict]] = {}
    for link in link_rows:
        if not link.target_note_id:
            continue
        page_key = normalize_title(link.target_page_title or '')
        targets = links.setdefault(link.source_note_id, {}).setdefault(link.source_page_id or 'main', {})
        targets[(link.target_key, page_key)] = (link.target_note_id, link.target_page_id)
        if link.target_page_id and page_key:
            targets.setdefault((link.target_key, ''), (link.target_note_id, None))

    notes = [
        ExportNote(
            id=row.id,
            title=row.title or 'Untitled',
            folders=folder_names(row.folder_id),
            pages=normalize_pages(row.data, row.title)['pages'],
            tags=[t['name'] for t in tags.get(row.id, [])],
            concept=concepts.get(row.id),
            links=links.get(row.id, {}),
        )
        for row in rows
    ]
    log = await Wikis.get_log_by_wiki_id(wiki.id, limit=100_000, db=db)
    return build_bundle(wiki, notes, log, export_options(wiki.config))
