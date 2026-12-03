"""Agent runtime of the LLM wiki with a scripted model (fork:notes-graph)."""

import asyncio
import json
import uuid

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from open_webui.models.access_grants import AccessGrants
from open_webui.models.folders import FolderForm, Folders
from open_webui.models.notes import NoteForm, Notes, NoteUpdateForm
from open_webui.notes_graph import okf
from open_webui.notes_graph.wiki.agent import runtime
from open_webui.notes_graph.wiki.agent.tools import call_tool
from open_webui.notes_graph.wiki.agent.workspace import UndoConflict, WikiWorkspace, undo_change, undo_job
from open_webui.notes_graph.wiki.models import WikiForm, Wikis
from open_webui.notes_graph.wiki.settings import WikiGlobalSettings

pytestmark = pytest.mark.asyncio(loop_scope='session')

MODEL = 'llama3.1:8b'
ACTOR = 'open-webui-wiki/llama3.1:8b'


def share_with(user, permission='read'):
    return [{'principal_type': 'user', 'principal_id': user.id, 'permission': permission}]


def call(name, **arguments):
    return {
        'id': f'call_{uuid.uuid4().hex[:8]}',
        'type': 'function',
        'function': {'name': name, 'arguments': json.dumps(arguments)},
    }


class ScriptedModel:
    """Answers each model call with the next scripted step: a list of tool calls or a final text."""

    def __init__(self, *steps, tokens=10):
        self.steps = list(steps)
        self.forms = []
        self.tokens = tokens

    async def __call__(self, request, form, user):
        self.forms.append(json.loads(json.dumps(form)))
        step = self.steps.pop(0) if self.steps else 'Fertig.'
        if callable(step):
            step = await step()
        message = (
            {'role': 'assistant', 'content': step}
            if isinstance(step, str)
            else {
                'role': 'assistant',
                'content': '',
                'tool_calls': step,
            }
        )
        return {
            'choices': [{'index': 0, 'message': message}],
            'usage': {'prompt_tokens': self.tokens, 'completion_tokens': self.tokens, 'total_tokens': 2 * self.tokens},
        }

    def tool_results(self, step):
        """The tool messages the model saw before call ``step`` (0-based)."""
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


@pytest_asyncio.fixture(loop_scope='session', scope='module')
async def world():
    """Dana owns the wiki folder (with a subfolder 'Datenbanken'). Erik may read it, Fritz may write.

    Dana has a private note in the wiki folder that nobody else may read.
    """
    dana = await make_user('dana')
    erik = await make_user('erik')
    fritz = await make_user('fritz')
    gina = await make_user('gina')
    root = await Folders.insert_new_folder(dana.id, FolderForm(name='Wissen'))
    sub = await Folders.insert_new_folder(dana.id, FolderForm(name='Datenbanken'), parent_id=root.id)
    outside = await Folders.insert_new_folder(dana.id, FolderForm(name='Anderes'))
    await AccessGrants.set_access_grants('folder', root.id, share_with(erik) + share_with(fritz, 'write'))
    wiki = await Wikis.insert_new_wiki(
        dana.id, WikiForm(root_folder_id=root.id, name='Wissen', config={'model': MODEL, 'instructions': 'Deutsch.'})
    )
    return locals()


async def new_note(user, title, md, folder, grants=None):
    return await Notes.insert_new_note(
        user.id,
        NoteForm(title=title, data={'content': {'md': md}}, folder_id=folder.id, access_grants=grants or []),
    )


async def run(world, user, model, kind='ingest', prompt='Bitte pflegen.', **extra):
    job = await runtime.create_job(world['wiki'], user, kind, prompt, **extra)
    return await runtime.run_job(None, job.id, user, completion=model)


# --------------------------------------------------------------------------- the loop


