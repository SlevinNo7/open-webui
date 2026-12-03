"""Ingest of sources into the LLM wiki, with a scripted model (fork:notes-graph)."""

import asyncio
import json
import time
import uuid

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import update

from open_webui.internal.db import get_async_db_context
from open_webui.models.access_grants import AccessGrants
from open_webui.models.chats import ChatForm, Chats
from open_webui.models.files import FileForm, Files
from open_webui.models.folders import FolderForm, Folders
from open_webui.models.knowledge import KnowledgeFile, KnowledgeForm, Knowledges
from open_webui.models.notes import NoteForm, Notes
from open_webui.notes_graph.wiki.agent import runtime
from open_webui.notes_graph.wiki.ingest import auto, service, sources
from open_webui.notes_graph.wiki.ingest.service import citation_key, split_parts, start_ingest
from open_webui.notes_graph.wiki.models import WikiForm, Wikis, WikiSourceForm, WikiUpdateForm
from open_webui.notes_graph.wiki.settings import WikiGlobalSettings

pytestmark = pytest.mark.asyncio(loop_scope='session')

MODEL = 'llama3.1:8b'


def share_with(user, permission='read'):
    return [{'principal_type': 'user', 'principal_id': user.id, 'permission': permission}]


def call(name, **arguments):
    return {
        'id': f'call_{uuid.uuid4().hex[:8]}',
        'type': 'function',
        'function': {'name': name, 'arguments': json.dumps(arguments)},
    }


class ScriptedModel:
    def __init__(self, *steps):
        self.steps = list(steps)
        self.forms = []

    async def __call__(self, request, form, user):
        self.forms.append(json.loads(json.dumps(form)))
        step = self.steps.pop(0) if self.steps else 'Fertig.'
        if isinstance(step, Exception):
            raise step
        message = (
            {'role': 'assistant', 'content': step}
            if isinstance(step, str)
            else {'role': 'assistant', 'content': '', 'tool_calls': step}
        )
        return {'choices': [{'message': message}], 'usage': {'prompt_tokens': 5, 'completion_tokens': 5}}

    def tool_results(self, step):
        return [json.loads(m['content']) for m in self.forms[step]['messages'] if m['role'] == 'tool']


@pytest_asyncio.fixture(loop_scope='session', autouse=True)
async def reset_settings():
    for key in WikiGlobalSettings.model_fields:
        await Wikis.delete_setting(key)
    yield
    for key in WikiGlobalSettings.model_fields:
        await Wikis.delete_setting(key)


async def make_user(name):
    from open_webui.models.users import Users

    user_id = str(uuid.uuid4())
    return await Users.insert_new_user(user_id, name, f'{user_id}@example.com', role='user')


async def make_file(user, name, content, status='completed'):
    file_id = str(uuid.uuid4())
    return await Files.insert_new_file(
        user.id,
        FileForm(
            id=file_id,
            filename=name,
            path=f'/tmp/{file_id}',
            data={'content': content, 'status': status},
            meta={'name': name, 'content_type': 'text/plain'},
        ),
    )


async def new_wiki(owner, name, **config):
    root = await Folders.insert_new_folder(owner.id, FolderForm(name=name))
    return root, await Wikis.insert_new_wiki(
        owner.id, WikiForm(root_folder_id=root.id, name=name, config={'model': MODEL, **config})
    )


@pytest_asyncio.fixture(loop_scope='session', scope='module')
async def world():
    """Dana owns the wiki 'Quellen'; Erik may read it, Fritz may write. Gina sees nothing."""
    dana = await make_user('dana')
    erik = await make_user('erik')
    fritz = await make_user('fritz')
    gina = await make_user('gina')
    root, wiki = await new_wiki(dana, 'Quellen')
    await AccessGrants.set_access_grants('folder', root.id, share_with(erik) + share_with(fritz, 'write'))
    return locals()


