"""Folder tree of notes: only readable folders and notes, nothing leaks (fork:notes-graph)."""

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from open_webui.internal.db import get_async_db_context
from open_webui.models.access_grants import AccessGrants
from open_webui.models.folders import FolderForm, Folders
from open_webui.models.notes import Notes
from open_webui.notes_graph import tree
from open_webui.notes_graph.router import router
from open_webui.utils.auth import get_verified_user

pytestmark = pytest.mark.asyncio(loop_scope='session')


def share_with(user, permission='read'):
    return [{'principal_type': 'user', 'principal_id': user.id, 'permission': permission}]


@pytest_asyncio.fixture(loop_scope='session')
async def forest(make_user, make_note):
    """Dana keeps a shared project folder with a private child, and a private folder.

    Erik may read the project folder (and so its child, by inheritance) but not the private one.
    One note in the private folder is shared with Erik directly.
    """
    dana = await make_user('dana')
    erik = await make_user('erik')
    project = await Folders.insert_new_folder(dana.id, FolderForm(name='Projekt', meta={'icon': ':books:'}))
    child = await Folders.insert_new_folder(dana.id, FolderForm(name='Unterordner'), parent_id=project.id)
    private = await Folders.insert_new_folder(dana.id, FolderForm(name='Privat'))
    await AccessGrants.set_access_grants('folder', project.id, share_with(erik))

    in_project = await make_note(dana, 'Im Projekt')
    in_child = await make_note(dana, 'Im Unterordner')
    in_private = await make_note(dana, 'Privat geheim')
    shared_from_private = await make_note(dana, 'Aus Privat geteilt', access_grants=share_with(erik))
    loose = await make_note(dana, 'Lose Notiz')
    for note, folder in [
        (in_project, project),
        (in_child, child),
        (in_private, private),
        (shared_from_private, private),
    ]:
        await Notes.update_note_folder_id_by_id(note.id, folder.id)
    return locals()


async def test_owner_sees_whole_tree(forest):
    async with get_async_db_context() as db:
        result = await tree.get_tree(forest['dana'].id, db)
    folders = {folder['name']: folder for folder in result['folders']}
    assert set(folders) >= {'Projekt', 'Unterordner', 'Privat'}
    assert folders['Unterordner']['parent_id'] == forest['project'].id
    assert folders['Projekt']['icon'] == ':books:'
    assert all(folder['write'] for folder in folders.values())
    by_title = {note['title']: note for note in result['notes']}
    assert by_title['Privat geheim']['folder_id'] == forest['private'].id
    assert by_title['Lose Notiz']['folder_id'] is None


async def test_viewer_sees_only_readable_folders_and_notes(forest):
    async with get_async_db_context() as db:
        result = await tree.get_tree(forest['erik'].id, db)
    names = {folder['name'] for folder in result['folders']}
    assert names == {'Projekt', 'Unterordner'}
    assert not any(folder['write'] or folder['own'] for folder in result['folders'])

    by_title = {note['title']: note for note in result['notes']}
    assert set(by_title) == {'Im Projekt', 'Im Unterordner', 'Aus Privat geteilt'}
    assert by_title['Im Unterordner']['folder_id'] == forest['child'].id
    # The private folder stays hidden: its shared note sits at the root.
    assert by_title['Aus Privat geteilt']['folder_id'] is None
    assert forest['private'].id not in str(result)


async def test_without_folders_every_note_is_at_the_root(forest):
    async with get_async_db_context() as db:
        result = await tree.get_tree(forest['dana'].id, db, include_folders=False)
    assert result['folders'] == []
    assert all(note['folder_id'] is None for note in result['notes'])


async def test_tree_endpoint(forest):
    app = FastAPI()
    app.include_router(router, prefix='/api/v1/notes-graph')
    app.dependency_overrides[get_verified_user] = lambda: forest['erik']
    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
        response = await client.get('/api/v1/notes-graph/tree')
    assert response.status_code == 200
    assert {folder['name'] for folder in response.json()['folders']} == {'Projekt', 'Unterordner'}
