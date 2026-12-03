"""OKF properties of wiki notes in the note editor (fork:notes-graph)."""

import datetime as dt

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import update

from open_webui.internal.db import get_async_db_context
from open_webui.models.access_grants import AccessGrants
from open_webui.models.folders import Folder, FolderForm, Folders
from open_webui.models.notes import Notes, NoteUpdateForm
from open_webui.notes_graph import hooks
from open_webui.notes_graph.router import router
from open_webui.notes_graph.wiki import concepts
from open_webui.notes_graph.wiki.models import WikiForm, Wikis, WikiUpdateForm
from open_webui.utils.auth import get_verified_user

pytestmark = pytest.mark.asyncio(loop_scope='session')

T0 = dt.datetime(2026, 12, 1, 10, 0, tzinfo=dt.UTC)


def share_with(user, permission):
    return [{'principal_type': 'user', 'principal_id': user.id, 'permission': permission}]


@pytest_asyncio.fixture(loop_scope='session')
async def wiki_setup(make_user, make_note):
    """Anna owns a wiki rooted in 'Wissen' with a subfolder 'Datenbanken'.

    Ben may read one wiki note, Carla may write it. A note outside the wiki has no properties.
    """
    anna, ben, carla = await make_user('anna'), await make_user('ben'), await make_user('carla')
    root = await Folders.insert_new_folder(anna.id, FolderForm(name='Wissen'))
    sub = await Folders.insert_new_folder(anna.id, FolderForm(name='Datenbanken'), parent_id=root.id)
    other = await Folders.insert_new_folder(anna.id, FolderForm(name='Privat'))
    wiki = await Wikis.insert_new_wiki(anna.id, WikiForm(root_folder_id=root.id, name='Wissen'))

    shared = await make_note(anna, 'PostgreSQL Grundlagen', md='Text')
    await Notes.update_note_folder_id_by_id(shared.id, sub.id)
    await AccessGrants.set_access_grants('note', shared.id, share_with(ben, 'read') + share_with(carla, 'write'))
    outside = await make_note(anna, 'Einkauf', md='Milch')
    await Notes.update_note_folder_id_by_id(outside.id, other.id)
    loose = await make_note(anna, 'Lose')

    return {
        'anna': anna,
        'ben': ben,
        'carla': carla,
        'wiki': wiki,
        'root': root,
        'shared': await Notes.get_note_by_id(shared.id),
        'outside': await Notes.get_note_by_id(outside.id),
        'loose': loose,
    }


def client_for(user):
    app = FastAPI()
    app.include_router(router, prefix='/api/v1/notes-graph')
    app.dependency_overrides[get_verified_user] = lambda: user
    return AsyncClient(transport=ASGITransport(app=app), base_url='http://test')


# --------------------------------------------------------------------------- wiki lookup


async def test_find_wiki_walks_up_the_folders(wiki_setup):
    found = await concepts.find_wiki_for_note(wiki_setup['shared'])
    assert found is not None
    wiki, names = found
    assert wiki.id == wiki_setup['wiki'].id
    assert names == ['Datenbanken']
    assert await concepts.find_wiki_for_folder(wiki_setup['root'].id) == (wiki, [])
    assert await concepts.find_wiki_for_note(wiki_setup['outside']) is None
    assert await concepts.find_wiki_for_note(wiki_setup['loose']) is None


async def test_folder_loop_ends(make_user):
    user = await make_user()
    a = await Folders.insert_new_folder(user.id, FolderForm(name='A'))
    b = await Folders.insert_new_folder(user.id, FolderForm(name='B'), parent_id=a.id)
    async with get_async_db_context() as db:
        await db.execute(update(Folder).where(Folder.id == a.id).values(parent_id=b.id))
        await db.commit()
    assert await concepts.find_wiki_for_folder(b.id) is None


# --------------------------------------------------------------------------- derived values