async def finished(job_id):
    task = runtime._tasks.get(job_id)
    if task is not None:
        await asyncio.wait({task})
    for _ in range(100):
        job = await Wikis.get_job_by_id(job_id)
        if job.status not in ('queued', 'running'):
            return job
        await asyncio.sleep(0.02)
    return job


@pytest.fixture
def model(monkeypatch):
    holder = {}

    def use(*steps):
        holder['model'] = ScriptedModel(*steps)
        monkeypatch.setattr(runtime, 'default_completion', lambda: holder['model'])
        return holder['model']

    return use


# --------------------------------------------------------------------------- service


def test_split_parts_keeps_everything_and_cuts_at_paragraphs():
    text = '\n\n'.join(f'Absatz {i} ' + 'x' * 90 for i in range(100))
    parts = split_parts(text, 1000)
    assert len(parts) > 5
    assert all(len(part) <= 1000 for part in parts)
    assert all(part.startswith('Absatz') for part in parts)
    assert ''.join(parts).replace('\n', '') == text.replace('\n', '')


async def test_note_source_runs_an_ingest_job_and_is_not_ingested_twice(world, model):
    dana, wiki = world['dana'], world['wiki']
    note = await Notes.insert_new_note(
        dana.id, NoteForm(title='Treffen', data={'content': {'md': 'PostgreSQL 17 ist erschienen.'}})
    )
    found = await sources.read_note(note.id, dana)
    m = model(
        [call('wiki_write', path='PostgreSQL', content='PostgreSQL 17 ist erschienen.[^x]')],
        [call('wiki_log', text='Treffen aufgenommen.', kind='Ingest')],
        'Angelegt: PostgreSQL.',
    )
    result = await start_ingest(None, wiki, dana, found, lang='de-DE')
    assert result['status'] == 'started'
    source, job = result['source'], await finished(result['job'].id)

    assert job.status == 'succeeded', job.result
    assert job.kind == 'ingest'
    assert job.input['source_id'] == source.id
    assert job.input['citation'] == citation_key(source.id)
    prompt = m.forms[0]['messages'][-1]['content']
    assert f'[^{citation_key(source.id)}]' in prompt
    assert '"resource": "/notes/' in prompt
    assert 'PostgreSQL 17 ist erschienen.' in prompt
    assert 'German' in prompt
    assert job.input['parts'] == 1 and 'source_text' not in job.input
    assert 'wiki_source_read' not in {t['function']['name'] for t in m.forms[0]['tools']}
    assert source.kind == 'note' and source.ref == note.id and source.hash == service.text_hash(found.text)

    # The same text again: nothing is started, unless forced.
    again = await start_ingest(None, wiki, dana, found)
    assert again['status'] == 'unchanged' and again['job'] is None and again['source'].id == source.id
    model('Nichts Neues.')
    forced = await start_ingest(None, wiki, dana, found, force=True)
    assert forced['status'] == 'started'
    await finished(forced['job'].id)


async def test_newer_version_names_the_older_citation(world, model):
    dana, wiki = world['dana'], world['wiki']
    form = WikiSourceForm(kind='url', ref='https://example.org/a', title='Seite A')
    model('ok')
    first = await start_ingest(None, wiki, dana, form, 'Version eins.')
    await finished(first['job'].id)
    m = model('ok')
    second = await start_ingest(None, wiki, dana, form, 'Version zwei.')
    await finished(second['job'].id)
    prompt = m.forms[0]['messages'][-1]['content']
    assert f'ingested before as [^{citation_key(first["source"].id)}]' in prompt
    assert len(await Wikis.get_sources_by_ref(wiki.id, 'url', 'https://example.org/a')) == 2


