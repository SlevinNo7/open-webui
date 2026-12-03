"""Lint of the LLM wiki: rule checks, lint jobs, report page and schedule (fork:notes-graph)."""

import asyncio
import json
import time
import uuid

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from open_webui.models.access_grants import AccessGrants
from open_webui.models.folders import FolderForm, Folders
from open_webui.models.notes import NoteForm, Notes
from open_webui.notes_graph import okf
from open_webui.notes_graph.wiki.agent import runtime
from open_webui.notes_graph.wiki.agent.workspace import WikiWorkspace, undo_job
from open_webui.notes_graph.wiki.lint import checks, runner, scheduler
from open_webui.notes_graph.wiki.models import WikiConceptForm, WikiForm, Wikis, WikiUpdateForm
from open_webui.notes_graph.wiki.settings import WikiGlobalSettings

pytestmark = pytest.mark.asyncio(loop_scope='session')

MODEL = 'llama3.1:8b'
DAY = 24 * 3600


def share_with(user, permission='read'):
    # A write grant comes with a read grant, as the sharing dialog sets them.
    permissions = ['read', 'write'] if permission == 'write' else ['read']
    return [{'principal_type': 'user', 'principal_id': user.id, 'permission': p} for p in permissions]


class ScriptedModel:
    def __init__(self, *steps):
        self.steps = list(steps)
        self.forms = []

    async def __call__(self, request, form, user):
        self.forms.append(json.loads(json.dumps(form)))
        step = self.steps.pop(0) if self.steps else 'Fertig.'
        message = (
            {'role': 'assistant', 'content': step}
            if isinstance(step, str)
            else {'role': 'assistant', 'content': '', 'tool_calls': step}
        )
        return {'choices': [{'index': 0, 'message': message}], 'usage': {'prompt_tokens': 1, 'completion_tokens': 1}}


@pytest_asyncio.fixture(loop_scope='session', autouse=True)
async def reset_settings():
    for key in list(WikiGlobalSettings.model_fields) + [scheduler.LOCK_KEY]:
        await Wikis.delete_setting(key)
    yield
    for key in list(WikiGlobalSettings.model_fields) + [scheduler.LOCK_KEY]:
        await Wikis.delete_setting(key)


async def make_user(name):
    from open_webui.models.users import Users

    user_id = str(uuid.uuid4())
    return await Users.insert_new_user(user_id, name, f'{user_id}@example.com', role='user')


async def make_wiki(owner, name, config=None):
    root = await Folders.insert_new_folder(owner.id, FolderForm(name=name))
    wiki = await Wikis.insert_new_wiki(owner.id, WikiForm(root_folder_id=root.id, name=name, config=config or {}))
    return wiki, root


