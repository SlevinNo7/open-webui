"""Autonomy levels, history with diffs and the review of proposals (fork:notes-graph)."""

import uuid

import pytest
import pytest_asyncio

from open_webui.models.access_grants import AccessGrants
from open_webui.models.folders import FolderForm, Folders
from open_webui.models.notes import Notes, NoteUpdateForm
from open_webui.notes_graph.tests.test_wiki_agent import (
    ACTOR,
    MODEL,
    Caller,
    ScriptedModel,
    call,
    make_user,
    new_note,
    share_with,
)
from open_webui.notes_graph.wiki.agent import review, runtime
from open_webui.notes_graph.wiki.agent.workspace import WikiWorkspace, undo_change
from open_webui.notes_graph.wiki.models import WikiForm, Wikis, WikiUpdateForm
from open_webui.notes_graph.wiki.settings import WikiGlobalSettings

pytestmark = pytest.mark.asyncio(loop_scope='session')


@pytest_asyncio.fixture(loop_scope='session', autouse=True)
async def reset_settings():
    for key in WikiGlobalSettings.model_fields:
        await Wikis.delete_setting(key)
    yield


@pytest_asyncio.fixture(loop_scope='session', scope='module')
async def world():
    """Ada owns the wiki folder with one page 'Redis'. Ben may read, Cleo may write; Dora sees nothing."""
    ada = await make_user('ada')
    ben = await make_user('ben')
    cleo = await make_user('cleo')
    dora = await make_user('dora')
    root = await Folders.insert_new_folder(ada.id, FolderForm(name='Technik'))
    await AccessGrants.set_access_grants(
        'folder', root.id, share_with(ben) + share_with(cleo) + share_with(cleo, 'write')
    )
    wiki = await Wikis.insert_new_wiki(
        ada.id, WikiForm(root_folder_id=root.id, name='Technik', config={'model': MODEL})
    )
    redis = await new_note(
        ada, 'Redis', 'Redis ist ein Cache.\n', root, share_with(ben) + share_with(cleo) + share_with(cleo, 'write')
    )
    return locals()


def ws(world, user, autonomy, job_id=None):
    return WikiWorkspace(world['wiki'], user, actor=ACTOR, job_id=job_id, config={'autonomy': autonomy})


async def md(note_id):
    note = await Notes.get_note_by_id(note_id)
    return note.data['content']['md'] if note else None


# --------------------------------------------------------------------------- autonomy