async def test_describe_derives_trust_and_staleness():
    wiki = type('W', (), {'id': 'w', 'name': 'Wiki'})()
    concept = concepts.WikiConceptModel(
        note_id='n',
        wiki_id='w',
        path='p',
        generated={'by': 'open-webui-wiki/llama', 'at': '2026-12-01T09:00:00Z'},
        verified=[
            {'by': 'human:old', 'at': '2026-11-01T00:00:00Z'},
            {'by': 'process:lint', 'at': '2026-12-01T09:30:00Z'},
        ],
        stale_after=int(dt.datetime(2026, 12, 2, tzinfo=dt.UTC).timestamp()),
        updated_at=1,
    )
    result = concepts.describe(wiki, concept, can_write=False, now=T0)
    assert result['trust_tier'] == 'machine-confirmed'  # the human event predates generated.at
    assert result['last_verified'] == {'by': 'process:lint', 'at': '2026-12-01T09:30:00Z'}
    assert result['staleness'] == 'fresh'
    assert result['effective_status'] == 'stable'
    later = concepts.describe(wiki, concept, can_write=False, now=T0 + dt.timedelta(days=2))
    assert later['staleness'] == 'stale'
    assert concepts.describe(None, None, can_write=True) == {'wiki': None}


async def test_human_actor_uses_username_or_id():
    assert concepts.human_actor(type('U', (), {'id': 'u1', 'username': 'lukas'})()) == 'human:lukas'
    assert concepts.human_actor(type('U', (), {'id': 'u1', 'username': None})()) == 'human:u1'


async def test_properties_form_cleans_values():
    form = concepts.ConceptPropertiesForm(
        type='  Concept ', description='', sources=[{'resource': ' https://a '}, {'title': 'ohne'}]
    )
    assert form.type == 'Concept'
    assert form.description is None
    assert form.sources == [{'resource': 'https://a'}]
    assert form.model_dump(exclude_unset=True).keys() == {'type', 'description', 'sources'}


# --------------------------------------------------------------------------- API


async def test_note_outside_wiki_has_no_properties(wiki_setup):
    async with client_for(wiki_setup['anna']) as client:
        response = await client.get(f'/api/v1/notes-graph/notes/{wiki_setup["outside"].id}/concept')
        assert response.status_code == 200
        assert response.json() == {'wiki': None}
        response = await client.post(
            f'/api/v1/notes-graph/notes/{wiki_setup["outside"].id}/concept', json={'type': 'Concept'}
        )
        assert response.status_code == 400


async def test_edit_properties_creates_concept_and_logs_change(wiki_setup):
    note = wiki_setup['shared']
    async with client_for(wiki_setup['anna']) as client:
        response = await client.get(f'/api/v1/notes-graph/notes/{note.id}/concept')
        body = response.json()
        assert body['wiki']['name'] == 'Wissen'
        assert body['concept'] is None
        assert body['trust_tier'] == 'unverified'
        assert body['can_write'] is True

        stale = int(dt.datetime(2030, 1, 1, tzinfo=dt.UTC).timestamp())
        response = await client.post(
            f'/api/v1/notes-graph/notes/{note.id}/concept',
            json={
                'type': 'Concept',
                'description': 'Relationale Datenbank',
                'status': 'draft',
                'stale_after': stale,
                'sources': [{'resource': 'https://www.postgresql.org/docs/', 'title': 'Doku'}],
            },
        )
        assert response.status_code == 200, response.text
        body = response.json()
    concept = body['concept']
    assert concept['path'] == 'datenbanken/postgresql-grundlagen'
    assert concept['type'] == 'Concept'
    assert concept['stale_after'] == stale
    assert body['effective_status'] == 'draft'
    assert body['staleness'] == 'fresh'

    changes = await Wikis.get_changes_by_note_id(note.id)
    assert changes[0].actor == f'human:{wiki_setup["anna"].id}'
    assert changes[0].before['concept'] is None
    assert changes[0].after['concept']['description'] == 'Relationale Datenbank'

    # Only sent fields change; null clears a field.
    async with client_for(wiki_setup['anna']) as client:
        response = await client.post(f'/api/v1/notes-graph/notes/{note.id}/concept', json={'stale_after': None})
    concept = response.json()['concept']
    assert concept['stale_after'] is None
    assert concept['type'] == 'Concept'
    changes = await Wikis.get_changes_by_note_id(note.id)
    assert changes[0].before['concept']['stale_after'] == stale


