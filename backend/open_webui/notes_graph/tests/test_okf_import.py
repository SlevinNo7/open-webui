"""Import of OKF bundles into a wiki folder (fork:notes-graph)."""

import io
import zipfile

import pytest
from sqlalchemy import select

from open_webui.internal.db import get_async_db_context
from open_webui.models.folders import Folder, FolderForm, Folders
from open_webui.models.notes import Notes
from open_webui.models.tags import Tags
from open_webui.notes_graph.models import NoteLink
from open_webui.notes_graph.okf import Bundle
from open_webui.notes_graph.okf.tests import spec_examples as spec
from open_webui.notes_graph.wiki import okf_import
from open_webui.notes_graph.wiki.models import Wikis
from open_webui.notes_graph.wiki.okf_import import (
    ImportOptions,
    OkfImportError,
    apply_import,
    concept_fields,
    convert_links,
    plan_import,
    read_zip,
    strip_pages_block,
    wikilink,
)

pytestmark = pytest.mark.asyncio(loop_scope='session')


def make_zip(files: dict[str, str | bytes], wrap: str | None = None) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as archive:
        for path, content in files.items():
            archive.writestr(f'{wrap}/{path}' if wrap else path, content)
    return buffer.getvalue()


async def make_folder(user, name='Wiki', parent_id=None):
    return await Folders.insert_new_folder(user.id, FolderForm(name=name), parent_id)


async def run(files, user, folder, **options):
    bundle = Bundle.from_files(files)
    plan = await plan_import(bundle, user, ImportOptions(folder_id=folder.id, **options))
    return plan, await apply_import(bundle, plan, user, filename='bundle.zip')


async def child_folders(parent_id):
    async with get_async_db_context() as db:
        rows = (await db.execute(select(Folder).where(Folder.parent_id == parent_id))).scalars().all()
        return {row.name: row.id for row in rows}


# --------------------------------------------------------------------------- pure functions


async def test_read_zip_unwraps_a_single_top_directory_and_drops_macos_junk():
    data = make_zip({'index.md': '# Index\n', 'a/b.md': 'x', '__MACOSX/._x': 'junk'}, wrap='export')
    files = read_zip(data)
    assert set(files) == {'index.md', 'a/b.md'}
    assert set(read_zip(make_zip({'a/x.md': 'x', 'b.md': 'y'}))) == {'a/x.md', 'b.md'}


async def test_read_zip_rejects_bad_and_oversized_archives(monkeypatch):
    with pytest.raises(OkfImportError):
        read_zip(b'not a zip')
    monkeypatch.setattr(okf_import, 'MAX_FILES', 1)
    with pytest.raises(OkfImportError):
        read_zip(make_zip({'a.md': 'x', 'b.md': 'y'}))
    monkeypatch.setattr(okf_import, 'MAX_FILES', 10)
    monkeypatch.setattr(okf_import, 'MAX_UNCOMPRESSED_BYTES', 5)
    with pytest.raises(OkfImportError):
        read_zip(make_zip({'a.md': 'x' * 10}))


async def test_read_zip_drops_paths_outside_the_bundle():
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as archive:
        archive.writestr('../evil.md', 'x')
        archive.writestr('ok.md', 'y')
        archive.writestr('sub/ok2.md', 'z')
    assert set(read_zip(buffer.getvalue())) == {'ok.md', 'sub/ok2.md'}


async def test_wikilink_forms():
    assert wikilink('Revenue', None, 'Revenue') == '[[Revenue]]'
    assert wikilink('Revenue', None, 'revenue') == '[[Revenue]]'
    assert wikilink('Revenue', None, 'the revenue') == '[[Revenue|the revenue]]'
    assert wikilink('Note', 'Page', 'Note › Page') == '[[Note#Page]]'
    assert wikilink('Note', 'Page', 'Note > Page') == '[[Note#Page]]'
    assert wikilink('Note', 'Page', 'see here') == '[[Note#Page|see here]]'
    assert wikilink('C# basics', None, 'x') is None  # '#' would start a page


async def test_convert_links_only_touches_links_to_imported_notes():
    bundle = Bundle.from_files({'a/x.md': '---\ntype: T\n---\n', 'b.md': '---\ntype: T\n---\n', 'img.png': b'\x89'})
    body = (
        'See [the X](a/x.md#Heading), [web](https://example.com), ![pic](img.png), '
        '[missing](nope.md) and `[code](a/x.md)`.\n\n[ref link][r]\n\n[r]: a/x.md\n'
    )
    converted = convert_links(body, 'b.md', bundle, {'a/x.md': ('X', None)})
    assert converted.startswith('See [[X|the X]], [web](https://example.com), ![pic](img.png), [missing](nope.md)')
    assert '`[code](a/x.md)`' in converted
    assert '[[X|ref link]]' in converted