async def test_long_source_is_read_part_by_part(world, model, monkeypatch):
    dana, wiki = world['dana'], world['wiki']
    monkeypatch.setattr(service, 'PART_CHARS', 200)
    text = '\n\n'.join(f'Teil {i}: ' + 'Wissen ' * 20 for i in range(6))
    m = model([call('wiki_source_read', part=2)], [call('wiki_source_read', part=99)], 'Gelesen.')
    result = await start_ingest(None, wiki, dana, WikiSourceForm(kind='chat', ref='c1', title='Lang'), text)
    job = await finished(result['job'].id)
    assert job.status == 'succeeded'
    parts = split_parts(text, 200)
    assert job.input['parts'] == len(parts) > 2
    assert job.input['source_text'] == text
    assert 'wiki_source_read' in {t['function']['name'] for t in m.forms[0]['tools']}
    [part2] = m.tool_results(1)
    assert part2['part'] == 2 and part2['text'] == parts[1] and part2['citation'] == job.input['citation']
    assert 'error' in m.tool_results(2)[-1]


async def test_long_file_is_read_again_from_upstream(world, model, monkeypatch):
    dana, wiki = world['dana'], world['wiki']
    monkeypatch.setattr(service, 'PART_CHARS', 100)
    text = '\n'.join(f'Zeile {i} ' + 'y' * 40 for i in range(10))
    file = await make_file(dana, 'lang.txt', text)
    m = model([call('wiki_source_read', part=3)], 'ok')
    result = await start_ingest(None, wiki, dana, await sources.read_file(file.id, dana))
    job = await finished(result['job'].id)
    assert 'source_text' not in job.input
    assert m.tool_results(1)[0]['text'] == split_parts(text, 100)[2]


async def test_failed_job_without_changes_forgets_the_source(world, model):
    dana, wiki = world['dana'], world['wiki']
    model(RuntimeError('Modell nicht erreichbar'))
    result = await start_ingest(None, wiki, dana, WikiSourceForm(kind='chat', ref='kaputt', title='K'), 'Text K')
    job = await finished(result['job'].id)
    assert job.status == 'failed'
    for _ in range(50):
        if await Wikis.get_source_by_id(result['source'].id) is None:
            break
        await asyncio.sleep(0.02)
    assert await Wikis.get_source_by_id(result['source'].id) is None
    model('ok')
    assert (await start_ingest(None, wiki, dana, WikiSourceForm(kind='chat', ref='kaputt'), 'Text K'))[
        'status'
    ] == 'started'


async def test_size_limit_and_missing_model(world):
    dana = world['dana']
    await Wikis.set_setting('max_source_mb', 1)
    with pytest.raises(sources.IngestError) as error:
        await start_ingest(None, world['wiki'], dana, WikiSourceForm(kind='chat', ref='big'), 'x' * (1024 * 1024 + 1))
    assert error.value.status_code == 413
    _, no_model = await new_wiki(dana, 'Ohne Modell', model=None)
    await Wikis.update_wiki_by_id(no_model.id, WikiUpdateForm(config={'model': None}))
    with pytest.raises(ValueError):
        await start_ingest(
            None, await Wikis.get_wiki_by_id(no_model.id), dana, WikiSourceForm(kind='chat', ref='m'), 't'
        )


# --------------------------------------------------------------------------- readers and rights


async def test_readers_respect_rights(world):
    dana, gina = world['dana'], world['gina']
    private = await Notes.insert_new_note(dana.id, NoteForm(title='Privat', data={'content': {'md': 'geheim'}}))
    with pytest.raises(sources.IngestError) as error:
        await sources.read_note(private.id, gina)
    assert error.value.status_code == 404

    file = await make_file(dana, 'a.txt', 'Inhalt')
    with pytest.raises(sources.IngestError):
        await sources.read_file(file.id, gina)
    pending = await make_file(dana, 'b.txt', '', status='pending')
    with pytest.raises(sources.IngestError) as error:
        await sources.read_file(pending.id, dana)
    assert error.value.status_code == 409

    knowledge = await Knowledges.insert_new_knowledge(dana.id, KnowledgeForm(name='Ablage', description=''))
    await Knowledges.add_file_to_knowledge_by_id(knowledge.id, file.id, dana.id)
    with pytest.raises(sources.IngestError):
        await sources.read_knowledge_file(knowledge.id, file.id, gina)
    found = await sources.read_knowledge_file(knowledge.id, file.id, dana)
    assert found.ref == f'{knowledge.id}/{file.id}' and found.text == 'Inhalt'
    other = await make_file(dana, 'c.txt', 'anderes')
    with pytest.raises(sources.IngestError):
        await sources.read_knowledge_file(knowledge.id, other.id, dana)


