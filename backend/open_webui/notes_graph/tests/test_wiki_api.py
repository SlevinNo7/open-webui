"""Setting up and configuring wikis: API, folder rights, global settings (fork:notes-graph)."""

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from open_webui.models.access_grants import AccessGrants
from open_webui.models.folders import FolderForm, Folders
from open_webui.models.groups import GroupForm, Groups
from open_webui.notes_graph.router import router
from open_webui.notes_graph.wiki.models import WikiJobForm, WikiLogForm, Wikis
from open_webui.notes_graph.wiki.settings import DEFAULT_INSTRUCTIONS, WikiGlobalSettings, effective_config
from open_webui.utils.auth import get_admin_user, get_verified_user

pytestmark = pytest.mark.asyncio(loop_scope='session')

BASE = '/api/v1/notes-graph/wiki'


def share_with(user, permission='read'):
    return [{'principal_type': 'user', 'principal_id': user.id, 'permission': permission}]


class Client:
    """Calls the API; ``as_(user)`` gives a caller bound to one user."""

    def __init__(self):
        self.app = FastAPI()
        self.app.include_router(router, prefix='/api/v1/notes-graph')

    def as_(self, user):
        return Caller(self.app, user)


class Caller:
    def __init__(self, app, user):
        self.app = app
        self.user = user

    async def request(self, method, path, **kwargs):
        from fastapi import HTTPException

        def current_admin():
            if self.user.role != 'admin':
                raise HTTPException(status_code=401)
            return self.user

        self.app.dependency_overrides[get_verified_user] = lambda: self.user
        self.app.dependency_overrides[get_admin_user] = current_admin
        async with AsyncClient(transport=ASGITransport(app=self.app), base_url='http://test') as client:
            return await client.request(method, f'{BASE}{path}', **kwargs)

    async def get(self, path):
        return await self.request('GET', path)

    async def post(self, path, json=None):
        return await self.request('POST', path, json=json if json is not None else {})

    async def delete(self, path):
        return await self.request('DELETE', path)


@pytest_asyncio.fixture(loop_scope='session')
async def api():
    return Client()


@pytest_asyncio.fixture(loop_scope='session', autouse=True)
async def reset_settings():
    for key in WikiGlobalSettings.model_fields:
        await Wikis.delete_setting(key)
    yield
    for key in WikiGlobalSettings.model_fields:
        await Wikis.delete_setting(key)


@pytest_asyncio.fixture(loop_scope='session')
async def world(make_user):
    """Dana owns a project folder (with a subfolder) and a private folder.

    Erik may read the project, Fritz may write to it, Gina sees nothing. Admin is an admin.
    """
    from open_webui.models.users import Users

    dana = await make_user('dana')
    erik = await make_user('erik')
    fritz = await make_user('fritz')
    gina = await make_user('gina')
    admin = await make_user('admin')
    admin = await Users.update_user_role_by_id(admin.id, 'admin')

    project = await Folders.insert_new_folder(dana.id, FolderForm(name='Projekt'))
    child = await Folders.insert_new_folder(dana.id, FolderForm(name='Kapitel'), parent_id=project.id)
    grandchild = await Folders.insert_new_folder(dana.id, FolderForm(name='Abschnitt'), parent_id=child.id)
    private = await Folders.insert_new_folder(dana.id, FolderForm(name='Privat'))
    await AccessGrants.set_access_grants('folder', project.id, share_with(erik) + share_with(fritz, 'write'))
    return locals()