async def test_strip_pages_block():
    assert strip_pages_block('Text\n\n<!-- x-openwebui-pages -->\n* [P](n/p.md)\n') == 'Text\n'
    assert strip_pages_block('Text\n') == 'Text\n'


async def test_concept_fields_keep_unknown_keys_and_apply_legacy_fallbacks():
    bundle = Bundle.from_files({'computations/revenue.md': spec.REVENUE})
    fields = concept_fields(bundle.concepts['computations/revenue.md'], bundle)
    assert fields.type == 'Attested Computation'
    assert fields.stale_after == 1798675200  # 2026-12-31T00:00:00Z
    assert fields.sources[1]['usage_count'] == 5000
    assert set(fields.extra) == {'runtime', 'parameters', 'executor', 'attester'}

    legacy = Bundle.from_files(
        {
            'index.md': '# Index\n',  # no okf_version: v0.2 fallbacks apply
            'docs/a.md': '---\ntype: T\ntimestamp: "2025-01-01T00:00:00Z"\nresource: data/x.csv\n'
            'x-openwebui-id: abc\nfoo: bar\n---\nBody\n\n# Citations\n\n* [Paper](https://example.com/p)\n',
            'data/x.csv': 'a,b\n',
        }
    )
    fields = concept_fields(legacy.concepts['docs/a.md'], legacy)
    assert fields.generated == {'at': '2025-01-01T00:00:00Z'}
    assert fields.sources == [{'resource': 'https://example.com/p', 'title': 'Paper'}]
    assert fields.resource == '../data/x.csv'  # root-relative in v0.2, relative to the file now
    assert fields.extra == {'foo': 'bar'}


# --------------------------------------------------------------------------- planning


async def test_plan_needs_write_access_to_the_target_folder(make_user):
    owner, other = await make_user('owner'), await make_user('other')
    folder = await make_folder(owner)
    bundle = Bundle.from_files(spec.FINANCE_BUNDLE)
    with pytest.raises(OkfImportError):
        await plan_import(bundle, other, ImportOptions(folder_id=folder.id))
    with pytest.raises(OkfImportError):
        await plan_import(bundle, owner, ImportOptions(folder_id='no-such-folder'))


async def test_preview_of_the_spec_bundle(make_user):
    user = await make_user()
    folder = await make_folder(user)
    bundle = Bundle.from_files(spec.FINANCE_BUNDLE)
    plan = await plan_import(bundle, user, ImportOptions(folder_id=folder.id))
    kinds = {item.path: (item.kind, item.action) for item in plan.items}
    assert kinds['metrics/income-statement.md'] == ('concept', 'create')
    assert kinds['references/skills/run-dbt.md'] == ('note', 'create')
    assert kinds['references/attesters/dbt-binding.py'] == ('asset', 'skip')
    assert kinds['index.md'][0] == 'index' and kinds['log.md'][0] == 'log'
    assert plan.wiki is None and plan.wiki_name == 'Acme finance'
    preview = plan.to_dict()
    assert preview['summary'] == {'create': 5, 'update': 0, 'copy': 0, 'skip': 0, 'conflicts': 0}
    assert preview['conformant'] is True and preview['new_wiki'] is True

    skip_untyped = await plan_import(bundle, user, ImportOptions(folder_id=folder.id, untyped='skip'))
    assert skip_untyped.summary()['create'] == 3


# --------------------------------------------------------------------------- applying


