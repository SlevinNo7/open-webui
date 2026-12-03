import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from open_webui.internal.db import get_async_db_context
from open_webui.models.notes import Notes
from open_webui.notes_graph import queries, rewrite
from open_webui.notes_graph.parser import links_in_page_content
from open_webui.notes_graph.router import router
from open_webui.utils.auth import get_admin_user, get_verified_user


def test_linkable_title():
    assert rewrite.linkable_title('  Projekt   Gamma ') == 'Projekt Gamma'
    assert rewrite.linkable_title('C#') is None
    assert rewrite.linkable_title('a|b') is None
    assert rewrite.linkable_title('X') is None


def test_markdown_keeps_wording_and_skips_code_and_links():
    md = 'Hub und hub, nicht Hubert.\n`Hub` im Code, [[Hub]] schon verlinkt.\n```\nHub\n```\nEnde Hub'
    result, count = rewrite.link_mentions_in_markdown(md, 'Hub')
    assert count == 3
    assert result == (
        '[[Hub]] und [[Hub|hub]], nicht Hubert.\n`Hub` im Code, [[Hub]] schon verlinkt.\n```\nHub\n```\nEnde [[Hub]]'
    )


def test_json_splits_text_and_keeps_marks():
    doc = {
        'type': 'doc',
        'content': [
            {
                'type': 'paragraph',
                'content': [
                    {'type': 'text', 'text': 'Vor Hub nach', 'marks': [{'type': 'bold'}]},
                    {'type': 'text', 'text': 'Hub', 'marks': [{'type': 'code'}]},
                    {'type': 'wikiLink', 'attrs': {'noteId': 'x', 'title': 'Hub'}},
                ],
            },
            {'type': 'codeBlock', 'content': [{'type': 'text', 'text': 'Hub'}]},
        ],
    }
    result, count = rewrite.link_mentions_in_json(doc, 'n1', 'Hub')
    assert count == 1
    paragraph = result['content'][0]['content']
    assert paragraph[0] == {'type': 'text', 'text': 'Vor ', 'marks': [{'type': 'bold'}]}
    assert paragraph[1]['type'] == 'wikiLink'
    assert paragraph[1]['attrs'] == {'noteId': 'n1', 'pageId': None, 'title': 'Hub', 'pageTitle': None, 'alias': None}
    assert 'marks' not in paragraph[1]
    assert paragraph[2] == {'type': 'text', 'text': ' nach', 'marks': [{'type': 'bold'}]}
    assert result['content'][1] == doc['content'][1]
    # The input is not modified.
    assert len(doc['content'][0]['content']) == 3


def test_html_only_touches_text():
    source = (
        '<p title="Hub">Hub &amp; hub</p><pre><code>Hub</code></pre>'
        '<p><span data-type="wikilink" data-note-id="x">[[Hub]]</span> Hub</p>'
    )
    result, count = rewrite.link_mentions_in_html(source, 'n1', 'Hub')
    assert count == 3
    assert result.startswith('<p title="Hub"><span data-type="wikilink" class="wikilink" data-note-id="n1"')
    assert '&amp; <span' in result
    assert 'data-alias="hub">[[Hub|hub]]</span>' in result
    assert '<pre><code>Hub</code></pre>' in result
    assert result.endswith(
        '<span data-type="wikilink" data-note-id="x">[[Hub]]</span> <span data-type="wikilink" class="wikilink" data-note-id="n1" data-title="Hub">[[Hub]]</span></p>'
    )


def test_content_links_are_indexed():
    content, count = rewrite.link_mentions_in_content({'json': None, 'html': '', 'md': 'Zum Hub.'}, 'n1', 'Hub')
    assert count == 1
    links = links_in_page_content(content)
    assert [link.target_key for link in links] == ['hub']


def share_with(user, *permissions):
    return [{'principal_type': 'user', 'principal_id': user.id, 'permission': p} for p in permissions]


@pytest.mark.asyncio(loop_scope='session')
async def test_link_mentions_endpoint(make_user, make_note):
    alice = await make_user('alice-link')
    bob = await make_user('bob-link')
    target = await make_note(alice, 'Zielnotiz', md='Inhalt', access_grants=share_with(bob, 'read'))
    readonly = await make_note(alice, 'Nur lesbar', md='Erwähnt die Zielnotiz.', access_grants=share_with(bob, 'read'))
    writable = await make_note(
        alice, 'Bearbeitbar', md='Zielnotiz und zielnotiz.', access_grants=share_with(bob, 'read', 'write')
    )

    app = FastAPI()
    app.include_router(router, prefix='/api/v1/notes-graph')
    app.dependency_overrides[get_verified_user] = lambda: bob
    app.dependency_overrides[get_admin_user] = lambda: bob
    url = f'/api/v1/notes-graph/notes/{target.id}'

    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
        mentions = (await client.get(f'{url}/mentions')).json()
        assert {row['title']: row['writable'] for row in mentions} == {'Nur lesbar': False, 'Bearbeitbar': True}

        denied = await client.post(f'{url}/mentions/link', json={'source_note_id': readonly.id, 'page_id': 'main'})
        assert denied.status_code == 403

        linked = await client.post(f'{url}/mentions/link', json={'source_note_id': writable.id, 'page_id': 'main'})
        assert linked.status_code == 200
        assert linked.json()['linked'] == 2

        mentions = (await client.get(f'{url}/mentions')).json()
        assert [row['title'] for row in mentions] == ['Nur lesbar']

    updated = await Notes.get_note_by_id(writable.id)
    assert updated.data['pages'][0]['content']['md'] == '[[Zielnotiz]] und [[Zielnotiz|zielnotiz]].'
    async with get_async_db_context() as db:
        backlinks = await queries.get_backlinks(target, bob.id, db)
    assert [row['title'] for row in backlinks] == ['Bearbeitbar']
