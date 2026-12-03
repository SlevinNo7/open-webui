"""OKF export of a wiki: paths, links, index/log/AGENTS files, validation and RBAC (fork:notes-graph)."""

import io
import uuid
import zipfile

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from open_webui.internal.db import get_async_db_context
from open_webui.models.access_grants import AccessGrants
from open_webui.models.folders import FolderForm, Folders
from open_webui.models.notes import NoteForm, Notes
from open_webui.notes_graph import okf, service
from open_webui.notes_graph.okf.frontmatter import Document
from open_webui.notes_graph.wiki.export import (
    PAGES_MARKER,
    ExportNote,
    ExportOptions,
    build_bundle,
    convert_wikilinks,
    export_options,
    export_wiki,
    zip_files,
)
from open_webui.notes_graph.wiki.models import (
    WikiConceptForm,
    WikiConceptModel,
    WikiForm,
    WikiLogForm,
    WikiLogModel,
    WikiModel,
    Wikis,
)

asyncio = pytest.mark.asyncio(loop_scope='session')


def _wiki(**config) -> WikiModel:
    return WikiModel(
        id='w1', user_id='u1', root_folder_id='f1', name='Mein Wiki', config=config, created_at=1, updated_at=1
    )


def _page(id, title, md):
    return {'id': id, 'title': title, 'content': {'md': md}}


def _concept(note_id, path, **fields) -> WikiConceptModel:
    return WikiConceptModel(note_id=note_id, wiki_id='w1', path=path, updated_at=1, **fields)


def _fm(files, path):
    return Document.parse(files[path]).data


def _body(files, path):
    return Document.parse(files[path]).body


# --------------------------------------------------------------------------- pure


def test_convert_wikilinks_skips_code():
    md = 'A [[X]] `[[Y]]`\n```\n[[Z]]\n```\nB [[X|Alias]]'
    out = convert_wikilinks(md, lambda t, p, a: ('link', f'{t.lower()}.md'))
    assert out == 'A [X](x.md) `[[Y]]`\n```\n[[Z]]\n```\nB [Alias](x.md)'
    assert convert_wikilinks('[[A#B]]', lambda t, p, a: ('text', None)) == 'A › B'
    assert convert_wikilinks('[[A]]', lambda t, p, a: ('keep', None)) == '[[A]]'


