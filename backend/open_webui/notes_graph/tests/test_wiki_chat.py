"""Wikis in the chat: read-only wiki tools picked with '#' (fork:notes-graph)."""

import json
import types
import uuid

import pytest
import pytest_asyncio

from open_webui.models.access_grants import AccessGrants
from open_webui.models.folders import FolderForm, Folders
from open_webui.models.notes import NoteForm, Notes
from open_webui.notes_graph.wiki import chat
from open_webui.notes_graph.wiki.models import WikiConceptForm, WikiForm, Wikis
from open_webui.notes_graph.wiki.settings import WikiGlobalSettings

pytestmark = pytest.mark.asyncio(loop_scope='session')


async def make_user(name, role='user'):
    from open_webui.models.users import Users

    user_id = str(uuid.uuid4())
    return await Users.insert_new_user(user_id, name, f'{user_id}@example.com', role=role)


def share_with(user, permission='read'):
    return [{'principal_type': 'user', 'principal_id': user.id, 'permission': permission}]


def as_dict(user):
    return {'id': user.id, 'role': user.role, 'name': user.name}


def wiki_file(wiki_id, name='Wiki'):
    return {'type': 'wiki', 'id': wiki_id, 'name': name}


@pytest_asyncio.fixture(loop_scope='session', autouse=True)
async def reset_settings():
    for key in WikiGlobalSettings.model_fields:
        await Wikis.delete_setting(key)
    yield
    for key in WikiGlobalSettings.model_fields:
        await Wikis.delete_setting(key)


@pytest_asyncio.fixture(loop_scope='session', scope='module')
async def world():
    """Hana owns two wikis. Ivo may read 'Rezepte' (folder grant) only; 'Reisen' with 'Geheim' is Hana's alone.

    Folder grants reach every note below the folder, so a readable wiki has no hidden notes in
    its folders; a note shared on its own does not make its wiki readable."""
    hana = await make_user('hana')
    ivo = await make_user('ivo')
    jan = await make_user('jan')
    recipes_folder = await Folders.insert_new_folder(hana.id, FolderForm(name='Rezepte'))
    travel_folder = await Folders.insert_new_folder(hana.id, FolderForm(name='Reisen'))
    await AccessGrants.set_access_grants('folder', recipes_folder.id, share_with(ivo))
    recipes = await Wikis.insert_new_wiki(hana.id, WikiForm(root_folder_id=recipes_folder.id, name='Rezepte'))
    travel = await Wikis.insert_new_wiki(hana.id, WikiForm(root_folder_id=travel_folder.id, name='Reisen'))

    async def note(title, md, folder, grants):
        return await Notes.insert_new_note(
            hana.id,
            NoteForm(title=title, data={'content': {'md': md}}, folder_id=folder.id, access_grants=grants),
        )

    pasta = await note('Pasta', 'Nudeln in Salzwasser kochen.', recipes_folder, share_with(ivo))
    secret = await note('Geheim', 'Das geheime Pasta-Rezept.', travel_folder, share_with(ivo))
    lisbon = await note('Lissabon', 'Pasteis de nata probieren.', travel_folder, [])
    await Wikis.upsert_concept(
        recipes.id, pasta.id, WikiConceptForm(path='pasta', type='Rezept', description='Grundrezept für Nudeln.')
    )
    return locals()


async def tool(func, user, files, **kwargs):
    return json.loads(
        await func(
            **kwargs,
            __request__=None,
            __user__=as_dict(user),
            __metadata__={'files': files},
        )
    )


def extra(user, files):
    return {'__user__': as_dict(user), '__metadata__': {'files': files}}


async def test_selected_wiki_ids():
    files = [
        {'type': 'note', 'id': 'n1'},
        wiki_file('w1'),
        wiki_file('w1'),
        {'type': 'wiki'},
        'junk',
        wiki_file('*'),
    ]
    assert chat.selected_wiki_ids(files) == ['w1', '*']
    assert chat.selected_wiki_ids(None) == []