async def test_ingest_creates_page_with_frontmatter_change_and_log(world):
    dana = world['dana']
    page = (
        '---\ntype: Konzept\ntitle: PostgreSQL\ndescription: Relationale Datenbank.\n'
        'sources:\n  - resource: https://www.postgresql.org/docs/\n'
        'verified:\n  - by: human:someone\n    at: 2026-01-01\n---\n'
        'PostgreSQL ist eine [[Datenbank]].\n'
    )
    model = ScriptedModel(
        [call('wiki_index')],
        [call('wiki_write', path='Datenbanken/PostgreSQL', content=page)],
        [call('wiki_log', text='PostgreSQL aus der Doku angelegt.', kind='Ingest', pages=['datenbanken/postgresql'])],
        'Ich habe die Seite PostgreSQL angelegt.',
    )
    job = await run(world, dana, model)

    assert job.status == 'succeeded', job.result
    assert job.result['stop_reason'] == 'done'
    assert job.result['answer'] == 'Ich habe die Seite PostgreSQL angelegt.'
    assert job.result['steps'] == 4
    assert job.result['actor'] == ACTOR
    assert job.usage['total_tokens'] == 80

    # The model got the system prompt with the wiki instructions, the tools and no streaming.
    form = model.forms[0]
    assert form['model'] == MODEL and form['stream'] is False
    assert 'Deutsch.' in form['messages'][0]['content']
    assert {t['function']['name'] for t in form['tools']} == {
        'wiki_index',
        'wiki_search',
        'wiki_read',
        'wiki_write',
        'wiki_log',
    }
    # Tool results go back as tool messages tied to the call.
    assert model.forms[2]['messages'][-1]['role'] == 'tool'
    assert model.tool_results(2)[-1]['status'] == 'created'

    [change] = await Wikis.get_changes_by_job_id(job.id)
    assert change.action == 'create' and change.before is None and change.actor == ACTOR
    note = await Notes.get_note_by_id(change.note_id)
    assert note.title == 'PostgreSQL'
    assert note.folder_id == world['sub'].id  # the path's directory names an existing subfolder
    assert note.user_id == dana.id
    assert note.data['content']['md'] == 'PostgreSQL ist eine [[Datenbank]].\n'

    concept = await Wikis.get_concept_by_note_id(note.id)
    assert concept.path == 'datenbanken/postgresql'
    assert concept.type == 'Konzept'
    assert concept.description == 'Relationale Datenbank.'
    assert concept.sources == [{'resource': 'https://www.postgresql.org/docs/'}]
    # The agent cannot claim a verification; generated names the agent.
    assert concept.verified is None
    assert concept.generated['by'] == ACTOR
    okf.parse_timestamp(concept.generated['at'])
    assert change.after['concept']['path'] == 'datenbanken/postgresql'

    [entry] = await Wikis.get_log_by_wiki_id(world['wiki'].id)
    assert entry.kind == 'Ingest' and entry.actor == ACTOR and entry.note_ids == [note.id]
    world['postgres'] = note


async def test_read_renders_okf_frontmatter(world):
    ws = WikiWorkspace(world['wiki'], world['erik'], actor=ACTOR)
    page = await ws.read('datenbanken/postgresql.md')
    doc = okf.Document.parse(page['content'])
    assert doc.data['type'] == 'Konzept'
    assert doc.data['title'] == 'PostgreSQL'
    assert doc.data['generated']['by'] == ACTOR
    assert doc.body == 'PostgreSQL ist eine [[Datenbank]].\n'
    # By title and by id as well.
    assert (await ws.read('PostgreSQL'))['id'] == world['postgres'].id
    assert (await ws.read(world['postgres'].id))['path'] == 'datenbanken/postgresql'