def test_chat_transcript_follows_the_branch_up_to_the_message():
    chat = {
        'history': {
            'currentId': 'a2',
            'messages': {
                'u1': {'id': 'u1', 'role': 'user', 'content': 'Was ist OKF?', 'parentId': None},
                'a1': {'id': 'a1', 'role': 'assistant', 'content': 'Ein Format.', 'parentId': 'u1'},
                'u2': {'id': 'u2', 'role': 'user', 'content': 'Und weiter?', 'parentId': 'a1'},
                'a2': {'id': 'a2', 'role': 'assistant', 'content': 'Mehr.', 'parentId': 'u2'},
                'x': {'id': 'x', 'role': 'assistant', 'content': 'Anderer Zweig', 'parentId': 'u1'},
            },
        }
    }
    text, last = sources.chat_transcript(chat)
    assert text == 'User: Was ist OKF?\n\nAssistant: Ein Format.\n\nUser: Und weiter?\n\nAssistant: Mehr.'
    assert last == 'a2'
    assert sources.chat_transcript(chat, 'a1')[0] == 'User: Was ist OKF?\n\nAssistant: Ein Format.'
    with pytest.raises(sources.IngestError):
        sources.chat_transcript(chat, 'fehlt')


# --------------------------------------------------------------------------- HTTP


class Caller:
    def __init__(self, user):
        from open_webui.notes_graph.router import router
        from open_webui.utils.auth import get_verified_user

        self.app = FastAPI()
        self.app.state.MODELS = {MODEL: {'id': MODEL}}
        self.app.include_router(router, prefix='/api/v1/notes-graph')
        self.app.dependency_overrides[get_verified_user] = lambda: user

    async def __call__(self, method, path, **kwargs):
        async with AsyncClient(transport=ASGITransport(app=self.app), base_url='http://test') as client:
            return await client.request(method, f'/api/v1/notes-graph/wiki{path}', **kwargs)


async def test_http_add_sources(world, model, monkeypatch):
    dana, fritz, erik, gina = world['dana'], world['fritz'], world['erik'], world['gina']
    wiki_id = world['wiki'].id
    model('ok')
    note = await Notes.insert_new_note(
        fritz.id, NoteForm(title='Fritz notiert', data={'content': {'md': 'Notiz von Fritz.'}})
    )

    # Rights on the wiki: Erik reads only, Gina sees nothing.
    body = {'kind': 'note', 'note_id': note.id}
    assert (await Caller(erik)('POST', f'/{wiki_id}/sources', json=body)).status_code == 403
    assert (await Caller(gina)('POST', f'/{wiki_id}/sources', json=body)).status_code == 404
    # Rights on the source: Dana may write to the wiki but not read Fritz's note.
    assert (await Caller(dana)('POST', f'/{wiki_id}/sources', json=body)).status_code == 404

    response = await Caller(fritz)('POST', f'/{wiki_id}/sources', json={**body, 'lang': 'de'})
    assert response.status_code == 202, response.text
    data = response.json()
    assert data['status'] == 'started' and data['source']['citation'].startswith('q-')
    job = await finished(data['job']['id'])
    assert job.status == 'succeeded'
    again = await Caller(fritz)('POST', f'/{wiki_id}/sources', json=body)
    assert again.json()['status'] == 'unchanged'
    assert (await Caller(fritz)('POST', f'/{wiki_id}/sources', json={'kind': 'note'})).status_code == 400

    listed = (await Caller(erik)('GET', f'/{wiki_id}/sources')).json()
    assert data['source']['id'] in {s['id'] for s in listed}