@pytest_asyncio.fixture(loop_scope='session', scope='module')
async def world():
    """Hanna owns the wiki 'Pflege', Ida may read it, Jonas may write."""
    hanna = await make_user('hanna')
    ida = await make_user('ida')
    jonas = await make_user('jonas')
    kai = await make_user('kai')
    wiki, root = await make_wiki(hanna, 'Pflege', {'model': MODEL})
    await AccessGrants.set_access_grants('folder', root.id, share_with(ida) + share_with(jonas, 'write'))
    ws = WikiWorkspace(wiki, hanna, actor='human:hanna')
    await ws.write('alpha', '---\ntype: Konzept\ndescription: Erste Seite.\n---\nAlpha nutzt [[Beta]] und [[Fehlt]].')
    await ws.write('beta', '---\ntype: Konzept\ndescription: Zweite Seite.\n---\nBeta gehört zu [[Alpha]].')
    await ws.write('gamma', '---\ntype: Konzept\ndescription: Alt.\nstatus: deprecated\n---\nGamma ist alt.')
    await ws.write(
        'delta',
        '---\ntype: Konzept\ndescription: Abgelaufen.\nstale_after: 2020-01-01\n---\nDelta erwähnt Beta ohne Link.',
    )
    await ws.write('epsilon', '---\ntype: Konzept\n---\nEpsilon verweist auf [[Delta]] und [[Alpha]].')
    await ws.write(
        'zeta', '---\ntype: Konzept\ndescription: Ersetzt.\nstatus: deprecated\nsuperseded_by: nirgendwo.md\n---\nZ.'
    )
    plain = await Notes.insert_new_note(
        hanna.id, NoteForm(title='Lose Notiz', data={'content': {'md': 'Ohne Frontmatter.'}}, folder_id=root.id)
    )
    # Beta was verified a year ago and changed since; Alpha was verified after its last change.
    beta = await Wikis.get_concept_by_path(wiki.id, 'beta')
    alpha = await Wikis.get_concept_by_path(wiki.id, 'alpha')
    await Wikis.upsert_concept(
        wiki.id,
        beta.note_id,
        WikiConceptForm(
            verified=[{'by': 'human:hanna', 'at': okf.format_timestamp(time.time() - 365 * DAY)}],
            generated={'by': 'human:hanna', 'at': okf.format_timestamp(time.time() - 400 * DAY)},
        ),
    )
    await Wikis.upsert_concept(
        wiki.id,
        alpha.note_id,
        WikiConceptForm(
            verified=[{'by': 'human:hanna', 'at': okf.format_timestamp(time.time() + 60)}],
            generated={'by': 'human:hanna', 'at': okf.format_timestamp(time.time() - DAY)},
        ),
    )
    return locals()


def codes(report, title):
    return {i['code'] for i in report['issues'] if i['title'] == title}


# --------------------------------------------------------------------------- rule checks


async def test_rule_checks_find_the_problems(world):
    report = await checks.run_checks(world['wiki'], world['hanna'])
    assert report['pages'] == 7
    assert 'broken-wikilink' in codes(report, 'Alpha')
    [broken] = [i for i in report['issues'] if i['code'] == 'broken-wikilink']
    assert broken['target'] == 'Fehlt'
    assert 'deprecated-without-successor' in codes(report, 'Gamma')
    assert 'stale' in codes(report, 'Delta')
    assert 'superseded-by-missing' in codes(report, 'Zeta')
    assert 'no-description' in codes(report, 'Epsilon')
    assert 'not-a-concept' in codes(report, 'Lose Notiz')
    assert 'changed-since-verified' in codes(report, 'Beta')
    assert 'changed-since-verified' not in codes(report, 'Alpha')
    # Epsilon and Zeta have no incoming links; deprecated Gamma is no orphan; Alpha and Beta link each other.
    orphans = {i['title'] for i in report['issues'] if i['code'] == 'orphan'}
    assert {'Epsilon', 'Lose Notiz'} <= orphans
    assert not orphans & {'Alpha', 'Beta', 'Delta', 'Gamma'}
    mentions = [i for i in report['issues'] if i['code'] == 'unlinked-mention']
    assert {(i['title'], i['target']) for i in mentions} >= {('Delta', 'Beta')}
    assert ('Alpha', 'Beta') not in {(i['title'], i['target']) for i in mentions}
    assert report['counts']['warning'] >= 4
    # Sorted by severity.
    order = [checks.SEVERITY_ORDER[i['severity']] for i in report['issues']]
    assert order == sorted(order)


async def test_rule_checks_respect_note_rights(world):
    secret = await Notes.insert_new_note(
        world['hanna'].id,
        NoteForm(title='Geheim', data={'content': {'md': '[[Nirgends]]'}}, folder_id=world['root'].id),
    )
    try:
        await AccessGrants.set_access_grants('folder', world['root'].id, share_with(world['jonas'], 'write'))
        kai_report = await checks.run_checks(world['wiki'], world['kai'])
        assert kai_report['pages'] == 0 and kai_report['issues'] == []
        hanna_report = await checks.run_checks(world['wiki'], world['hanna'])
        assert 'Geheim' in {i['title'] for i in hanna_report['issues']}
        filtered = checks.filter_report(hanna_report, {world['plain'].id})
        assert {i['title'] for i in filtered['issues']} == {'Lose Notiz'}
        assert sum(filtered['counts'].values()) == len(filtered['issues'])
    finally:
        await AccessGrants.set_access_grants(
            'folder', world['root'].id, share_with(world['ida']) + share_with(world['jonas'], 'write')
        )
        await Notes.delete_note_by_id(secret.id)