async def test_update_merges_frontmatter_and_undo_restores(world):
    dana = world['dana']
    model = ScriptedModel(
        [
            call(
                'wiki_write',
                path='datenbanken/postgresql',
                content='---\nstatus: draft\ndescription: null\ntags: [sql]\n---\nNeuer Text.\n',
            )
        ],
        [call('wiki_write', path='datenbanken/postgresql', content='Noch neuer.\n')],
        'ok',
    )
    job = await run(world, dana, model)
    assert job.status == 'succeeded'
    first, second = await Wikis.get_changes_by_job_id(job.id)
    assert first.action == 'update' and second.action == 'update'

    concept = await Wikis.get_concept_by_note_id(world['postgres'].id)
    assert concept.status == 'draft'
    assert concept.description is None  # null removes the key
    assert concept.type == 'Konzept'  # absent keys stay
    assert concept.extra == {'tags': ['sql']}
    note = await Notes.get_note_by_id(world['postgres'].id)
    assert note.data['content']['md'] == 'Noch neuer.\n'

    # Writing the same again is no change.
    ws = WikiWorkspace(world['wiki'], dana, actor=ACTOR)
    assert (await ws.write('datenbanken/postgresql', 'Noch neuer.\n'))['status'] == 'unchanged'
    assert ws.change_ids == []

    result = await undo_job(job.id, dana)
    assert len(result['reverted']) == 2 and result['skipped'] == []
    note = await Notes.get_note_by_id(world['postgres'].id)
    assert note.data['content']['md'] == 'PostgreSQL ist eine [[Datenbank]].\n'
    concept = await Wikis.get_concept_by_note_id(world['postgres'].id)
    assert concept.status is None and concept.description == 'Relationale Datenbank.' and concept.extra is None
    assert {c.status for c in await Wikis.get_changes_by_job_id(job.id)} == {'reverted'}
    reverts = [c for c in await Wikis.get_changes_by_note_id(world['postgres'].id) if c.action == 'revert']
    assert len(reverts) == 2 and reverts[0].actor == f'human:{dana.id}'


async def test_undo_conflict_when_note_changed_since(world):
    dana = world['dana']
    ws = WikiWorkspace(world['wiki'], dana, actor=ACTOR)
    await ws.write('datenbanken/postgresql', 'Vom Agenten.\n')
    change = await Wikis.get_change_by_id(ws.change_ids[0])
    await Notes.update_note_by_id(
        world['postgres'].id, NoteUpdateForm(data={'content': {'md': 'Von Hand.\n'}}, page_id='main')
    )
    with pytest.raises(UndoConflict):
        await undo_change(change, dana)
    with pytest.raises(PermissionError):
        await undo_change(change, world['erik'])  # may read, not write
    await undo_change(change, dana, force=True)
    note = await Notes.get_note_by_id(world['postgres'].id)
    assert note.data['content']['md'] == 'PostgreSQL ist eine [[Datenbank]].\n'
    with pytest.raises(ValueError):
        await undo_change(await Wikis.get_change_by_id(change.id), dana)


async def test_undo_create_deletes_the_page(world):
    ws = WikiWorkspace(world['wiki'], world['fritz'], actor=ACTOR)
    result = await ws.write('Wegwerf', '---\ntitle: Wegwerf\n---\nKurz.\n')
    assert result['status'] == 'created' and result['path'] == 'wegwerf'
    note = await Notes.get_note_by_id(result['id'])
    assert note.folder_id == world['root'].id and note.user_id == world['fritz'].id
    await undo_change(await Wikis.get_change_by_id(ws.change_ids[0]), world['fritz'])
    assert await Notes.get_note_by_id(result['id']) is None
    assert await Wikis.get_concept_by_note_id(result['id']) is None


# --------------------------------------------------------------------------- rights