async def test_create_with_defaults_and_read(api, world):
    response = await api.as_(world['dana']).post('/create', {'folder_id': world['project'].id})
    assert response.status_code == 200, response.text
    wiki = response.json()
    assert wiki['name'] == 'Projekt'
    assert wiki['folder_name'] == 'Projekt'
    assert wiki['permission'] == 'write'
    config = wiki['config']
    assert config['autonomy'] == 'autonomous'
    assert config['instructions'] == DEFAULT_INSTRUCTIONS
    assert config['export'] == {
        'include_drafts': True,
        'include_deprecated': True,
        'include_references': False,
        'link_style': 'relative',
    }
    # Written out in full, so other steps can read wiki.config without the defaults.
    stored = (await Wikis.get_wiki_by_id(wiki['id'])).config
    assert stored['instructions'] == DEFAULT_INSTRUCTIONS
    assert stored['export']['link_style'] == 'relative'
    assert stored['autonomy'] == 'autonomous'

    # Reader and writer see it, with their permission; an outsider does not.
    erik = (await api.as_(world['erik']).get(f'/{wiki["id"]}')).json()
    assert erik['permission'] == 'read'
    assert (await api.as_(world['fritz']).get(f'/{wiki["id"]}')).json()['permission'] == 'write'
    assert (await api.as_(world['gina']).get(f'/{wiki["id"]}')).status_code == 404

    listed = {item['id']: item for item in (await api.as_(world['erik']).get('/')).json()}
    assert listed[wiki['id']]['permission'] == 'read'
    assert wiki['id'] not in {item['id'] for item in (await api.as_(world['gina']).get('/')).json()}

    # Subfolders belong to the wiki.
    by_folder = (await api.as_(world['erik']).get(f'/folder/{world["grandchild"].id}')).json()
    assert by_folder['id'] == wiki['id']
    assert (await api.as_(world['dana']).get(f'/folder/{world["private"].id}')).json() is None
    assert (await api.as_(world['gina']).get(f'/folder/{world["child"].id}')).status_code == 404

    world['wiki'] = wiki


async def test_no_nested_or_duplicate_wikis(api, world):
    if 'wiki' not in world:
        await test_create_with_defaults_and_read(api, world)
    dana = api.as_(world['dana'])
    assert (await dana.post('/create', {'folder_id': world['project'].id})).status_code == 409
    assert (await dana.post('/create', {'folder_id': world['grandchild'].id})).status_code == 409


async def test_parent_of_a_wiki_cannot_become_one(api, world, make_user):
    owner = await make_user('owner')
    top = await Folders.insert_new_folder(owner.id, FolderForm(name='Oben'))
    below = await Folders.insert_new_folder(owner.id, FolderForm(name='Unten'), parent_id=top.id)
    client = api.as_(owner)
    assert (await client.post('/create', {'folder_id': below.id, 'name': 'Unten-Wiki'})).status_code == 200
    response = await client.post('/create', {'folder_id': top.id})
    assert response.status_code == 409
    assert 'subfolder' in response.json()['detail']


async def test_create_needs_write_access(api, world, make_user):
    erik = api.as_(world['erik'])
    other = await Folders.insert_new_folder(world['dana'].id, FolderForm(name='Lesen'))
    await AccessGrants.set_access_grants('folder', other.id, share_with(world['erik']))
    assert (await erik.post('/create', {'folder_id': other.id})).status_code == 403
    assert (await api.as_(world['gina']).post('/create', {'folder_id': other.id})).status_code == 404
    assert (await erik.post('/create', {'folder_id': 'no-such-folder'})).status_code == 404


async def test_create_with_name_and_config(api, world, make_user):
    owner = await make_user('owner')
    folder = await Folders.insert_new_folder(owner.id, FolderForm(name='Forschung'))
    response = await api.as_(owner).post(
        '/create',
        {
            'folder_id': folder.id,
            'name': '  Mein   Wiki ',
            'config': {
                'autonomy': 'suggest',
                'types': ['Paper', ' Paper', '', 'Autor'],
                'export': {'link_style': 'root'},
                'stale_after_days': 90,
            },
        },
    )
    assert response.status_code == 200, response.text
    wiki = response.json()
    assert wiki['name'] == 'Mein Wiki'
    assert wiki['config']['autonomy'] == 'suggest'
    assert wiki['config']['types'] == ['Paper', 'Autor']
    assert wiki['config']['export']['link_style'] == 'root'
    assert wiki['config']['export']['include_drafts'] is True
    assert wiki['config']['stale_after_days'] == 90

    bad = await api.as_(owner).post('/create', {'folder_id': folder.id, 'config': {'autonomy': 'yolo'}})
    assert bad.status_code == 422
    unknown = await api.as_(owner).post('/create', {'folder_id': folder.id, 'config': {'colour': 'red'}})
    assert unknown.status_code == 422