async def test_suggest_mode_proposes_instead_of_writing(world):
    w = ws(world, world['ada'], 'suggest')
    result = await w.write('Redis', 'Redis ist ein In-Memory-Speicher.\n')
    assert result['status'] == 'proposed' and result['id'] == world['redis'].id
    assert await md(world['redis'].id) == 'Redis ist ein Cache.\n'  # untouched
    assert w.change_ids == [] and len(w.proposal_ids) == 1

    # The agent sees its own version and a second write updates the same proposal.
    assert 'In-Memory-Speicher' in (await w.read('Redis'))['content']
    await w.write('Redis', '---\ndescription: Schlüssel-Wert-Speicher.\n---\nRedis ist schnell.\n')
    assert len(w.proposal_ids) == 1
    change = await Wikis.get_change_by_id(w.proposal_ids[0])
    assert change.status == 'pending' and change.action == 'update'
    assert change.after['md'] == 'Redis ist schnell.\n'
    assert change.after['concept']['description'] == 'Schlüssel-Wert-Speicher.'

    # A new page is a proposal too, readable and listed for the agent, but no note exists.
    created = await w.write('Memcached', '---\ntitle: Memcached\n---\nAuch ein Cache.\n')
    assert created == {
        'status': 'proposed',
        'path': 'memcached',
        'id': None,
        'note': 'A human reviews this change before it is applied.',
    }
    assert (await w.read('memcached'))['proposed'] is True
    assert any(p.get('proposed') and p['path'] == 'memcached' for p in (await w.index())['pages'])
    assert await Wikis.get_concept_by_path(world['wiki'].id, 'memcached') is None
    [new] = [await Wikis.get_change_by_id(i) for i in w.proposal_ids[1:]]
    assert new.note_id.startswith('proposed:') and new.before is None and new.action == 'create'

    # Diff of the update: frontmatter and body.
    detail = review.detail(change)
    assert {'op': '-', 'text': 'Redis ist ein Cache.'} in detail['diff']
    assert {'op': '+', 'text': 'Redis ist schnell.'} in detail['diff']
    assert {'op': '+', 'text': 'description: Schlüssel-Wert-Speicher.'} in detail['diff']
    assert detail['stats']['added'] >= 2 and detail['stats']['removed'] >= 1

    # Accepting applies it; it can then be undone like any change.
    accepted = await review.accept_change(world['wiki'], change, world['cleo'])
    assert accepted.status == 'applied' and accepted.after['reviewed']['by'] == f'human:{world["cleo"].id}'
    assert await md(world['redis'].id) == 'Redis ist schnell.\n'
    concept = await Wikis.get_concept_by_note_id(world['redis'].id)
    assert concept.description == 'Schlüssel-Wert-Speicher.' and concept.generated['by'] == ACTOR
    with pytest.raises(ValueError):
        await review.accept_change(world['wiki'], accepted, world['cleo'])
    await undo_change(accepted, world['ada'])
    assert await md(world['redis'].id) == 'Redis ist ein Cache.\n'
    assert await Wikis.get_concept_by_note_id(world['redis'].id) is None

    # Accepting the new page creates the note in the wiki folder.
    made = await review.accept_change(world['wiki'], new, world['ada'])
    assert not made.note_id.startswith('proposed:')
    note = await Notes.get_note_by_id(made.note_id)
    assert note.title == 'Memcached' and note.folder_id == world['root'].id
    assert (await Wikis.get_concept_by_note_id(note.id)).path == 'memcached'
    await undo_change(made, world['ada'])
    assert await Notes.get_note_by_id(made.note_id) is None


async def test_reject_and_conflicts(world):
    w = ws(world, world['ada'], 'suggest')
    await w.write('Redis', 'Vorschlag A.\n')
    await w.write('Neu', 'Neue Seite.\n')
    update, create = [await Wikis.get_change_by_id(i) for i in w.proposal_ids]

    # Ben may only read: he cannot review.
    with pytest.raises(PermissionError):
        await review.reject_change(world['wiki'], update, world['ben'])
    with pytest.raises(PermissionError):
        await review.accept_change(world['wiki'], create, world['ben'])

    rejected = await review.reject_change(world['wiki'], create, world['ada'])
    assert rejected.status == 'rejected' and rejected.after['reviewed']['decision'] == 'rejected'
    assert await Wikis.get_concept_by_path(world['wiki'].id, 'neu') is None
    with pytest.raises(ValueError):
        await review.reject_change(world['wiki'], rejected, world['ada'])

    # Someone edits the page after the proposal: accepting conflicts unless forced.
    await Notes.update_note_by_id(
        world['redis'].id, NoteUpdateForm(data={'content': {'md': 'Von Hand.\n'}}, page_id='main')
    )
    with pytest.raises(review.ReviewConflict):
        await review.accept_change(world['wiki'], update, world['ada'])
    forced = await review.accept_change(world['wiki'], update, world['ada'], force=True)
    assert await md(world['redis'].id) == 'Vorschlag A.\n'
    # Undo goes back to the hand edit, the state right before accepting.
    await undo_change(forced, world['ada'])
    assert await md(world['redis'].id) == 'Von Hand.\n'


async def test_draft_mode(world):
    w = ws(world, world['ada'], 'draft')
    created = await w.write('Valkey', '---\nstatus: stable\n---\nFork von Redis.\n')
    assert created['status'] == 'created'
    concept = await Wikis.get_concept_by_note_id(created['id'])
    assert concept.status == 'draft'  # new pages are drafts, whatever the model says
    # The job's own new page is edited directly ...
    assert (await w.write('Valkey', 'Fork von Redis 7.2.\n'))['status'] == 'updated'
    # ... a page that existed before is only proposed.
    assert (await w.write('Redis', 'Redis, siehe auch [[Valkey]].\n'))['status'] == 'proposed'
    assert await md(world['redis'].id) == 'Von Hand.\n'
    assert len(w.change_ids) == 2 and len(w.proposal_ids) == 1