async def test_reader_may_look_but_not_change(wiki_setup):
    note = wiki_setup['shared']
    async with client_for(wiki_setup['ben']) as client:
        response = await client.get(f'/api/v1/notes-graph/notes/{note.id}/concept')
        assert response.status_code == 200
        assert response.json()['can_write'] is False
        assert (
            await client.post(f'/api/v1/notes-graph/notes/{note.id}/concept', json={'type': 'x'})
        ).status_code == 403
        assert (await client.post(f'/api/v1/notes-graph/notes/{note.id}/concept/verify')).status_code == 403
    async with client_for(wiki_setup['carla']) as client:
        response = await client.get(f'/api/v1/notes-graph/notes/{wiki_setup["outside"].id}/concept')
        assert response.status_code == 403


async def test_confirm_then_edit_drops_trust(wiki_setup):
    note = wiki_setup['shared']
    carla = wiki_setup['carla']

    # The wiki wrote the text earlier.
    await Wikis.upsert_concept(
        wiki_setup['wiki'].id,
        note.id,
        concepts.WikiConceptForm(
            path='datenbanken/pg', generated={'by': 'open-webui-wiki/llama', 'at': '2026-01-01T00:00:00Z'}
        ),
    )
    async with client_for(carla) as client:
        response = await client.post(f'/api/v1/notes-graph/notes/{note.id}/concept/verify')
    assert response.status_code == 200, response.text
    body = response.json()
    assert body['trust_tier'] == 'human-reviewed'
    assert body['last_verified']['by'] == f'human:{carla.id}'
    assert body['concept']['verified'][-1]['by'] == f'human:{carla.id}'
    assert body['actor_names'] == {f'human:{carla.id}': 'carla'}

    # Saving without a content change keeps the trust.
    await hooks.on_note_edited(note, note, carla.id)
    concept = await Wikis.get_concept_by_note_id(note.id)
    assert concept.generated['by'] == 'open-webui-wiki/llama'

    # A content edit one second later makes Carla the author and the earlier confirmation stale.
    later = dt.datetime.now(dt.UTC) + dt.timedelta(seconds=2)
    edited = note.model_copy(update={'title': 'PostgreSQL'})
    await concepts.mark_generated_by_human(edited, carla, now=later)
    concept = await Wikis.get_concept_by_note_id(note.id)
    assert concept.generated == {'by': f'human:{carla.id}', 'at': concepts.okf.format_timestamp(later)}
    assert concepts.describe(wiki_setup['wiki'], concept, True)['trust_tier'] == 'unverified'


async def test_save_through_note_model_runs_hook(wiki_setup, make_note):
    """The REST update path: upstream's router calls on_note_edited after Notes.update_note_by_id."""
    note = await make_note(wiki_setup['anna'], 'Index', md='a')
    await Notes.update_note_folder_id_by_id(note.id, wiki_setup['root'].id)
    previous = await Notes.get_note_by_id(note.id)
    saved = await Notes.update_note_by_id(note.id, NoteUpdateForm(title='Indizes'))
    await hooks.on_note_edited(previous, saved, wiki_setup['anna'].id)
    concept = await Wikis.get_concept_by_note_id(note.id)
    assert concept is not None
    assert concept.path == 'indizes'
    assert concept.generated['by'].startswith('human:')
    # No wiki_change for content saves (the note has its own history).
    assert await Wikis.get_changes_by_note_id(note.id) == []


async def test_hook_ignores_notes_outside_wikis_and_errors(wiki_setup):
    outside = wiki_setup['outside']
    await hooks.on_note_edited(outside, outside.model_copy(update={'title': 'Neu'}), wiki_setup['anna'].id)
    assert await Wikis.get_concept_by_note_id(outside.id) is None
    await hooks.on_note_edited(outside, outside.model_copy(update={'title': 'Neu'}), None)
    await hooks.on_note_edited(None, outside, 'unknown-user')  # must not raise