async def test_http_url_and_chat(world, model, monkeypatch):
    dana, fritz = world['dana'], world['fritz']
    wiki_id = world['wiki'].id
    model('ok')

    class Doc:
        metadata = {'title': 'Beispielseite'}

    async def fake_fetch(request, url):
        return f'Inhalt von {url}', [Doc()]

    monkeypatch.setattr(sources, 'fetch_url', fake_fetch)
    body = {'kind': 'url', 'url': 'https://example.org/okf'}
    await Wikis.set_setting('allow_url_ingest', False)
    assert (await Caller(dana)('POST', f'/{wiki_id}/sources', json=body)).status_code == 403
    await Wikis.set_setting('allow_url_ingest', True)
    assert (
        await Caller(dana)('POST', f'/{wiki_id}/sources', json={'kind': 'url', 'url': 'file:///etc/passwd'})
    ).status_code == 400
    response = await Caller(dana)('POST', f'/{wiki_id}/sources', json=body)
    assert response.status_code == 202, response.text
    assert response.json()['source']['title'] == 'Beispielseite'
    await finished(response.json()['job']['id'])

    chat_id = str(uuid.uuid4())
    await Chats.insert_new_chat(
        chat_id,
        fritz.id,
        ChatForm(
            chat={
                'title': 'Fritz fragt',
                'history': {
                    'currentId': 'a',
                    'messages': {
                        'u': {'id': 'u', 'role': 'user', 'content': 'Frage', 'parentId': None},
                        'a': {'id': 'a', 'role': 'assistant', 'content': 'Antwort', 'parentId': 'u'},
                    },
                },
            }
        ),
    )
    chat_body = {'kind': 'chat', 'chat_id': chat_id, 'message_id': 'a'}
    assert (await Caller(dana)('POST', f'/{wiki_id}/sources', json=chat_body)).status_code == 404
    response = await Caller(fritz)('POST', f'/{wiki_id}/sources', json=chat_body)
    assert response.status_code == 202, response.text
    source = response.json()['source']
    assert source['ref'] == f'{chat_id}#a'
    await finished(response.json()['job']['id'])
    # Someone else's chat keeps its id and title to itself in the list.
    listed = {s['id']: s for s in (await Caller(dana)('GET', f'/{wiki_id}/sources')).json()}
    assert listed[source['id']]['ref'] is None and listed[source['id']]['title'] == 'Chat'


# --------------------------------------------------------------------------- subscribed knowledge bases


async def test_subscribed_knowledge_base_ingests_new_files_only(world, model):
    dana = world['dana']
    knowledge = await Knowledges.insert_new_knowledge(dana.id, KnowledgeForm(name='Eingang', description=''))
    old = await make_file(dana, 'alt.txt', 'Alter Inhalt')
    await Knowledges.add_file_to_knowledge_by_id(knowledge.id, old.id, dana.id)
    _, wiki = await new_wiki(dana, 'Abo', knowledge_ids=[knowledge.id])

    # First look: the subscription starts now, the old file waits for a manual add.
    assert await auto.pending_files(wiki, dana) == []
    wiki = await Wikis.get_wiki_by_id(wiki.id)
    since = wiki.config['knowledge_since'][knowledge.id]
    assert await auto.pending_files(wiki, dana, include_existing=True) == [(knowledge.id, old.id)]

    new = await make_file(dana, 'neu.txt', 'Neuer Inhalt')
    await Knowledges.add_file_to_knowledge_by_id(knowledge.id, new.id, dana.id)
    # knowledge_file.created_at has second resolution: move the subscription back a little.
    await Wikis.update_wiki_by_id(wiki.id, WikiUpdateForm(config={'knowledge_since': {knowledge.id: since - 1}}))
    wiki = await Wikis.get_wiki_by_id(wiki.id)
    # Only files linked after the subscription time count.
    async with get_async_db_context() as db:
        await db.execute(
            update(KnowledgeFile)
            .where(KnowledgeFile.knowledge_id == knowledge.id, KnowledgeFile.file_id == old.id)
            .values(created_at=since - 100)
        )
        await db.commit()
    assert await auto.pending_files(wiki, dana) == [(knowledge.id, new.id)]

    model('Neue Datei aufgenommen.')
    started = await auto.sync_wiki(None, wiki)
    assert len(started) == 1 and started[0]['source'].ref == f'{knowledge.id}/{new.id}'
    assert (await Wikis.get_job_by_id(started[0]['job'].id)).status == 'succeeded'
    assert await auto.pending_files(wiki, dana) == []

    # A changed file is ingested again.
    await Files.update_file_data_by_id(new.id, {'content': 'Neuer Inhalt, überarbeitet'})
    assert await auto.pending_files(wiki, dana) == [(knowledge.id, new.id)]