# --------------------------------------------------------------------------- jobs


async def test_rule_lint_job_writes_report_page_and_log(world):
    wiki, hanna = world['wiki'], world['hanna']
    job = await runner.create_lint_job(wiki, hanna)
    assert job.kind == 'lint' and job.model is None and job.input == {'trigger': 'manual', 'ai': False}
    done = await runner.run_lint(None, job.id, hanna)
    assert done.status == 'succeeded', done.result
    result = done.result
    assert result['rules']['pages'] == 7
    page = result['report_page']
    assert page['path'] == checks.REPORT_PATH and result['changes'] == [page['change_id']]
    note = await Notes.get_note_by_id(page['id'])
    assert note.title == runner.REPORT_TITLE and note.folder_id == wiki.root_folder_id
    md = note.data['content']['md']
    assert '## Wikilinks ohne Ziel (1)' in md and 'Fehlt' in md and '[[Alpha]]' in md
    concept = await Wikis.get_concept_by_note_id(page['id'])
    assert concept.type == runner.REPORT_TYPE and concept.extra[checks.REPORT_MARK] is True
    assert concept.generated['by'] == checks.LINT_ACTOR
    [entry] = [e for e in await Wikis.get_log_by_wiki_id(wiki.id) if e.id == result['log_id']]
    assert entry.kind == 'Lint' and entry.actor == checks.LINT_ACTOR and entry.note_ids == [page['id']]

    # The report page is not checked itself and its links rescue no orphan.
    await asyncio.sleep(1.1)  # the report states the time to the second
    again = await runner.run_lint(None, (await runner.create_lint_job(wiki, hanna)).id, hanna)
    assert again.result['rules']['pages'] == 7
    assert again.result['report_page']['id'] == page['id'] and again.result['report_page']['status'] == 'updated'
    assert 'Epsilon' in {i['title'] for i in again.result['rules']['issues'] if i['code'] == 'orphan'}
    assert (await runner.latest_lint_job(wiki.id, finished_only=True)).id == again.id

    # The report page is a change of the job and can be undone.
    undone = await undo_job(again.id, hanna)
    assert len(undone['reverted']) == 1
    assert (await Notes.get_note_by_id(page['id'])).data['content']['md'] == md


async def test_ai_lint_job_passes_findings_and_keeps_answer(world):
    wiki, hanna = world['wiki'], world['hanna']
    answer = '## Widersprüche\n[[Alpha]] und [[Beta]] widersprechen sich.\n\n## Geändert\nKeine.'
    model = ScriptedModel(answer)
    job = await runner.create_lint_job(wiki, hanna, ai=True)
    assert job.model == MODEL and job.input['ai'] is True
    done = await runner.run_lint(None, job.id, hanna, completion=model)
    assert done.status == 'succeeded', done.result
    prompt = model.forms[0]['messages'][-1]['content']
    assert 'Fehlt' in prompt and '## Widersprüche' in prompt and 'wiki_write' in prompt  # autonomous
    assert done.result['answer'] == answer and done.result['rules']['pages'] == 7
    assert done.result['stop_reason'] == 'done' and done.result['trigger'] == 'manual'
    md = (await Notes.get_note_by_id(done.result['report_page']['id'])).data['content']['md']
    assert '# KI-Prüfung' in md and 'widersprechen sich' in md
    stored = await Wikis.get_job_by_id(job.id)
    assert stored.input['prompt'] == prompt