def test_bundle_layout_links_and_frontmatter():
    db = ExportNote(
        id='n-db',
        title='PostgreSQL',
        folders=['Datenbanken'],
        pages=[
            _page('main', 'PostgreSQL', 'Siehe [[Indizes]] und [[PostgreSQL#Tuning|Tuning-Tipps]].'),
            _page('p2', 'Tuning', 'Zurück zu [[PostgreSQL]].'),
        ],
        tags=['db'],
        concept=_concept(
            'n-db',
            'datenbanken/postgresql',
            type='Technology',
            description='Relationale Datenbank.',
            status='stable',
            stale_after=1_798_675_200,
            sources=[{'resource': 'https://postgresql.org', 'title': 'Docs'}],
            extra={'owner': 'team-a', 'x-openwebui-id': 'stale'},
        ),
        links={'main': {('indizes', ''): ('n-idx', None), ('postgresql', 'tuning'): ('n-db', 'p2')}},
    )
    idx = ExportNote(
        id='n-idx',
        title='Indizes',
        folders=['Datenbanken', 'Grundlagen & Mehr'],
        pages=[_page('main', 'Indizes', 'B-Baum. [[Geheim]] [[Gibt es nicht]]')],
        links={'main': {('geheim', ''): ('n-secret', None)}},
    )
    wiki = _wiki(instructions='# Anweisungen\nSchreibe kurz.', description='Testwiki', license='CC-BY-4.0')
    log = [
        WikiLogModel(
            id='l1',
            wiki_id='w1',
            date='2026-12-01',
            kind='ingest',
            text='PostgreSQL angelegt',
            note_ids=['n-db'],
            created_at=1,
        ),
        WikiLogModel(
            id='l2',
            wiki_id='w1',
            date='2026-12-02',
            kind='update',
            text='Geheimes geändert',
            note_ids=['n-secret'],
            created_at=2,
        ),
    ]

    result = build_bundle(wiki, [db, idx], log)
    files = result.files
    assert set(files) == {
        'index.md',
        'log.md',
        'AGENTS.md',
        'datenbanken/index.md',
        'datenbanken/postgresql.md',
        'datenbanken/postgresql/index.md',
        'datenbanken/postgresql/tuning.md',
        'datenbanken/grundlagen-mehr/index.md',
        'datenbanken/grundlagen-mehr/indizes.md',
    }

    fm = _fm(files, 'datenbanken/postgresql.md')
    assert fm['type'] == 'Technology'
    assert fm['title'] == 'PostgreSQL'
    assert fm['tags'] == ['db']
    assert fm['stale_after'] == '2026-12-31T00:00:00Z'
    assert fm['owner'] == 'team-a'
    assert fm['x-openwebui-id'] == 'n-db'
    assert fm['x-openwebui-folder'] == 'Datenbanken'
    assert 'x-openwebui-page' not in fm
    body = _body(files, 'datenbanken/postgresql.md')
    assert '[Indizes](grundlagen-mehr/indizes.md)' in body
    assert '[Tuning-Tipps](postgresql/tuning.md)' in body
    assert body.split(PAGES_MARKER)[1].strip() == '* [PostgreSQL › Tuning](postgresql/tuning.md)'

    sub = _fm(files, 'datenbanken/postgresql/tuning.md')
    assert sub == {
        'type': 'Technology',
        'title': 'Tuning',
        'x-openwebui-id': 'n-db',
        'x-openwebui-page': 'p2',
        'x-openwebui-folder': 'Datenbanken',
    }
    assert '[PostgreSQL](../postgresql.md)' in _body(files, 'datenbanken/postgresql/tuning.md')

    # Unreadable target: plain text. Unknown target: literal wikilink.
    idx_body = _body(files, 'datenbanken/grundlagen-mehr/indizes.md')
    assert 'B-Baum. Geheim [[Gibt es nicht]]' in idx_body
    assert _fm(files, 'datenbanken/grundlagen-mehr/indizes.md')['type'] == 'Concept'

    root = Document.parse(files['index.md'])
    assert root.data == {'okf_version': '0.3', 'title': 'Mein Wiki', 'description': 'Testwiki', 'license': 'CC-BY-4.0'}
    assert '* [Datenbanken](datenbanken/index.md)' in root.body
    assert '# Grundlagen & Mehr' in files['datenbanken/grundlagen-mehr/index.md']
    assert '* [Indizes](indizes.md)' in files['datenbanken/grundlagen-mehr/index.md']
    assert '* [PostgreSQL](postgresql.md) - Relationale Datenbank.' in files['datenbanken/index.md']
    assert not Document.parse(files['datenbanken/index.md']).has_frontmatter

    assert (
        files['log.md'] == '# Update Log\n\n## 2026-12-01\n'
        '* **Ingest**: PostgreSQL angelegt ([PostgreSQL](datenbanken/postgresql.md))\n'
    )
    assert 'Geheim' not in files['log.md']
    assert files['AGENTS.md'] == '# Anweisungen\nSchreibe kurz.\n'

    bundle = okf.Bundle.from_files(files)
    assert bundle.okf_version == '0.3'
    assert bundle.is_conformant()
    assert 'datenbanken/postgresql/tuning.md' in bundle.concepts
    edges = {(e.source, e.target) for e in bundle.edges()}
    assert ('datenbanken/postgresql.md', 'datenbanken/grundlagen-mehr/indizes.md') in edges
    assert not [i for i in bundle.validate() if i.code == 'broken-link']


def test_options_filter_and_root_links():
    draft = ExportNote(
        id='d', title='Entwurf', pages=[_page('main', 'Entwurf', '')], concept=_concept('d', 'entwurf', status='draft')
    )
    old = ExportNote(
        id='o',
        title='Alt',
        pages=[_page('main', 'Alt', '[[Entwurf]]')],
        concept=_concept('o', 'alt', status='deprecated', superseded_by='d'),
    )
    files = build_bundle(_wiki(), [draft, old], options=ExportOptions(link_style='root')).files
    assert '[Entwurf](/entwurf.md)' in files['alt.md']
    assert _fm(files, 'alt.md')['superseded_by'] == '/entwurf.md'

    files = build_bundle(_wiki(), [draft, old], options=ExportOptions(include_drafts=False)).files
    assert 'entwurf.md' not in files
    assert _body(files, 'alt.md').strip() == '[[Entwurf]]'  # target not exported and not in the link index

    assert export_options({'export': {'include_drafts': False, 'link_style': 'weird'}}) == ExportOptions(
        include_drafts=False
    )


def test_path_collisions_and_reserved_names():
    a = ExportNote(id='a', title='Index', pages=[_page('main', 'Index', '')])
    b = ExportNote(id='b', title='Notiz', pages=[_page('main', 'Notiz', '')], concept=_concept('b', 'notiz'))
    c = ExportNote(id='c', title='Notiz', pages=[_page('main', 'Notiz', '')])
    d = ExportNote(id='d', title='Böse', pages=[_page('main', 'Böse', '')], concept=_concept('d', '../../etc/passwd'))
    files = build_bundle(_wiki(), [a, b, c, d]).files
    assert {path for path in files if not path.endswith('index.md')} == {
        'index-1.md',
        'notiz.md',
        'notiz-2.md',
        'boese.md',
    }
    assert _fm(files, 'notiz.md')['x-openwebui-id'] == 'b'


def test_empty_wiki_is_conformant_and_zip_is_deterministic():
    result = build_bundle(_wiki(), [])
    assert set(result.files) == {'index.md'}
    assert okf.Bundle.from_files(result.files).is_conformant()
    assert zip_files(result.files) == zip_files(dict(reversed(list(result.files.items()))))


