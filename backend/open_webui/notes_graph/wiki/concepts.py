"""OKF properties of a single wiki note, as the note editor shows and edits them (fork:notes-graph).

A note belongs to a wiki when its folder is the wiki's root folder or lies below it. Only
such notes have properties; for every other note the editor shows nothing. The concept row
(``wiki_concept``) is created lazily on the first write, so notes that were moved into a
wiki folder by hand get one as soon as someone edits them or their properties.

Trust and staleness are not stored: they are derived with ``okf.model`` from the stored
``generated``, ``verified`` and ``stale_after`` values, so they always follow the spec.
"""

from __future__ import annotations

import datetime as dt
import logging
from typing import Any

from pydantic import BaseModel, field_validator
from sqlalchemy.exc import IntegrityError

from open_webui.models.folders import Folders
from open_webui.models.notes import NoteModel
from open_webui.notes_graph.okf import model as okf
from open_webui.notes_graph.okf import paths as okf_paths
from open_webui.notes_graph.wiki import access
from open_webui.notes_graph.wiki.models import (
    WikiChangeForm,
    WikiConceptForm,
    WikiConceptModel,
    WikiModel,
    Wikis,
)
from open_webui.notes_graph.wiki.settings import effective_config

log = logging.getLogger(__name__)

MAX_FOLDER_DEPTH = 64
# Fields the property bar may change; everything else is managed by the wiki itself.
EDITABLE_FIELDS = ('type', 'description', 'status', 'stale_after', 'sources')