async def test_tools_only_see_readable_notes_of_the_wiki(world):
    dana, erik, gina = world['dana'], world['erik'], world['gina']
    secret = await new_note(dana, 'Geheimplan', 'Streng geheim: Kaffee.', world['root'])
    # Readable by Erik only through a direct grant; Dana keeps the folder private for others.
    await AccessGrants.set_access_grants('folder', world['root'].id, share_with(world['fritz'], 'write'))
    shared = await new_note(dana, 'Geteilt', 'Kaffee für alle.', world['root'], grants=share_with(erik))
    outside = await new_note(erik, 'Draußen', 'Kaffee außerhalb.', world['outside'])
    try:
        ws = WikiWorkspace(world['wiki'], erik, actor=ACTOR)
        titles = {p['title'] for p in (await ws.index())['pages']}
        assert 'Geteilt' in titles
        assert 'Geheimplan' not in titles and 'PostgreSQL' not in titles and 'Draußen' not in titles
        found = {r['title'] for r in (await ws.search('Kaffee'))['results']}
        assert found == {'Geteilt'}
        assert await call_tool(ws, 'wiki_read', {'page': secret.id}) == {'error': f'page not found: {secret.id}'}
        assert 'error' in await call_tool(ws, 'wiki_read', {'page': 'datenbanken/postgresql'})
        # Erik may read the shared note, not write it.
        denied = await call_tool(ws, 'wiki_write', {'path': shared.id, 'content': 'Überschrieben.'})
        assert denied == {'error': f'no write access to page: {shared.id}'}
        # Nor create in a folder he cannot write to; an unreadable path is not given away either.
        assert 'error' in await call_tool(ws, 'wiki_write', {'path': 'neu', 'content': 'x'})
        assert await call_tool(ws, 'wiki_write', {'path': 'datenbanken/postgresql', 'content': 'x'}) == {
            'error': 'page cannot be created: datenbanken/postgresql'
        }
        assert ws.change_ids == []

        gina_ws = WikiWorkspace(world['wiki'], gina, actor=ACTOR)
        assert (await gina_ws.index())['pages'] == []
        assert (await Notes.get_note_by_id(shared.id)).data['content']['md'] == 'Kaffee für alle.'
    finally:
        await AccessGrants.set_access_grants(
            'folder', world['root'].id, share_with(erik) + share_with(world['fritz'], 'write')
        )
        for note in (secret, shared, outside):
            await Notes.delete_note_by_id(note.id)


async def test_query_jobs_are_read_only(world):
    model = ScriptedModel(
        [call('wiki_write', path='x', content='y')],
        [call('wiki_search', query='PostgreSQL')],
        'PostgreSQL steht in [[PostgreSQL]].',
    )
    job = await run(world, world['erik'], model, kind='query', prompt='Was ist PostgreSQL?')
    assert job.status == 'succeeded'
    assert {t['function']['name'] for t in model.forms[0]['tools']} == {'wiki_index', 'wiki_search', 'wiki_read'}
    assert model.tool_results(1) == [{'error': 'wiki_write is not available in this job'}]
    assert model.tool_results(2)[-1]['results'][0]['title'] == 'PostgreSQL'
    assert job.result['changes'] == []


# --------------------------------------------------------------------------- limits and cancel


async def test_step_limit(world):
    await Wikis.set_setting('max_steps', 3)
    model = ScriptedModel(*[[call('wiki_index')] for _ in range(10)])
    job = await run(world, world['dana'], model)
    assert job.status == 'failed' and job.result['stop_reason'] == 'max_steps'
    assert len(model.forms) == 3


async def test_token_limit(world):
    await Wikis.set_setting('max_tokens', 1000)
    model = ScriptedModel(*[[call('wiki_index')] for _ in range(10)], tokens=300)
    job = await run(world, world['dana'], model)
    assert job.status == 'failed' and job.result['stop_reason'] == 'max_tokens'
    assert len(model.forms) == 2 and job.usage['total_tokens'] == 1200


async def test_page_limit(world):
    await Wikis.set_setting('max_pages_per_ingest', 1)
    ws = WikiWorkspace(world['wiki'], world['dana'], actor=ACTOR, config={'max_pages_per_job': 1})
    first = await call_tool(ws, 'wiki_write', {'path': 'eins', 'content': 'a'})
    assert first['status'] == 'created'
    assert (await call_tool(ws, 'wiki_write', {'path': 'eins', 'content': 'b'}))['status'] == 'updated'
    assert await call_tool(ws, 'wiki_write', {'path': 'zwei', 'content': 'c'}) == {
        'error': 'page limit of this job reached'
    }
    await Notes.delete_note_by_id(first['id'])


async def test_model_error_fails_the_job_but_keeps_changes(world):
    async def boom():
        raise RuntimeError('Ollama nicht erreichbar')

    model = ScriptedModel([call('wiki_write', path='Fehlerfall', content='Text.')], boom)
    job = await run(world, world['dana'], model)
    assert job.status == 'failed' and job.result['stop_reason'] == 'error'
    assert 'Ollama' in job.result['error']
    [change] = await Wikis.get_changes_by_job_id(job.id)
    # Without a log call, the runtime writes one entry for the changes.
    entries = await Wikis.get_log_by_wiki_id(world['wiki'].id)
    assert any(e.kind == 'Ingest' and e.actor == ACTOR and e.text.startswith('1 page(s) changed') for e in entries)
    assert change.note_id in job.result['pages']
    await undo_job(job.id, world['dana'])