# --------------------------------------------------------------------------- database and RBAC


def share_with(user, permission='read'):
    return [{'principal_type': 'user', 'principal_id': user.id, 'permission': permission}]


@pytest_asyncio.fixture(loop_scope='session')
async def wiki_setup(make_user):
    owner = await make_user('owner')
    reader = await make_user('reader')
    stranger = await make_user('stranger')
    root = await Folders.insert_new_folder(owner.id, FolderForm(name='Wiki'))
    sub = await Folders.insert_new_folder(owner.id, FolderForm(name='Themen'), parent_id=root.id)
    outside = await Folders.insert_new_folder(owner.id, FolderForm(name='Draußen'))
    await AccessGrants.set_access_grants('folder', root.id, share_with(reader))

    async def note(title, md, folder, grants=None):
        n = await Notes.insert_new_note(
            owner.id,
            NoteForm(
                title=title,
                folder_id=folder.id,
                data={'content': {'json': None, 'html': '', 'md': md}},
                access_grants=grants or [],
            ),
        )
        await service.sync_note(n.id)
        return n

    tag = uuid.uuid4().hex[:6]
    start = await note(f'Start {tag}', f'Lies [[Thema {tag}]] und [[Außen {tag}]].', root)
    topic = await note(f'Thema {tag}', 'Inhalt.', sub)
    await note(f'Außen {tag}', 'Nicht im Wiki.', outside)
    await service.sync_note(start.id)

    wiki = await Wikis.insert_new_wiki(
        owner.id, WikiForm(root_folder_id=root.id, name='Team', config={'instructions': 'Sei genau.'})
    )
    await Wikis.upsert_concept(
        wiki.id, topic.id, WikiConceptForm(path='themen/thema', type='Topic', description='Ein Thema.')
    )
    await Wikis.insert_new_log_entry(wiki.id, WikiLogForm(kind='ingest', text='Thema angelegt', note_ids=[topic.id]))
    return locals()


@asyncio
async def test_export_wiki_from_database(wiki_setup):
    s = wiki_setup
    async with get_async_db_context() as db:
        result = await export_wiki(s['wiki'], s['owner'].id, db)
    files = result.files
    start_path = f'start-{s["tag"]}.md'
    assert result.notes == 2
    assert {'index.md', 'log.md', 'AGENTS.md', start_path, 'themen/thema.md', 'themen/index.md'} == set(files)
    body = _body(files, start_path)
    assert f'[Thema {s["tag"]}](themen/thema.md)' in body
    # Readable, but outside the wiki: plain text.
    assert f'Außen {s["tag"]}.' in body and '[[' not in body
    assert _fm(files, 'themen/thema.md')['x-openwebui-folder'] == 'Themen'
    assert '# Themen' in files['themen/index.md']
    assert 'Thema angelegt' in files['log.md']


@asyncio
async def test_export_hides_unreadable_notes(wiki_setup, make_user):
    s = wiki_setup
    # A user with only one note shared directly sees that note and nothing about the others.
    single = await make_user('single')
    await AccessGrants.set_access_grants('note', s['start'].id, share_with(single))
    async with get_async_db_context() as db:
        single_files = (await export_wiki(s['wiki'], single.id, db)).files
        stranger_files = (await export_wiki(s['wiki'], s['stranger'].id, db)).files
    text = '\n'.join(single_files.values())
    assert s['start'].id in text
    assert s['topic'].id not in text and 'Ein Thema' not in text and 'themen' not in text
    # The link to the unreadable note is plain text, the log entry about it is left out.
    assert f'Thema {s["tag"]} und' in _body(single_files, f'start-{s["tag"]}.md')
    assert 'log.md' not in single_files
    assert set(stranger_files) == {'index.md', 'AGENTS.md'}


@asyncio
async def test_export_endpoint(wiki_setup):
    from open_webui.notes_graph.router import router
    from open_webui.utils.auth import get_verified_user

    s = wiki_setup
    app = FastAPI()
    app.include_router(router, prefix='/api/v1/notes-graph')
    url = f'/api/v1/notes-graph/wikis/{s["wiki"].id}/export'
    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
        app.dependency_overrides[get_verified_user] = lambda: s['reader']
        response = await client.get(url)
        assert response.status_code == 200
        assert response.headers['content-type'] == 'application/zip'
        assert response.headers['x-okf-notes'] == '2'
        with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
            names = set(archive.namelist())
            assert {'index.md', 'themen/thema.md'} <= names
            files = {name: archive.read(name).decode() for name in names}
        assert okf.Bundle.from_files(files).is_conformant()

        app.dependency_overrides[get_verified_user] = lambda: s['stranger']
        assert (await client.get(url)).status_code == 404
        assert (await client.get('/api/v1/notes-graph/wikis/nope/export')).status_code == 404

    jobs = await Wikis.get_jobs_by_wiki_id(s['wiki'].id)
    assert jobs[0].kind == 'export' and jobs[0].status == 'succeeded'