async def test_update_config_and_rights(api, world):
    if 'wiki' not in world:
        await test_create_with_defaults_and_read(api, world)
    wiki_id = world['wiki']['id']

    assert (await api.as_(world['erik']).post(f'/{wiki_id}/update', {'name': 'X'})).status_code == 403
    assert (await api.as_(world['gina']).post(f'/{wiki_id}/update', {'name': 'X'})).status_code == 404

    fritz = api.as_(world['fritz'])
    response = await fritz.post(
        f'/{wiki_id}/update',
        {
            'name': 'Projektwiki',
            'config': {
                'description': 'Alles zum Projekt',
                'license': 'CC-BY-4.0',
                'lint_schedule': 'weekly',
                'export': {'include_drafts': False},
            },
        },
    )
    assert response.status_code == 200, response.text
    config = response.json()['config']
    assert response.json()['name'] == 'Projektwiki'
    assert config['description'] == 'Alles zum Projekt'
    assert config['lint_schedule'] == 'weekly'
    assert config['export'] == {
        'include_drafts': False,
        'include_deprecated': True,
        'include_references': False,
        'link_style': 'relative',
    }

    # None resets a key to its default; the other keys stay.
    response = await fritz.post(f'/{wiki_id}/update', {'config': {'license': None, 'export': {'include_drafts': None}}})
    config = response.json()['config']
    assert config['license'] is None
    assert config['export']['include_drafts'] is True
    assert config['description'] == 'Alles zum Projekt'
    stored = (await Wikis.get_wiki_by_id(wiki_id)).config
    assert 'license' not in stored

    assert (await fritz.post(f'/{wiki_id}/update', {'name': '   '})).status_code == 400
    assert (await fritz.post(f'/{wiki_id}/update', {'config': {'stale_after_days': 0}})).status_code == 422


async def test_other_steps_keys_survive(api, world, make_user):
    """Keys stored by later steps (unknown here) are kept and returned."""
    owner = await make_user('owner')
    folder = await Folders.insert_new_folder(owner.id, FolderForm(name='Erweitert'))
    wiki = (await api.as_(owner).post('/create', {'folder_id': folder.id})).json()
    from open_webui.notes_graph.wiki.models import WikiUpdateForm

    await Wikis.update_wiki_by_id(wiki['id'], WikiUpdateForm(config={'x-agent': {'temperature': 0.2}}))
    response = await api.as_(owner).post(f'/{wiki["id"]}/update', {'config': {'description': 'd'}})
    assert response.json()['config']['x-agent'] == {'temperature': 0.2}


async def test_broken_stored_values_fall_back_to_defaults():
    config = effective_config({'autonomy': 'yolo', 'description': 'ok'}, WikiGlobalSettings(default_model='m1'))
    assert config.autonomy == 'autonomous'
    assert config.description == 'ok'
    assert config.model == 'm1'


async def test_delete_only_owner_creator_or_admin(api, world, make_user):
    owner = await make_user('owner')
    writer = await make_user('writer')
    folder = await Folders.insert_new_folder(owner.id, FolderForm(name='Weg damit'))
    await AccessGrants.set_access_grants('folder', folder.id, share_with(writer, 'write'))
    wiki = (await api.as_(owner).post('/create', {'folder_id': folder.id})).json()
    job = await Wikis.insert_new_job(wiki['id'], owner.id, WikiJobForm(kind='lint'))
    await Wikis.insert_new_log_entry(wiki['id'], WikiLogForm(kind='Setup', text='angelegt'))

    assert (await api.as_(writer).delete(f'/{wiki["id"]}/delete')).status_code == 403
    assert (await api.as_(world['gina']).delete(f'/{wiki["id"]}/delete')).status_code == 404
    assert (await api.as_(owner).delete(f'/{wiki["id"]}/delete')).status_code == 200
    assert await Wikis.get_wiki_by_id(wiki['id']) is None
    assert await Wikis.get_job_by_id(job.id) is None
    assert await Folders.get_folder_by_id(folder.id) is not None

    # A writer who set up the wiki may delete it; so may an admin.
    second = (await api.as_(writer).post('/create', {'folder_id': folder.id})).json()
    assert (await api.as_(writer).delete(f'/{second["id"]}/delete')).status_code == 200
    third = (await api.as_(owner).post('/create', {'folder_id': folder.id})).json()
    assert (await api.as_(world['admin']).delete(f'/{third["id"]}/delete')).status_code == 200