async def test_import_spec_bundle_creates_wiki_folders_notes_and_concepts(make_user):
    user = await make_user()
    folder = await make_folder(user, 'Finance')
    plan, result = await run(spec.FINANCE_BUNDLE, user, folder)
    assert not result['failed']
    assert len(result['created']) == 5

    wiki = await Wikis.get_wiki_by_root_folder_id(folder.id)
    assert wiki.name == 'Acme finance'
    assert wiki.config['description'].startswith('Income-statement metrics')
    assert wiki.config['license'] == 'CC-BY-4.0'
    assert 'okf_version' not in (wiki.config.get('okf_bundle') or {})

    subfolders = await child_folders(folder.id)
    assert set(subfolders) == {'metrics', 'computations', 'references'}

    concept = await Wikis.get_concept_by_path(wiki.id, 'metrics/income-statement')
    note = await Notes.get_note_by_id(concept.note_id)
    assert note.title == 'Income statement (fiscal year)'
    assert note.folder_id == subfolders['metrics']
    assert note.user_id == user.id
    md = note.data['pages'][0]['content']['md']
    assert '[[Revenue for fiscal year|revenue]]' in md
    assert '[[Gross profit for fiscal year|gross profit]]' in md
    assert not md.startswith('---')
    assert concept.verified == {'by': 'human:ahormati', 'at': '2026-06-25T09:00:00Z'}
    assert {t.name for t in await Tags.get_tags_by_resource('note', note.id)} == {'finance', 'income-statement'}

    # The wikilinks resolve in the link index, also to notes created after this one.
    async with get_async_db_context() as db:
        targets = (
            (await db.execute(select(NoteLink.target_note_id).where(NoteLink.source_note_id == note.id)))
            .scalars()
            .all()
        )
    revenue = await Wikis.get_concept_by_path(wiki.id, 'computations/revenue')
    assert revenue.note_id in targets and None not in targets

    entries = await Wikis.get_log_by_wiki_id(wiki.id)
    assert {e.kind for e in entries} >= {'Update', 'Creation', 'Initialization', 'Import'}

    job = await Wikis.get_job_by_id(result['job_id'])
    assert job.kind == 'import' and job.status == 'succeeded'
    changes = await Wikis.get_changes_by_job_id(job.id)
    assert len(changes) == 5 and {c.action for c in changes} == {'create'}
    assert all(c.before is None and c.after['title'] for c in changes)


async def test_reimport_updates_skips_or_copies(make_user):
    user = await make_user()
    folder = await make_folder(user)
    files = {
        'a.md': '---\ntype: Note\ntitle: Alpha\n---\nFirst version, see [b](b.md).\n',
        'b.md': '---\ntype: Note\ntitle: Beta\n---\nBeta.\n',
    }
    await run(files, user, folder)
    wiki = await Wikis.get_wiki_by_root_folder_id(folder.id)
    alpha = await Wikis.get_concept_by_path(wiki.id, 'a')

    files['a.md'] = '---\ntype: Note\ntitle: Alpha\nfoo: 1\n---\nSecond version.\n'
    plan, result = await run(files, user, folder, overrides={'b.md': 'skip'})
    item = plan.by_path()['a.md']
    assert (item.conflict, item.action, item.note_id) == ('path', 'update', alpha.note_id)
    assert result['updated'] == ['a.md'] and result['skipped'] == ['b.md']
    note = await Notes.get_note_by_id(alpha.note_id)
    assert note.data['pages'][0]['content']['md'] == 'Second version.\n'
    assert (await Wikis.get_concept_by_note_id(alpha.note_id)).extra == {'foo': 1}
    change = (await Wikis.get_changes_by_job_id(result['job_id']))[0]
    assert change.action == 'update' and 'First version' in change.before['pages'][0]['md']

    plan, result = await run(files, user, folder, on_conflict='copy')
    copies = await Wikis.get_concepts_by_wiki_id(wiki.id)
    assert {c.path for c in copies} == {'a', 'b', 'a-2', 'b-2'}
    assert len(await Wikis.get_concepts_by_wiki_id(wiki.id)) == 4


async def test_reimport_matches_by_note_id_and_rebuilds_pages(make_user, make_note):
    user = await make_user()
    folder = await make_folder(user)
    # Ids only match notes inside the target folder (or its wiki); see the W12 roundtrip tests.
    other_folder = await make_folder(user, 'Elsewhere', parent_id=folder.id)
    existing = await make_note(user, 'Old title', md='old')
    await Notes.update_note_folder_id_by_id(existing.id, other_folder.id)
    page_id = '6a3f1f5e-2b51-4a4c-9a39-1f1a3c3c9d11'
    files = {
        'topics/main.md': (
            f'---\ntype: Topic\ntitle: Main\nx-openwebui-id: {existing.id}\nx-openwebui-folder: Themen\n---\n'
            'Intro, see [Main › Details](main/details.md).\n\n<!-- x-openwebui-pages -->\n'
            '* [Details](main/details.md)\n'
        ),
        'topics/main/details.md': (
            f'---\ntype: Topic\ntitle: Details\nx-openwebui-id: {existing.id}\n'
            f'x-openwebui-page: {page_id}\nx-openwebui-folder: Themen\n---\nDetail text.\n'
        ),
    }
    plan, result = await run(files, user, folder)
    item = plan.by_path()['topics/main.md']
    assert (item.conflict, item.action, item.note_id) == ('id', 'update', existing.id)
    assert plan.by_path()['topics/main/details.md'].kind == 'page'

    note = await Notes.get_note_by_id(existing.id)
    assert note.title == 'Main'
    assert note.folder_id == other_folder.id  # an update does not move the note
    main, details = note.data['pages']
    assert main['content']['md'] == 'Intro, see [[Main#Details]].\n'
    assert (details['id'], details['title'], details['content']['md']) == (page_id, 'Details', 'Detail text.\n')

    # A note id the importer cannot edit is no conflict: a new note is created.
    stranger = await make_user('stranger')
    stranger_folder = await make_folder(stranger)
    plan = await plan_import(Bundle.from_files(files), stranger, ImportOptions(folder_id=stranger_folder.id))
    assert plan.by_path()['topics/main.md'].action == 'create'
    _, result = await run(files, stranger, stranger_folder)
    assert (await child_folders(stranger_folder.id)).keys() == {'Themen'}
    assert (await Notes.get_note_by_id(existing.id)).title == 'Main'