async def test_ai_lint_report_only_without_autonomy_and_model_errors(world):
    wiki = await Wikis.update_wiki_by_id(world['wiki'].id, WikiUpdateForm(config={'autonomy': 'suggest'}))
    try:
        model = ScriptedModel('Nichts gefunden.')
        job = await runner.create_lint_job(wiki, world['hanna'], ai=True)
        await runner.run_lint(None, job.id, world['hanna'], completion=model)
        assert 'Do not change any page' in model.forms[0]['messages'][-1]['content']
    finally:
        await Wikis.update_wiki_by_id(world['wiki'].id, WikiUpdateForm(config={'autonomy': None}))

    other, _ = await make_wiki(world['hanna'], 'Ohne Modell', {'lint_with_ai': True})
    with pytest.raises(runner.LintJobError):
        await runner.create_lint_job(other, world['hanna'], ai=True)
    # The wiki's own setting without a model falls back to the rule checks.
    job = await runner.create_lint_job(other, world['hanna'])
    assert job.input['ai'] is False and 'note' in job.input
    await Wikis.set_setting('allowed_models', ['anderes'])
    with pytest.raises(runner.LintJobError):
        await runner.create_lint_job(world['wiki'], world['hanna'], ai=True)


async def test_cancel_queued_lint_job(world):
    job = await runner.create_lint_job(world['wiki'], world['hanna'])
    assert (await runtime.cancel_job(job.id)).status == 'cancelled'
    assert (await runner.run_lint(None, job.id, world['hanna'])).status == 'cancelled'


# --------------------------------------------------------------------------- schedule


