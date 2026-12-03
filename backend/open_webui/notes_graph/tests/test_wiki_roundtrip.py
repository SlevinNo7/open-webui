"""Roundtrip export -> import -> export of a wiki (W5 + W6), with the bundle of the OKF spec's
appendix A as the starting point (fork:notes-graph, step W12)."""

import pytest

from open_webui.internal.db import get_async_db_context
from open_webui.models.folders import FolderForm, Folders
from open_webui.notes_graph.okf import Bundle
from open_webui.notes_graph.okf.tests import spec_examples as spec
from open_webui.notes_graph.wiki.export import export_wiki
from open_webui.notes_graph.wiki.models import Wikis
from open_webui.notes_graph.wiki.okf_import import ImportOptions, apply_import, plan_import

pytestmark = pytest.mark.asyncio(loop_scope='session')

OWN = ('x-openwebui-id:', 'x-openwebui-page:', 'x-openwebui-folder:')


async def import_files(files, user, folder, **options):
    bundle = Bundle.from_files(files)
    plan = await plan_import(bundle, user, ImportOptions(folder_id=folder.id, **options))
    result = await apply_import(bundle, plan, user, filename='bundle.zip')
    assert not result['failed'], result['failed']
    return result


async def export(folder, user):
    wiki = await Wikis.get_wiki_by_root_folder_id(folder.id)
    async with get_async_db_context() as db:
        return await export_wiki(wiki, user.id, db)


def concepts_without_ids(files: dict[str, str]) -> dict[str, str]:
    """Concept files without the Open WebUI ids, which differ between two copies of a wiki."""
    out = {}
    for path, text in files.items():
        if not path.endswith('.md') or path in ('log.md', 'index.md') or path.endswith('/index.md'):
            continue
        out[path] = '\n'.join(line for line in text.splitlines() if not line.startswith(OWN))
    return out


async def test_spec_bundle_survives_export_import_export(make_user):
    anna, ben = await make_user('anna'), await make_user('ben')

    # Appendix A -> wiki -> first export
    first_folder = await Folders.insert_new_folder(anna.id, FolderForm(name='Finance'))
    await import_files(spec.FINANCE_BUNDLE, anna, first_folder)
    first = await export(first_folder, anna)
    assert not [i for i in first.issues if i.severity == 'error'], first.issues

    # Every concept of the spec bundle is still there, with its OKF fields.
    original = Bundle.from_files(spec.FINANCE_BUNDLE)
    exported = Bundle.from_files(first.files)
    assert set(original.concepts) <= set(exported.concepts)
    for path, concept in original.concepts.items():
        fm = {k: v for k, v in exported.concepts[path].frontmatter.items() if not k.startswith('x-openwebui-')}
        assert fm == concept.frontmatter, path
    assert not [i for i in exported.validate() if i.severity == 'error']

    # Importing the export again into the same wiki changes nothing.
    await import_files(first.files, anna, first_folder)
    again = await export(first_folder, anna)
    assert concepts_without_ids(again.files) == concepts_without_ids(first.files)
    assert {k: v for k, v in again.files.items() if k != 'log.md'} == {
        k: v for k, v in first.files.items() if k != 'log.md'
    }

    # A copy in someone else's folder: new notes, same bundle apart from the ids.
    second_folder = await Folders.insert_new_folder(ben.id, FolderForm(name='Finanzen'))
    result = await import_files(first.files, ben, second_folder)
    assert result['created'] and not result.get('updated')
    second = await export(second_folder, ben)
    assert concepts_without_ids(second.files) == concepts_without_ids(first.files)
    assert not [i for i in second.issues if i.severity == 'error']