async def test_import_into_a_subfolder_of_a_wiki_prefixes_paths(make_user):
    user = await make_user()
    root = await make_folder(user, 'Root')
    await run({'x.md': '---\ntype: T\n---\nx\n'}, user, root)
    sub = await make_folder(user, 'Sub', parent_id=root.id)
    plan, result = await run({'y.md': '---\ntype: T\n---\ny\n'}, user, sub)
    wiki = await Wikis.get_wiki_by_root_folder_id(root.id)
    assert plan.wiki.id == wiki.id and plan.prefix == 'Sub'
    concept = await Wikis.get_concept_by_path(wiki.id, 'Sub/y')
    assert (await Notes.get_note_by_id(concept.note_id)).folder_id == sub.id


async def test_shared_folder_with_write_access_allows_import(make_user):
    from open_webui.models.access_grants import AccessGrants

    owner, editor, reader = await make_user('owner'), await make_user('editor'), await make_user('reader')
    folder = await make_folder(owner, 'Shared')
    await AccessGrants.set_access_grants(
        'folder',
        folder.id,
        [
            {'principal_type': 'user', 'principal_id': editor.id, 'permission': 'write'},
            {'principal_type': 'user', 'principal_id': reader.id, 'permission': 'read'},
        ],
    )
    files = {'sub/a.md': '---\ntype: T\n---\na\n'}
    with pytest.raises(OkfImportError):
        await plan_import(Bundle.from_files(files), reader, ImportOptions(folder_id=folder.id))
    _, result = await run(files, editor, folder)
    assert result['created'] == ['sub/a.md']
    note_id = result['notes']['sub/a.md']
    assert (await Notes.get_note_by_id(note_id)).user_id == editor.id


# --------------------------------------------------------------------------- HTTP API


async def test_preview_and_import_endpoints(make_user):
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient

    from open_webui.notes_graph.router import router
    from open_webui.utils.auth import get_verified_user

    owner, stranger = await make_user('owner'), await make_user('stranger')
    folder = await make_folder(owner, 'API')
    data = make_zip(spec.FINANCE_BUNDLE, wrap='acme')
    app = FastAPI()
    app.include_router(router, prefix='/api/v1/notes-graph')
    current = {'user': owner}
    app.dependency_overrides[get_verified_user] = lambda: current['user']

    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:

        async def post(path, **form):
            files = {'file': ('acme.zip', data, 'application/zip')}
            return await client.post(f'/api/v1/notes-graph/wiki/import{path}', files=files, data=form)

        preview = await post('/preview', folder_id=folder.id)
        assert preview.status_code == 200
        assert preview.json()['summary']['create'] == 5
        assert await Wikis.get_wiki_by_root_folder_id(folder.id) is None  # the preview writes nothing

        assert (await post('/preview', folder_id=folder.id, on_conflict='merge')).status_code == 400
        assert (await post('/preview', folder_id=folder.id, overrides='{"a.md": "x"}')).status_code == 400

        current['user'] = stranger
        assert (await post('', folder_id=folder.id)).status_code == 404

        current['user'] = owner
        response = await post('', folder_id=folder.id)
        assert response.status_code == 200
        assert len(response.json()['result']['created']) == 5

        again = await post('/preview', folder_id=folder.id, on_conflict='skip')
        assert again.json()['summary'] == {'create': 0, 'update': 0, 'copy': 0, 'skip': 5, 'conflicts': 5}