async def test_path_collision_gets_a_suffix(wiki_setup, make_note):
    wiki = wiki_setup['wiki']
    first = await make_note(wiki_setup['anna'], 'Doppelt')
    second = await make_note(wiki_setup['anna'], 'Doppelt')
    for note in (first, second):
        await Notes.update_note_folder_id_by_id(note.id, wiki_setup['root'].id)
        note = await Notes.get_note_by_id(note.id)
        await concepts.update_properties(note, concepts.ConceptPropertiesForm(type='Concept'), wiki_setup['anna'])
    assert (await Wikis.get_concept_by_note_id(first.id)).path == 'doppelt'
    assert (await Wikis.get_concept_by_note_id(second.id)).path == 'doppelt-2'
    assert (await Wikis.get_concept_by_path(wiki.id, 'doppelt-2')).note_id == second.id


# --------------------------------------------------------------------------- integration (W12)


async def test_property_change_is_a_normal_wiki_change_and_can_be_undone(wiki_setup):
    """Property edits record whole-note snapshots, so the wiki history can undo them."""
    from open_webui.notes_graph.wiki.agent.workspace import undo_change

    note = wiki_setup['shared']
    async with client_for(wiki_setup['carla']) as client:
        response = await client.post(f'/api/v1/notes-graph/notes/{note.id}/concept', json={'type': 'Guide'})
    assert response.status_code == 200
    change = (await Wikis.get_changes_by_note_id(note.id))[0]
    assert change.after['title'] == 'PostgreSQL Grundlagen'
    assert change.after['concept']['type'] == 'Guide'

    revert = await undo_change(change, wiki_setup['carla'])
    assert revert.action == 'revert'
    concept = await Wikis.get_concept_by_note_id(note.id)
    previous = (change.before or {}).get('concept')
    assert (concept.type if concept else None) == (previous or {}).get('type')
    assert (await Notes.get_note_by_id(note.id)).title == 'PostgreSQL Grundlagen'


async def test_property_bar_offers_the_wiki_types(wiki_setup):
    await Wikis.update_wiki_by_id(wiki_setup['wiki'].id, WikiUpdateForm(config={'types': ['Rezept', 'Zutat']}))
    try:
        async with client_for(wiki_setup['anna']) as client:
            body = (await client.get(f'/api/v1/notes-graph/notes/{wiki_setup["shared"].id}/concept')).json()
        assert body['wiki']['types'] == ['Rezept', 'Zutat']
    finally:
        await Wikis.update_wiki_by_id(wiki_setup['wiki'].id, WikiUpdateForm(config={'types': None}))


async def test_properties_follow_the_wiki_feature_switch(wiki_setup):
    from open_webui.notes_graph.wiki.settings import WikiGlobalSettings, set_global_settings

    note = wiki_setup['shared']
    await set_global_settings({'enabled': False})
    try:
        async with client_for(wiki_setup['anna']) as client:
            assert (await client.get(f'/api/v1/notes-graph/notes/{note.id}/concept')).json() == {'wiki': None}
            response = await client.post(f'/api/v1/notes-graph/notes/{note.id}/concept', json={'type': 'X'})
            assert response.status_code == 403
    finally:
        for key in WikiGlobalSettings.model_fields:
            await Wikis.delete_setting(key)


async def test_editor_rewriting_markdown_is_no_human_edit():
    """Opening an agent-written note rewrites its Markdown (footnotes, line breaks): no edit."""
    from types import SimpleNamespace

    def note(md, title='Roggenbrot'):
        return SimpleNamespace(title=title, data={'pages': [{'id': 'main', 'content': {'md': md}}]})

    agent = note('# Roggenbrot\n\nMit Sauerteig [^q-1].\n\n[^q-1]: Mitschrift\n')
    editor = note('# Roggenbrot\nMit Sauerteig q-1.\nq-1: Mitschrift')
    assert not concepts.content_changed(agent, editor)
    assert concepts.content_changed(agent, note('# Roggenbrot\n\nMit Hefe [^q-1].'))
    assert concepts.content_changed(agent, note(agent.data['pages'][0]['content']['md'], title='Brot'))