async def test_pages_and_subfolders_survive_the_roundtrip(make_user):
    """A note with a further page and a concept in a subfolder keep their shape (W5/W6 conventions)."""
    carla, dora = await make_user('carla'), await make_user('dora')
    folder = await Folders.insert_new_folder(carla.id, FolderForm(name='Kochen'))
    await import_files(
        {
            'index.md': '---\nokf_version: "0.3"\ntitle: Kochen\n---\n# Kochen\n',
            'rezepte/brot.md': '---\ntype: Recipe\ntitle: Brot\ndescription: Sauerteigbrot.\n---\n'
            'Siehe [Sauerteig](../grundlagen/sauerteig.md).\n',
            'grundlagen/sauerteig.md': '---\ntype: Concept\ntitle: Sauerteig\n---\nWilde Hefen.\n',
        },
        carla,
        folder,
    )
    wiki = await Wikis.get_wiki_by_root_folder_id(folder.id)
    brot = await Wikis.get_concept_by_path(wiki.id, 'rezepte/brot')
    from open_webui.notes_graph.wiki.okf_import import _set_page

    async with get_async_db_context() as db:
        await _set_page(brot.note_id, None, 'Varianten', 'Mit Roggen.', db)

    first = await export(folder, carla)
    assert 'rezepte/brot.md' in first.files
    assert '../grundlagen/sauerteig.md' in first.files['rezepte/brot.md']
    pages = [p for p in first.files if p.startswith('rezepte/brot/') and not p.endswith('/index.md')]
    assert len(pages) == 1 and 'Mit Roggen.' in first.files[pages[0]]
    assert '<!-- x-openwebui-pages -->' in first.files['rezepte/brot.md']

    copy = await Folders.insert_new_folder(dora.id, FolderForm(name='Kochen'))
    await import_files(first.files, dora, copy)
    second = await export(copy, dora)
    assert concepts_without_ids(second.files) == concepts_without_ids(first.files)
    copied = await Wikis.get_concept_by_path((await Wikis.get_wiki_by_root_folder_id(copy.id)).id, 'rezepte/brot')
    from open_webui.models.notes import Notes

    assert [p.get('title') for p in (await Notes.get_note_by_id(copied.note_id)).data['pages']][1:] == ['Varianten']


async def test_an_import_can_be_undone_from_the_history(make_user):
    """Import changes use the snapshot format of the agent, so undo (W7/W9) handles them."""
    from open_webui.models.notes import Notes
    from open_webui.notes_graph.wiki.agent.workspace import undo_job

    erik = await make_user('erik')
    folder = await Folders.insert_new_folder(erik.id, FolderForm(name='Finance'))
    result = await import_files(spec.FINANCE_BUNDLE, erik, folder)
    wiki = await Wikis.get_wiki_by_root_folder_id(folder.id)
    note_id = (await Wikis.get_concept_by_path(wiki.id, 'computations/revenue')).note_id

    # Update the note by importing a changed version, then undo just that import.
    changed = dict(spec.FINANCE_BUNDLE)
    changed['computations/revenue.md'] = spec.REVENUE.replace(
        'title: Revenue for fiscal year', 'title: Umsatz im Geschäftsjahr', 1
    )
    again = await import_files(changed, erik, folder)
    assert (await Notes.get_note_by_id(note_id)).title == 'Umsatz im Geschäftsjahr'
    undone = await undo_job(again['job_id'], erik)
    assert not undone['skipped'], undone
    assert (await Notes.get_note_by_id(note_id)).title == 'Revenue for fiscal year'

    # Undoing the first import removes the created notes again.
    undone = await undo_job(result['job_id'], erik)
    assert not undone['skipped'], undone
    assert await Notes.get_note_by_id(note_id) is None


async def test_import_into_another_folder_copies_instead_of_updating_the_source(make_user):
    """The same person imports an export into a second folder: new notes, the source wiki stays."""
    from open_webui.models.notes import Notes

    fritz = await make_user('fritz')
    source = await Folders.insert_new_folder(fritz.id, FolderForm(name='Finance'))
    await import_files(spec.FINANCE_BUNDLE, fritz, source)
    exported = await export(source, fritz)
    wiki = await Wikis.get_wiki_by_root_folder_id(source.id)
    original = await Wikis.get_concept_by_path(wiki.id, 'computations/revenue')
    before = (await Notes.get_note_by_id(original.note_id)).updated_at

    target = await Folders.insert_new_folder(fritz.id, FolderForm(name='Kopie'))
    result = await import_files(exported.files, fritz, target)
    assert result['created'] and not result.get('updated')
    assert (await Notes.get_note_by_id(original.note_id)).updated_at == before
    copy = await Wikis.get_concept_by_path(
        (await Wikis.get_wiki_by_root_folder_id(target.id)).id, 'computations/revenue'
    )
    assert copy.note_id != original.note_id

    # Importing into the source wiki itself still updates by id.
    again = await import_files(exported.files, fritz, source)
    assert not again['created']