class ConceptPropertiesForm(BaseModel):
    """Changes from the property bar. Only fields that were sent are changed; null clears one."""

    type: str | None = None
    description: str | None = None
    status: str | None = None
    # Epoch seconds, like the column.
    stale_after: int | None = None
    sources: list[dict] | None = None

    @field_validator('type', 'description', 'status')
    @classmethod
    def _strip(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        return value or None

    @field_validator('sources')
    @classmethod
    def _check_sources(cls, value: list[dict] | None) -> list[dict] | None:
        if value is None:
            return None
        cleaned = []
        for entry in value:
            resource = str(entry.get('resource') or '').strip()
            if not resource:
                continue  # §5.1: a source needs a resource
            item = {'resource': resource}
            for key in ('title', 'accessed'):
                text = str(entry.get(key) or '').strip()
                if text:
                    item[key] = text
            cleaned.append(item)
        return cleaned or None


# --------------------------------------------------------------------------- wiki lookup


async def find_wiki_for_folder(folder_id: str | None, db=None) -> tuple[WikiModel, list[str]] | None:
    """The wiki whose root folder is ``folder_id`` or one of its ancestors.

    Returns the wiki and the folder names from below the root down to ``folder_id``
    (empty when the folder is the root itself), or None. The wiki lookup itself is
    ``access.get_wiki_for_folder``, shared with the wiki API.
    """
    folder = await Folders.get_folder_by_id(folder_id, db=db) if folder_id else None
    if folder is None:
        return None
    wiki = await access.get_wiki_for_folder(folder, db)
    if wiki is None:
        return None
    names: list[str] = []
    seen: set[str] = set()
    current = folder
    while current is not None and current.id != wiki.root_folder_id and current.id not in seen:
        if len(seen) >= MAX_FOLDER_DEPTH:
            return None
        seen.add(current.id)
        names.append(current.name)
        current = await Folders.get_folder_by_id(current.parent_id, db=db) if current.parent_id else None
    return wiki, list(reversed(names))


async def find_wiki_for_note(note: NoteModel, db=None) -> tuple[WikiModel, list[str]] | None:
    return await find_wiki_for_folder(note.folder_id, db=db)


async def _free_path(wiki_id: str, base: str, note_id: str, db=None) -> str:
    path = base
    for n in range(2, 1000):
        taken = await Wikis.get_concept_by_path(wiki_id, path, db=db)
        if taken is None or taken.note_id == note_id:
            return path
        path = f'{base}-{n}'
    raise ValueError(f'No free concept path for {base}')


async def default_path(wiki_id: str, note: NoteModel, folder_names: list[str], db=None) -> str:
    """``ordner/unterordner/titel`` from the folders below the wiki root and the title."""
    parts = [okf_paths.slugify(name, fallback='folder') for name in folder_names]
    parts.append(okf_paths.slugify(note.title or '', fallback='concept'))
    return await _free_path(wiki_id, '/'.join(parts), note.id, db=db)


# --------------------------------------------------------------------------- derived values


def to_frontmatter(concept: WikiConceptModel | None) -> dict:
    """The concept as an OKF frontmatter mapping, for the ``okf.model`` readers."""
    if concept is None:
        return {}
    fm: dict[str, Any] = {}
    for key in ('type', 'description', 'status', 'superseded_by', 'resource', 'generated', 'verified', 'sources'):
        value = getattr(concept, key)
        if not okf.is_absent(value):
            fm[key] = value
    if concept.stale_after is not None:
        fm['stale_after'] = okf.format_timestamp(concept.stale_after)
    return fm


def describe(
    wiki: WikiModel | None,
    concept: WikiConceptModel | None,
    can_write: bool,
    now: dt.datetime | None = None,
) -> dict:
    """What the property bar needs: the wiki, the stored fields and the derived trust values."""
    if wiki is None:
        return {'wiki': None}
    fm = to_frontmatter(concept)
    events = okf.current_events(fm)
    last = max(events, key=lambda e: e.at) if events else None
    return {
        # ``types``: the wiki's page types (config.types), offered as suggestions in the property bar.
        'wiki': {
            'id': wiki.id,
            'name': wiki.name,
            'types': list(effective_config(getattr(wiki, 'config', None)).types),
        },
        'concept': concept.model_dump() if concept else None,
        'trust_tier': okf.trust_tier(fm),
        'staleness': okf.staleness(fm, now=now),
        'effective_status': okf.effective_status(fm),
        'last_verified': {'by': last.by.raw, 'at': okf.format_timestamp(last.at)} if last else None,
        'can_write': can_write,
    }


def human_actor(user) -> str:
    """``human:<handle>`` (§7): the username, else the user id. Never the e-mail address."""
    handle = (getattr(user, 'username', None) or '').strip() or user.id
    return f'human:{handle}'


async def _write(
    wiki: WikiModel,
    note: NoteModel,
    folder_names: list[str],
    values: dict,
    actor: str,
    db=None,
    log_change: bool = True,
) -> WikiConceptModel:
    """Upserts the concept (creating it with a default path) and logs a wiki_change.

    The change records whole-note snapshots (``agent.workspace.snapshot``), like every other
    wiki change, so the history and undo treat property edits like page edits.
    """
    from open_webui.notes_graph.wiki.agent.workspace import snapshot

    before_state = await snapshot(note.id, db=db) if log_change else None
    before = await Wikis.get_concept_by_note_id(note.id, db=db)
    if before is not None and before.wiki_id != wiki.id:
        before = None  # moved in from another wiki: start over with a path in this one
    form_values = dict(values)
    if before is None:
        form_values['path'] = await default_path(wiki.id, note, folder_names, db=db)
    for attempt in range(3):
        try:
            after = await Wikis.upsert_concept(wiki.id, note.id, WikiConceptForm(**form_values), db=db)
            break
        except IntegrityError:
            if before is not None or attempt == 2:
                raise
            if db is not None:
                await db.rollback()
            form_values['path'] = await default_path(wiki.id, note, folder_names, db=db)
    if log_change:
        await Wikis.insert_new_change(
            wiki.id,
            WikiChangeForm(
                note_id=note.id,
                action='update',
                before=before_state,
                after=await snapshot(note.id, db=db),
                actor=actor,
            ),
            db=db,
        )
    return after


async def update_properties(
    note: NoteModel, form: ConceptPropertiesForm, user, db=None
) -> tuple[WikiModel, WikiConceptModel] | None:
    """Writes the fields that were sent. None if the note is not in a wiki."""
    found = await find_wiki_for_note(note, db=db)
    if found is None:
        return None
    wiki, folder_names = found
    values = form.model_dump(exclude_unset=True, include=set(EDITABLE_FIELDS))
    concept = await _write(wiki, note, folder_names, values, f'human:{user.id}', db=db)
    return wiki, concept


async def verify(note: NoteModel, user, db=None, now: dt.datetime | None = None):
    """Appends a ``verified`` event by the user (§5.2). None if the note is not in a wiki."""
    found = await find_wiki_for_note(note, db=db)
    if found is None:
        return None
    wiki, folder_names = found
    current = await Wikis.get_concept_by_note_id(note.id, db=db)
    events = okf.as_list(current.verified) if current is not None and current.wiki_id == wiki.id else []
    events = [e for e in events if isinstance(e, dict)]
    events.append({'by': human_actor(user), 'at': okf.format_timestamp(now)})
    concept = await _write(wiki, note, folder_names, {'verified': events}, f'human:{user.id}', db=db)
    return wiki, concept


def _content_key(note: NoteModel | None) -> tuple:
    from open_webui.notes_graph.wiki.agent.workspace import text_fingerprint

    if note is None:
        return ()
    pages = (note.data or {}).get('pages') or []
    contents = []
    for page in pages:
        content = (page or {}).get('content') or {}
        # Words only: the editor rewriting Markdown it opens for the first time is no edit.
        contents.append((page.get('id'), page.get('title'), text_fingerprint(content.get('md'))))
    return (note.title, tuple(contents))


def content_changed(previous: NoteModel | None, saved: NoteModel | None) -> bool:
    """Title or text of a page changed (not only pins, access or the folder)."""
    return previous is not None and saved is not None and _content_key(previous) != _content_key(saved)


async def mark_generated_by_human(note: NoteModel, user, db=None, now: dt.datetime | None = None):
    """A person edited the content: ``generated`` becomes this person and now (§5.3).

    Earlier ``verified`` events then predate ``generated.at`` and stop counting, so the
    trust tier drops until someone confirms the new text. Not logged as a wiki_change:
    the note itself has its own versions, and every keystroke batch would add a row.
    """
    found = await find_wiki_for_note(note, db=db)
    if found is None:
        return None
    wiki, folder_names = found
    generated = {'by': human_actor(user), 'at': okf.format_timestamp(now)}
    return await _write(wiki, note, folder_names, {'generated': generated}, f'human:{user.id}', db=db, log_change=False)