async def test_job_in_suggest_mode_and_bulk_review(world):
    wiki = world['wiki']
    await Wikis.update_wiki_by_id(wiki.id, WikiUpdateForm(config={'autonomy': 'suggest'}))
    try:
        model = ScriptedModel(
            [call('wiki_write', path='Redis', content='Job-Vorschlag.\n')],
            [call('wiki_write', path='Dragonfly', content='Noch ein Cache.\n')],
            'Zwei Vorschläge.',
        )
        job = await runtime.create_job(await Wikis.get_wiki_by_id(wiki.id), world['ada'], 'ingest', 'Bitte.')
        job = await runtime.run_job(None, job.id, world['ada'], completion=model)
        assert job.status == 'succeeded', job.result
        assert 'proposals' in model.forms[0]['messages'][0]['content']
        assert job.result['changes'] == [] and len(job.result['proposals']) == 2
        assert model.tool_results(1)[-1]['status'] == 'proposed'

        cleo, ben, dora = Caller(world['cleo']), Caller(world['ben']), Caller(world['dora'])
        history = (await cleo('GET', f'/{wiki.id}/history', params={'status': 'pending'})).json()
        assert history['autonomy'] == 'suggest' and history['can_review'] is True
        assert {i['title'] for i in history['items'] if i['job_id'] == job.id} == {'Redis', 'Dragonfly'}
        # Ben sees the proposal for Redis (he may read it), not the new page; he cannot review.
        seen = (await ben('GET', f'/{wiki.id}/history', params={'job_id': job.id})).json()
        assert [i['title'] for i in seen['items']] == ['Redis'] and seen['can_review'] is False
        assert (await dora('GET', f'/{wiki.id}/history')).status_code == 404
        item = seen['items'][0]
        detail = (await ben('GET', f'/{wiki.id}/changes/{item["id"]}')).json()
        assert {'op': '+', 'text': 'Job-Vorschlag.'} in detail['diff']
        assert (await ben('POST', f'/{wiki.id}/changes/{item["id"]}/accept')).status_code == 403

        # Per note history.
        per_note = (await ben('GET', f'/{wiki.id}/history', params={'note_id': world['redis'].id})).json()
        assert per_note['items'] and all(i['note_id'] == world['redis'].id for i in per_note['items'])

        note_history = (await ben('GET', f'/notes/{world["redis"].id}/history')).json()
        assert note_history['wiki_id'] == wiki.id and note_history['pending'] >= 1
        assert note_history['can_review'] is False
        assert (await dora('GET', f'/notes/{world["redis"].id}/history')).status_code == 404

        # The Redis proposal conflicts (the page changed since), Dragonfly is accepted.
        await Notes.update_note_by_id(
            world['redis'].id, NoteUpdateForm(data={'content': {'md': 'Wieder von Hand.\n'}}, page_id='main')
        )
        result = (await cleo('POST', f'/{wiki.id}/review', json={'decision': 'accept', 'job_id': job.id})).json()
        assert [d['title'] for d in result['done']] == ['Dragonfly']
        assert [s['title'] for s in result['skipped']] == ['Redis']
        rejected = (await cleo('POST', f'/{wiki.id}/changes/{result["skipped"][0]["change_id"]}/reject')).json()
        assert rejected['status'] == 'rejected'
        assert await md(world['redis'].id) == 'Wieder von Hand.\n'

        # Undo of the whole job removes the accepted page.
        undone = (await cleo('POST', f'/{wiki.id}/jobs/{job.id}/undo')).json()
        assert len(undone['reverted']) == 1
        assert await Wikis.get_concept_by_path(wiki.id, 'dragonfly') is None
    finally:
        await Wikis.update_wiki_by_id(wiki.id, WikiUpdateForm(config={'autonomy': None}))


async def test_unknown_change_is_404(world):
    response = await Caller(world['ada'])('GET', f'/{world["wiki"].id}/changes/{uuid.uuid4()}')
    assert response.status_code == 404