async def test_event_sink_triggers_sync(world, model, monkeypatch):
    from open_webui import events

    assert any(isinstance(s, auto.WikiIngestEventSink) for s in events.EVENT_SINKS)
    seen = []

    async def fake(request, knowledge_id):
        seen.append(knowledge_id)

    monkeypatch.setattr(auto, 'on_knowledge_changed', fake)

    class Event:
        event = 'knowledge.file.added'
        data = {'knowledge_id': 'kb-1'}

    await auto.WikiIngestEventSink().handle_event(object(), Event())
    assert seen == ['kb-1']
    # Never raises into upstream.
    Event.data = None
    await auto.WikiIngestEventSink().handle_event(object(), Event())
    assert seen == ['kb-1']


def test_subscribing_stores_the_subscription_time():
    from open_webui.notes_graph.wiki.settings import WikiConfigPatch

    # Not touched by patches without knowledge_ids.
    assert auto.subscription_changes({}, WikiConfigPatch(description='x')) == {}
    assert auto.subscription_changes({}, None) == {}

    before = int(time.time())
    changes = auto.subscription_changes({}, WikiConfigPatch(knowledge_ids=['kb-1']))
    assert set(changes['knowledge_since']) == {'kb-1'} and changes['knowledge_since']['kb-1'] >= before

    # Known subscriptions keep their time, removed ones go, new ones start now.
    stored = {'knowledge_since': {'kb-1': 100, 'kb-2': 200}}
    changes = auto.subscription_changes(stored, WikiConfigPatch(knowledge_ids=['kb-1', 'kb-3']))
    assert changes['knowledge_since']['kb-1'] == 100 and 'kb-2' not in changes['knowledge_since']
    assert changes['knowledge_since']['kb-3'] >= before
    assert auto.subscription_changes(stored, WikiConfigPatch(knowledge_ids=['kb-1', 'kb-2'])) == {}


async def test_first_file_after_subscribing_is_ingested(world, model):
    """Regression: the sync started by the first new file used to store the subscription time
    itself, so that file counted as already there and was skipped."""
    from open_webui.notes_graph.wiki.settings import WikiConfigPatch

    dana = world['dana']
    knowledge = await Knowledges.insert_new_knowledge(dana.id, KnowledgeForm(name='Abo neu', description=''))
    _, wiki = await new_wiki(dana, 'Abo später')
    # What the wiki API stores when the knowledge base is subscribed.
    since = auto.subscription_changes(wiki.config, WikiConfigPatch(knowledge_ids=[knowledge.id]))['knowledge_since']
    since = {knowledge.id: since[knowledge.id] - 1}  # knowledge_file.created_at has second resolution
    await Wikis.update_wiki_by_id(
        wiki.id, WikiUpdateForm(config={'knowledge_ids': [knowledge.id], 'knowledge_since': since})
    )
    new = await make_file(dana, 'erste.txt', 'Erste neue Datei')
    await Knowledges.add_file_to_knowledge_by_id(knowledge.id, new.id, dana.id)
    wiki = await Wikis.get_wiki_by_id(wiki.id)
    assert await auto.pending_files(wiki, dana) == [(knowledge.id, new.id)]
