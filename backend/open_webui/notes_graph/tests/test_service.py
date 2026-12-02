import pytest
from open_webui.models.notes import Notes, NoteUpdateForm
from open_webui.notes_graph import service
from open_webui.notes_graph.models import NoteLink
from open_webui.internal.db import get_async_db_context
from sqlalchemy import select

pytestmark = pytest.mark.asyncio(loop_scope='session')


async def links_from(note_id):
    async with get_async_db_context() as db:
        rows = (await db.execute(select(NoteLink).where(NoteLink.source_note_id == note_id))).scalars().all()
        return sorted(rows, key=lambda row: row.target_key)


async def set_md(note, md):
    return await Notes.update_note_by_id(
        note.id, NoteUpdateForm(data={'content': {'json': None, 'html': '', 'md': md}})
    )


async def test_links_resolve_to_own_notes(make_user, make_note):
    user = await make_user()
    alpha = await make_note(user, 'Alpha Ziel')
    source = await make_note(user, 'Quelle', md='Siehe [[alpha ziel]] und [[Gibt es nicht]].')

    links = await links_from(source.id)
    assert [(link.target_title, link.target_note_id) for link in links] == [
        ('alpha ziel', alpha.id),
        ('Gibt es nicht', None),
    ]


async def test_waiting_link_resolves_when_target_is_created(make_user, make_note):
    user = await make_user()
    source = await make_note(user, 'Quelle', md='[[Später]]')
    assert (await links_from(source.id))[0].target_note_id is None

    later = await make_note(user, 'später')
    assert (await links_from(source.id))[0].target_note_id == later.id


async def test_update_replaces_links_and_delete_unresolves(make_user, make_note):
    user = await make_user()
    a = await make_note(user, 'A-Notiz')
    b = await make_note(user, 'B-Notiz')
    source = await make_note(user, 'Quelle', md='[[A-Notiz]]')

    await set_md(source, '[[B-Notiz]] [[B-Notiz]]')
    [link] = await links_from(source.id)
    assert (link.target_note_id, link.occurrences) == (b.id, 2)

    await Notes.delete_note_by_id(b.id)
    [link] = await links_from(source.id)
    assert link.target_note_id is None

    await Notes.delete_note_by_id(source.id)
    assert await links_from(source.id) == []
    assert a.id


async def test_link_to_unreadable_note_stays_unresolved(make_user, make_note):
    owner = await make_user('owner')
    other = await make_user('other')
    await make_note(other, 'Geheim')
    source = await make_note(owner, 'Quelle', md='[[Geheim]]')
    assert (await links_from(source.id))[0].target_note_id is None


async def test_link_to_shared_note_resolves(make_user, make_note):
    owner = await make_user('owner')
    other = await make_user('other')
    shared = await make_note(
        other,
        'Geteilt',
        access_grants=[{'principal_type': 'user', 'principal_id': owner.id, 'permission': 'read'}],
    )
    source = await make_note(owner, 'Quelle', md='[[Geteilt]]')
    assert (await links_from(source.id))[0].target_note_id == shared.id


async def test_own_note_wins_over_shared_note_with_same_title(make_user, make_note):
    owner = await make_user('owner')
    other = await make_user('other')
    await make_note(
        other,
        'Gleich',
        access_grants=[{'principal_type': 'user', 'principal_id': owner.id, 'permission': 'read'}],
    )
    mine = await make_note(owner, 'Gleich')
    source = await make_note(owner, 'Quelle', md='[[Gleich]]')
    assert (await links_from(source.id))[0].target_note_id == mine.id


async def test_forged_note_id_is_not_trusted(make_user, make_note):
    owner = await make_user('owner')
    other = await make_user('other')
    secret = await make_note(other, 'Geheim')
    source = await make_note(owner, 'Quelle')
    document = {
        'type': 'doc',
        'content': [
            {'type': 'paragraph', 'content': [{'type': 'wikiLink', 'attrs': {'noteId': secret.id, 'title': 'X'}}]}
        ],
    }
    await Notes.update_note_by_id(
        source.id, NoteUpdateForm(data={'content': {'json': document, 'html': '', 'md': '[[X]]'}})
    )
    assert (await links_from(source.id))[0].target_note_id is None


async def test_page_links_resolve_by_page_title(make_user, make_note):
    from open_webui.models.notes import NotePageOperation

    user = await make_user()
    target = await make_note(user, 'Mit Seiten')
    page_id = '2f6c1f0e-1f5e-4a51-9c39-2e8f0a3b7c11'
    await Notes.update_note_by_id(
        target.id,
        NoteUpdateForm(page_operation=NotePageOperation(action='create', new_id=page_id, title='Ziele', revision=0)),
    )
    source = await make_note(user, 'Quelle', md='[[Mit Seiten#ziele]]')
    [link] = await links_from(source.id)
    assert (link.target_note_id, link.target_page_id, link.target_page_title) == (target.id, page_id, 'ziele')


async def test_reindex_rebuilds_missing_rows(make_user, make_note):
    user = await make_user()
    target = await make_note(user, 'Reindex Ziel')
    source = await make_note(user, 'Reindex Quelle', md='[[Reindex Ziel]]')
    await service.remove_note(source.id)
    assert await links_from(source.id) == []

    await service.reindex_all()
    assert (await links_from(source.id))[0].target_note_id == target.id
    assert await service.get_meta(service.INDEX_VERSION_KEY) == service.INDEX_VERSION


async def test_index_errors_do_not_break_saving(make_user, make_note, monkeypatch):
    async def broken(*args, **kwargs):
        raise RuntimeError('boom')

    monkeypatch.setattr(service, 'sync_note', broken)
    user = await make_user()
    note = await make_note(user, 'Trotzdem gespeichert', md='[[X]]')
    assert note is not None
    assert (await set_md(note, 'neu')) is not None