async def test_lease_is_held_by_one_worker():
    now = time.time_ns()
    lease = 60 * 1_000_000_000
    assert await scheduler.acquire_lease('a', now, lease)
    assert not await scheduler.acquire_lease('b', now + 1, lease)
    assert await scheduler.acquire_lease('a', now + 2, lease)  # renewal
    assert not await scheduler.acquire_lease('b', now + lease // 2, lease)
    # After the lease ran out, another worker takes over.
    assert await scheduler.acquire_lease('b', now + 2 * lease, lease)
    assert not await scheduler.acquire_lease('a', now + 2 * lease + 1, lease)
    await scheduler.release_lease('b')
    assert await scheduler.acquire_lease('a', now + 2 * lease + 2, lease)
    await scheduler.release_lease('a')


async def test_schedule_runs_due_wikis_as_the_schedule_owner(world):
    hanna, jonas = world['hanna'], world['jonas']
    wiki, root = await make_wiki(hanna, 'Geplant', {'lint_schedule': 'daily'})
    await AccessGrants.set_access_grants('folder', root.id, share_with(jonas, 'write'))
    await Wikis.update_wiki_by_id(wiki.id, WikiUpdateForm(config={scheduler.SCHEDULE_OWNER_KEY: jonas.id}))
    await Notes.insert_new_note(hanna.id, NoteForm(title='Seite', data={'content': {'md': 'Text.'}}, folder_id=root.id))
    wiki = await Wikis.get_wiki_by_id(wiki.id)

    now = time.time_ns()
    assert wiki.id in {w.id for w in await scheduler.due_wikis(now)}
    assert world['wiki'].id not in {w.id for w in await scheduler.due_wikis(now)}  # schedule off

    job_ids = await scheduler.run_due(None, now)
    [job_id] = [j for j in job_ids if (await Wikis.get_job_by_id(j)).wiki_id == wiki.id]
    for _ in range(100):
        job = await Wikis.get_job_by_id(job_id)
        if job.status not in ('queued', 'running'):
            break
        await asyncio.sleep(0.05)
    assert job.status == 'succeeded', job.result
    assert job.user_id == jonas.id and job.input['trigger'] == 'schedule'
    report_note = await Notes.get_note_by_id(job.result['report_page']['id'])
    assert report_note.user_id == jonas.id

    # Not due again until a day later; the admin's minimum interval stretches it.
    assert wiki.id not in {w.id for w in await scheduler.due_wikis(time.time_ns())}
    assert wiki.id in {w.id for w in await scheduler.due_wikis(time.time_ns() + 25 * scheduler.HOUR_NS)}
    await Wikis.set_setting('min_schedule_interval_hours', 48)
    assert wiki.id not in {w.id for w in await scheduler.due_wikis(time.time_ns() + 25 * scheduler.HOUR_NS)}
    state = await scheduler.schedule_state(wiki)
    assert state['interval_hours'] == 48 and state['owner_id'] == jonas.id
    assert state['next_run_at'] == job.created_at + 48 * scheduler.HOUR_NS
    await Wikis.set_setting('allow_schedules', False)
    assert await scheduler.due_wikis(time.time_ns() + 100 * scheduler.HOUR_NS) == []
    await Wikis.delete_setting('allow_schedules')
    await Wikis.delete_setting('min_schedule_interval_hours')

    # When the owner loses write access, a failed job says why and the clock moves on.
    await AccessGrants.set_access_grants('folder', root.id, share_with(jonas))
    later = time.time_ns() + 25 * scheduler.HOUR_NS
    job_ids = await scheduler.run_due(None, later)
    failed = [await Wikis.get_job_by_id(j) for j in job_ids]
    [failed] = [j for j in failed if j.wiki_id == wiki.id]
    assert failed.status == 'failed' and 'write access' in failed.result['error']
    assert wiki.id not in {w.id for w in await scheduler.due_wikis(time.time_ns())}


async def test_schedule_owner_changes():
    from open_webui.notes_graph.wiki.settings import WikiConfigPatch

    user = type('U', (), {'id': 'u1'})()
    assert scheduler.schedule_owner_changes(WikiConfigPatch(lint_schedule='weekly'), user) == {
        scheduler.SCHEDULE_OWNER_KEY: 'u1'
    }
    assert scheduler.schedule_owner_changes(WikiConfigPatch(lint_schedule='off'), user) == {}
    assert scheduler.schedule_owner_changes(WikiConfigPatch(description='x'), user) == {}
    assert scheduler.schedule_owner_changes(None, user) == {}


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


async def test_http_lint(world):
    wiki_id = world['wiki'].id
    ida, jonas, kai = Caller(world['ida']), Caller(world['jonas']), Caller(world['kai'])

    assert (await ida('POST', f'/{wiki_id}/lint', json={})).status_code == 403
    assert (await kai('GET', f'/{wiki_id}/lint/check')).status_code == 404
    check = await ida('GET', f'/{wiki_id}/lint/check')
    assert check.status_code == 200 and check.json()['pages'] == 7

    response = await jonas('POST', f'/{wiki_id}/lint', json={'ai': False})
    assert response.status_code == 202, response.text
    job_id = response.json()['id']
    for _ in range(100):
        latest = (await ida('GET', f'/{wiki_id}/lint/latest')).json()
        if latest and latest['id'] == job_id:
            break
        await asyncio.sleep(0.05)
    assert latest['id'] == job_id and latest['status'] == 'succeeded'
    assert latest['result']['rules']['counts']['warning'] >= 4
    assert latest['result']['report_page']['path'] == checks.REPORT_PATH

    schedule = (await ida('GET', f'/{wiki_id}/lint/schedule')).json()
    assert schedule['schedule'] == 'off' and schedule['active'] is False
    assert schedule['last_job']['id'] == job_id

    # Setting the schedule through the wiki API records who set it.
    updated = await jonas('POST', f'/{wiki_id}/update', json={'config': {'lint_schedule': 'weekly'}})
    assert updated.status_code == 200, updated.text
    assert (await Wikis.get_wiki_by_id(wiki_id)).config[scheduler.SCHEDULE_OWNER_KEY] == world['jonas'].id
    schedule = (await ida('GET', f'/{wiki_id}/lint/schedule')).json()
    assert schedule['active'] is True and schedule['interval_hours'] == 24 * 7
    await Wikis.update_wiki_by_id(wiki_id, WikiUpdateForm(config={'lint_schedule': None}))