async def test_admin_settings(api, world):
    assert (await api.as_(world['dana']).get('/settings')).status_code == 401
    admin = api.as_(world['admin'])
    defaults = (await admin.get('/settings')).json()
    assert defaults['enabled'] is True and defaults['max_pages_per_ingest'] == 15

    response = await admin.post('/settings', {'allowed_models': ['m1', 'm2'], 'default_model': 'm2', 'max_steps': 10})
    assert response.status_code == 200, response.text
    assert (await admin.get('/settings')).json()['max_steps'] == 10
    assert (await admin.get('/settings')).json()['enabled'] is True

    assert (await admin.post('/settings', {'default_model': 'm3'})).status_code == 400
    assert (await admin.post('/settings', {'max_steps': 0})).status_code == 400
    assert (await admin.post('/settings', {'nope': 1})).status_code == 400

    config = (await api.as_(world['dana']).get('/config')).json()
    assert config['available'] is True
    assert config['allowed_models'] == ['m1', 'm2']
    assert config['defaults']['autonomy'] == 'autonomous'


async def test_models_must_be_allowed(api, world, make_user):
    admin = api.as_(world['admin'])
    await admin.post('/settings', {'allowed_models': ['m1', 'm2'], 'default_model': 'm1'})
    owner = await make_user('owner')
    folder = await Folders.insert_new_folder(owner.id, FolderForm(name='Modelle'))
    client = api.as_(owner)
    assert (await client.post('/create', {'folder_id': folder.id, 'config': {'model': 'm9'}})).status_code == 400
    wiki = (await client.post('/create', {'folder_id': folder.id})).json()
    # No model set: the admin's default model.
    assert wiki['config']['model'] is None
    assert wiki['model'] == 'm1'
    updated = (await client.post(f'/{wiki["id"]}/update', {'config': {'model': 'm2'}})).json()
    assert updated['config']['model'] == 'm2' and updated['model'] == 'm2'
    assert (await client.post(f'/{wiki["id"]}/update', {'config': {'model': 'm9'}})).status_code == 400


async def test_feature_switch_and_groups(api, world, make_user):
    admin = api.as_(world['admin'])
    owner = await make_user('owner')
    folder = await Folders.insert_new_folder(owner.id, FolderForm(name='Gesperrt'))

    await admin.post('/settings', {'enabled': False})
    assert (await api.as_(owner).post('/create', {'folder_id': folder.id})).status_code == 403
    assert (await api.as_(owner).get('/')).status_code == 403
    assert (await api.as_(owner).get('/config')).json()['available'] is False

    group = await Groups.insert_new_group(world['admin'].id, GroupForm(name='Wiki-Leute', description=''))
    response = await admin.post('/settings', {'enabled': True, 'access': 'groups', 'group_ids': [group.id]})
    assert response.status_code == 200, response.text
    assert (await api.as_(owner).get('/')).status_code == 403
    response = await api.as_(world['admin']).get('/')
    assert response.status_code == 200, (response.text, world['admin'].role)

    await Groups.add_users_to_group(group.id, [owner.id])
    assert (await api.as_(owner).get('/')).status_code == 200
    assert (await api.as_(owner).post('/create', {'folder_id': folder.id})).status_code == 200


async def test_subscribing_a_knowledge_base_stores_when(api, world):
    if 'wiki' not in world:
        await test_create_with_defaults_and_read(api, world)
    wiki_id = world['wiki']['id']
    dana = api.as_(world['dana'])
    response = await dana.post(f'/{wiki_id}/update', {'config': {'knowledge_ids': ['kb-a']}})
    assert response.status_code == 200, response.text
    since = (await Wikis.get_wiki_by_id(wiki_id)).config['knowledge_since']
    assert set(since) == {'kb-a'}

    # Another change keeps the time; unsubscribing removes it.
    await dana.post(f'/{wiki_id}/update', {'config': {'knowledge_ids': ['kb-a', 'kb-b']}})
    stored = (await Wikis.get_wiki_by_id(wiki_id)).config['knowledge_since']
    assert stored['kb-a'] == since['kb-a'] and 'kb-b' in stored
    await dana.post(f'/{wiki_id}/update', {'config': {'knowledge_ids': None}})
    assert (await Wikis.get_wiki_by_id(wiki_id)).config['knowledge_since'] == {}