async def test_cancel_while_waiting_for_the_model(world):
    started = asyncio.Event()

    async def slow():
        started.set()
        await asyncio.sleep(30)
        return 'zu spät'

    model = ScriptedModel(slow)
    job = await runtime.create_job(world['wiki'], world['dana'], 'ingest', 'Langsam.')
    task = await runtime.launch(None, job, world['dana'], completion=model)
    await asyncio.wait_for(started.wait(), 5)
    assert job.id in runtime.running_job_ids()
    cancelled = await runtime.cancel_job(job.id)
    assert cancelled.status == 'cancelled' and cancelled.result['stop_reason'] == 'cancelled'
    await task
    assert job.id not in runtime.running_job_ids()


async def test_cancel_queued_job_and_limits_on_create(world):
    job = await runtime.create_job(world['wiki'], world['dana'], 'lint', 'Prüfen.')
    assert (await runtime.cancel_job(job.id)).status == 'cancelled'
    # A cancelled job does not start any more.
    model = ScriptedModel('nie')
    assert (await runtime.run_job(None, job.id, world['dana'], completion=model)).status == 'cancelled'
    assert model.forms == []

    with pytest.raises(ValueError):
        await runtime.create_job(world['wiki'], world['dana'], 'export', 'x')
    with pytest.raises(ValueError):
        await runtime.create_job(world['wiki'], world['dana'], 'ingest', '')
    await Wikis.set_setting('allowed_models', ['anderes-modell'])
    with pytest.raises(ValueError):
        await runtime.create_job(world['wiki'], world['dana'], 'ingest', 'x')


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


async def test_http_start_job_list_and_undo(world, monkeypatch):
    model = ScriptedModel([call('wiki_write', path='Http-Seite', content='Per API.')], 'fertig')
    monkeypatch.setattr(runtime, 'default_completion', lambda: model)
    wiki_id = world['wiki'].id

    # Erik may only read: a write job is refused, a query is fine.
    erik = Caller(world['erik'])
    assert (await erik('POST', f'/{wiki_id}/jobs', json={'kind': 'ingest', 'prompt': 'x'})).status_code == 403
    assert (await Caller(world['gina'])('GET', f'/{wiki_id}/jobs')).status_code == 404

    fritz = Caller(world['fritz'])
    response = await fritz('POST', f'/{wiki_id}/jobs', json={'kind': 'ingest', 'prompt': 'Bitte anlegen.'})
    assert response.status_code == 202, response.text
    job_id = response.json()['id']
    for _ in range(100):
        job = (await fritz('GET', f'/{wiki_id}/jobs/{job_id}')).json()
        if job['status'] not in ('queued', 'running'):
            break
        await asyncio.sleep(0.05)
    assert job['status'] == 'succeeded', job
    [change] = job['changes']
    assert change['action'] == 'create'
    assert job_id in {j['id'] for j in (await fritz('GET', f'/{wiki_id}/jobs')).json()}

    # Erik can read the new page (folder grant), so he sees the change; Gina sees nothing.
    assert change['id'] in {c['id'] for c in (await erik('GET', f'/{wiki_id}/changes')).json()}
    assert (await erik('POST', f'/{wiki_id}/changes/{change["id"]}/undo')).status_code == 403

    undone = await fritz('POST', f'/{wiki_id}/changes/{change["id"]}/undo')
    assert undone.status_code == 200, undone.text
    assert await Notes.get_note_by_id(change['note_id']) is None
    assert (await fritz('POST', f'/{wiki_id}/changes/{change["id"]}/undo')).status_code == 400
    # The deleted page's history stays visible to whoever made it, not to others.
    assert change['id'] in {c['id'] for c in (await fritz('GET', f'/{wiki_id}/changes')).json()}
    assert change['id'] not in {c['id'] for c in (await erik('GET', f'/{wiki_id}/changes')).json()}
