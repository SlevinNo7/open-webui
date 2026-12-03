import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from open_webui.internal.db import get_async_db_context
from open_webui.notes_graph import queries
from open_webui.notes_graph.router import router
from open_webui.utils.auth import get_admin_user, get_verified_user

pytestmark = pytest.mark.asyncio(loop_scope='session')


def share_with(user, permission='read'):
    return [{'principal_type': 'user', 'principal_id': user.id, 'permission': permission}]


@pytest_asyncio.fixture(loop_scope='session')
async def world(make_user, make_note):
    """Alice owns notes, shares one with Bob; Carol's note is private and links to Alice's hub."""
    alice = await make_user('alice')
    bob = await make_user('bob')
    carol = await make_user('carol')
    hub = await make_note(alice, 'Hub', md='Alles über den Hub.', access_grants=share_with(bob))
    a1 = await make_note(alice, 'Alice Eins', md='Verweist auf [[Hub]] und [[Fehlt Noch]].')
    shared = await make_note(alice, 'Geteilt', md='Siehe [[Hub]] und [[Alice Eins]].', access_grants=share_with(bob))
    mention = await make_note(alice, 'Erwähnung', md='Hier steht Hub ohne Link, und Hubert zählt nicht.')
    secret = await make_note(carol, 'Carols Geheimnis', md='[[Hub]] erwähnt.')
    # Carol can read the hub only once it is shared with her too.
    return locals()


async def test_backlinks_are_filtered_by_viewer(world):
    async with get_async_db_context() as db:
        hub = world['hub']
        alice_view = {row['title'] for row in await queries.get_backlinks(hub, world['alice'].id, db)}
        bob_view = {row['title'] for row in await queries.get_backlinks(hub, world['bob'].id, db)}
    # Carol's note cannot link to the hub: she cannot read it, so the link stays unresolved.
    assert alice_view == {'Alice Eins', 'Geteilt'}
    assert bob_view == {'Geteilt'}


async def test_backlink_snippet(world):
    async with get_async_db_context() as db:
        rows = await queries.get_backlinks(world['hub'], world['alice'].id, db)
    snippets = {row['title']: row['snippet'] for row in rows}
    assert '[[Hub]]' in snippets['Alice Eins']


async def test_unlinked_mentions(world):
    async with get_async_db_context() as db:
        rows = await queries.get_unlinked_mentions(world['hub'], world['alice'].id, db)
        bob_rows = await queries.get_unlinked_mentions(world['hub'], world['bob'].id, db)
    assert [row['title'] for row in rows] == ['Erwähnung']
    assert rows[0]['occurrences'] == 1
    assert bob_rows == []


async def test_graph_hides_unreadable_notes(world):
    async with get_async_db_context() as db:
        bob_graph = await queries.get_graph(world['bob'].id, db)
        alice_graph = await queries.get_graph(world['alice'].id, db)

    bob_ids = {node['id'] for node in bob_graph['nodes']}
    assert bob_ids == {world['hub'].id, world['shared'].id}
    # Geteilt links to Alice Eins, which Bob cannot read: no node, no edge, no ghost.
    assert bob_graph['edges'] == [{'source': world['shared'].id, 'target': world['hub'].id, 'weight': 1}]

    alice_ids = {node['id'] for node in alice_graph['nodes']}
    assert world['secret'].id not in alice_ids
    assert 'ghost:fehlt noch' in alice_ids
    assert {(e['source'], e['target']) for e in alice_graph['edges']} >= {
        (world['a1'].id, world['hub'].id),
        (world['shared'].id, world['a1'].id),
        (world['a1'].id, 'ghost:fehlt noch'),
    }


async def test_local_graph_depth(world):
    async with get_async_db_context() as db:
        graph = await queries.get_graph(world['alice'].id, db, include_unresolved=False)
    depth1 = queries.local_subgraph(graph, world['hub'].id, 1)
    assert {node['id'] for node in depth1['nodes']} == {world['hub'].id, world['a1'].id, world['shared'].id}
    isolated = queries.local_subgraph(graph, world['mention'].id, 2)
    assert [node['id'] for node in isolated['nodes']] == [world['mention'].id]


async def test_suggest_only_readable(world):
    async with get_async_db_context() as db:
        bob = await queries.suggest_notes(world['bob'].id, db, query='')
        alice = await queries.suggest_notes(world['alice'].id, db, query='hub')
    assert {row['title'] for row in bob} == {'Hub', 'Geteilt'}
    assert alice[0]['title'] == 'Hub'
    assert alice[0]['pages'][0]['id'] == 'main'


async def test_http_endpoints_enforce_note_access(world):
    app = FastAPI()
    app.include_router(router, prefix='/api/v1/notes-graph')
    viewer = {'user': world['bob']}
    app.dependency_overrides[get_verified_user] = lambda: viewer['user']
    app.dependency_overrides[get_admin_user] = lambda: viewer['user']

    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
        ok = await client.get(f'/api/v1/notes-graph/notes/{world["hub"].id}/backlinks')
        assert ok.status_code == 200
        assert [row['title'] for row in ok.json()] == ['Geteilt']

        forbidden = await client.get(f'/api/v1/notes-graph/notes/{world["a1"].id}/backlinks')
        assert forbidden.status_code == 403
        missing = await client.get('/api/v1/notes-graph/notes/does-not-exist/graph')
        assert missing.status_code == 404

        graph = await client.get('/api/v1/notes-graph/graph')
        assert {node['title'] for node in graph.json()['nodes']} == {'Hub', 'Geteilt'}