async def test_tools_only_with_a_readable_picked_wiki(world):
    names = lambda funcs: [f.__name__ for f in funcs]  # noqa: E731
    hana, ivo, jan = world['hana'], world['ivo'], world['jan']
    recipes, travel = world['recipes'], world['travel']

    assert await chat.builtin_wiki_tools(None, extra(hana, [])) == []
    assert await chat.builtin_wiki_tools(None, extra(hana, [{'type': 'note', 'id': 'x'}])) == []
    assert names(await chat.builtin_wiki_tools(None, extra(hana, [wiki_file(recipes.id)]))) == [
        'list_wiki_pages',
        'search_wiki',
        'read_wiki_page',
    ]
    assert await chat.builtin_wiki_tools(None, extra(ivo, [wiki_file(recipes.id)]))
    # Ivo may not read 'Reisen', Jan none of them; unknown ids are ignored.
    assert await chat.builtin_wiki_tools(None, extra(ivo, [wiki_file(travel.id)])) == []
    assert await chat.builtin_wiki_tools(None, extra(jan, [wiki_file(recipes.id), wiki_file('*')])) == []
    assert await chat.builtin_wiki_tools(None, extra(hana, [wiki_file('nope')])) == []
    # Never raises, even without a user.
    assert await chat.builtin_wiki_tools(None, {'__metadata__': {'files': [wiki_file(recipes.id)]}}) == []


async def test_wiki_feature_switch_and_group_restriction(world):
    files = [wiki_file(world['recipes'].id)]
    await Wikis.set_setting('enabled', False)
    assert await chat.builtin_wiki_tools(None, extra(world['hana'], files)) == []
    assert (await tool(chat.list_wiki_pages, world['hana'], files))['error']
    await Wikis.set_setting('enabled', True)
    await Wikis.set_setting('access', 'groups')
    await Wikis.set_setting('group_ids', [])
    assert await chat.builtin_wiki_tools(None, extra(world['ivo'], files)) == []
    await Wikis.delete_setting('access')
    await Wikis.delete_setting('group_ids')
    assert await chat.builtin_wiki_tools(None, extra(world['ivo'], files))


async def test_list_pages_hides_unreadable_notes(world):
    pasta = world['pasta']
    result = await tool(chat.list_wiki_pages, world['ivo'], [wiki_file(world['recipes'].id)])
    [wiki] = result['wikis']
    assert wiki['wiki'] == 'Rezepte' and wiki['truncated'] is False
    assert wiki['pages'] == [
        {
            'path': 'pasta',
            'id': pasta.id,
            'title': 'Pasta',
            'type': 'Rezept',
            'description': 'Grundrezept für Nudeln.',
            'url': f'/notes/{pasta.id}',
        }
    ]
    # A note shared on its own does not open its wiki: Ivo gets nothing from 'Reisen'.
    result = await tool(chat.list_wiki_pages, world['ivo'], [wiki_file(world['travel'].id)])
    assert 'no wiki' in result['error']
    result = await tool(chat.list_wiki_pages, world['hana'], [wiki_file(world['travel'].id)])
    assert {p['title'] for p in result['wikis'][0]['pages']} == {'Lissabon', 'Geheim'}


async def test_all_wikis_and_wiki_argument(world):
    hana = world['hana']
    result = await tool(chat.list_wiki_pages, hana, [wiki_file('*')])
    assert [w['wiki'] for w in result['wikis']] == ['Reisen', 'Rezepte']
    result = await tool(chat.list_wiki_pages, hana, [wiki_file('*')], wiki='reisen')
    assert [w['wiki'] for w in result['wikis']] == ['Reisen']
    result = await tool(chat.list_wiki_pages, hana, [wiki_file('*')], wiki='Nope')
    assert 'unknown wiki' in result['error'] and 'Rezepte' in result['error']
    # '*' for Ivo means the wikis Ivo may read.
    result = await tool(chat.list_wiki_pages, world['ivo'], [wiki_file('*')])
    assert [w['wiki'] for w in result['wikis']] == ['Rezepte']


async def test_search_and_read(world):
    ivo, hana = world['ivo'], world['hana']
    files = [wiki_file(world['recipes'].id)]

    result = await tool(chat.search_wiki, ivo, files, query='pasta')
    assert [(r['wiki'], r['title']) for r in result['results']] == [('Rezepte', 'Pasta')]
    result = await tool(chat.search_wiki, ivo, [wiki_file('*')], query='pasta')
    assert [r['title'] for r in result['results']] == ['Pasta']
    result = await tool(chat.search_wiki, hana, [wiki_file('*')], query='pasta')
    assert {(r['wiki'], r['title']) for r in result['results']} == {('Rezepte', 'Pasta'), ('Reisen', 'Geheim')}
    assert 'error' in await tool(chat.search_wiki, ivo, files, query='  ')

    page = await tool(chat.read_wiki_page, ivo, files, page='pasta')
    assert page['wiki'] == 'Rezepte' and page['url'] == f'/notes/{world["pasta"].id}'
    assert page['content'].startswith('---\n') and 'Nudeln in Salzwasser' in page['content']
    # A note outside the picked wikis behaves like a missing one, also by id.
    assert 'not found' in (await tool(chat.read_wiki_page, ivo, [wiki_file('*')], page='Geheim'))['error']
    assert 'not found' in (await tool(chat.read_wiki_page, ivo, files, page=world['secret'].id))['error']
    # A page of a wiki that is not picked is not reachable.
    assert 'not found' in (await tool(chat.read_wiki_page, hana, files, page='Lissabon'))['error']
    assert (await tool(chat.read_wiki_page, hana, [wiki_file('*')], page='Lissabon'))['wiki'] == 'Reisen'


async def test_nothing_picked_is_an_error(world):
    result = await tool(chat.search_wiki, world['hana'], [], query='pasta')
    assert 'no wiki' in result['error']


async def test_get_builtin_tools_hook(world):
    """The marked line in utils/tools.py adds the wiki tools with upstream's specs."""
    from open_webui.utils.tools import get_builtin_tools

    hana = world['hana']
    request = types.SimpleNamespace(state=types.SimpleNamespace(), app=types.SimpleNamespace(state=None))
    files = [wiki_file(world['recipes'].id, 'Rezepte')]
    model = {'id': 'm', 'info': {'meta': {}}}
    tools = await get_builtin_tools(request, {**extra(hana, files), '__chat_id__': None}, {}, model)
    assert {'list_wiki_pages', 'search_wiki', 'read_wiki_page'} <= set(tools)
    spec = tools['read_wiki_page']['spec']
    assert spec['name'] == 'read_wiki_page'
    assert set(spec['parameters']['properties']) == {'page', 'wiki'}
    assert spec['parameters']['required'] == ['page']
    result = json.loads(await tools['read_wiki_page']['callable'](page='pasta'))
    assert result['wiki'] == 'Rezepte' and result['path'] == 'pasta'

    tools = await get_builtin_tools(request, {**extra(hana, []), '__chat_id__': None}, {}, model)
    assert 'read_wiki_page' not in tools


async def test_wiki_picked_on_a_message_reaches_the_tools(world):
    """The UI puts a wiki picked with # on the user message, not into the request files (W12)."""
    from open_webui.models.chats import ChatForm, Chats

    hana, recipes = world['hana'], world['recipes']
    names = lambda funcs: [f.__name__ for f in funcs]  # noqa: E731

    # The current user message carries the wiki.
    message = {'id': 'm1', 'role': 'user', 'content': 'Wie koche ich Pasta?', 'files': [wiki_file(recipes.id)]}
    params = {'__user__': as_dict(hana), '__metadata__': {'files': None, 'user_message': message}}
    assert 'search_wiki' in names(await chat.builtin_wiki_tools(None, params))

    # A later turn: the wiki sits on an earlier message of the saved chat.
    saved = await Chats.insert_new_chat(
        str(uuid.uuid4()),
        hana.id,
        ChatForm(chat={'title': 'Pasta', 'history': {'messages': {'m1': message}, 'currentId': 'm1'}}),
    )
    later = {'id': 'm2', 'role': 'user', 'content': 'Und Salz?', 'files': []}
    params = {'__user__': as_dict(hana), '__metadata__': {'chat_id': saved.id, 'user_message': later}}
    assert 'read_wiki_page' in names(await chat.builtin_wiki_tools(None, params))
    result = json.loads(
        await chat.search_wiki(
            query='Nudeln', __request__=None, __user__=as_dict(hana), __metadata__=params['__metadata__']
        )
    )
    assert result['results'], result
