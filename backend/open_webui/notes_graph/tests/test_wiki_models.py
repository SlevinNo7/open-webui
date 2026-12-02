"""Tables and data access of the LLM wiki (fork:notes-graph)."""

import time
import uuid

import pytest
from pydantic import ValidationError
from sqlalchemy import inspect
from sqlalchemy.exc import IntegrityError

from open_webui.internal.db import get_async_db_context
from open_webui.notes_graph.wiki.models import (
    WIKI_TABLES,
    WikiChangeForm,
    WikiConceptForm,
    WikiForm,
    WikiJobForm,
    WikiLogForm,
    Wikis,
    WikiSourceForm,
    WikiUpdateForm,
)

pytestmark = pytest.mark.asyncio(loop_scope='session')


def _id() -> str:
    return str(uuid.uuid4())


async def make_wiki(name='Wiki', config=None):
    return await Wikis.insert_new_wiki(_id(), WikiForm(root_folder_id=_id(), name=name, config=config))


async def test_migration_creates_all_tables_and_indexes():
    async with get_async_db_context() as db:
        conn = await db.connection()

        def _inspect(sync_conn):
            inspector = inspect(sync_conn)
            return {
                table: (
                    {index['name'] for index in inspector.get_indexes(table)},
                    {tuple(c['column_names']) for c in inspector.get_unique_constraints(table)},
                )
                for table in inspector.get_table_names()
                if table in WIKI_TABLES
            }

        found = await conn.run_sync(_inspect)
    assert set(found) == set(WIKI_TABLES)
    assert {'ix_wiki_concept_type', 'ix_wiki_concept_stale_after'} <= found['wiki_concept'][0]
    assert ('wiki_id', 'path') in found['wiki_concept'][1]
    assert ('root_folder_id',) in found['wiki'][1]


async def test_migration_matches_models():
    """Autogenerate finds nothing to add or drop, so models and ng0003 agree."""
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext
    from sqlalchemy import MetaData

    from open_webui.internal.db import Base

    # Only the wiki tables: sorting all of upstream's tables is not what this test is about.
    metadata = MetaData()
    for name in WIKI_TABLES:
        Base.metadata.tables[name].to_metadata(metadata)

    def include_object(object, name, type_, reflected, compare_to):
        if type_ == 'table':
            return name in WIKI_TABLES
        return True

    async with get_async_db_context() as db:
        conn = await db.connection()

        def _diff(sync_conn):
            context = MigrationContext.configure(
                sync_conn, opts={'include_object': include_object, 'compare_type': False}
            )
            return compare_metadata(context, metadata)

        diff = await conn.run_sync(_diff)
    assert diff == []


async def test_wiki_crud_and_unique_root_folder():
    owner = _id()
    folder = _id()
    wiki = await Wikis.insert_new_wiki(owner, WikiForm(root_folder_id=folder, name='Datenbanken', config={'a': 1}))
    assert (await Wikis.get_wiki_by_id(wiki.id)).name == 'Datenbanken'
    assert (await Wikis.get_wiki_by_root_folder_id(folder)).id == wiki.id
    assert [w.id for w in await Wikis.get_wikis_by_user_id(owner)] == [wiki.id]
    assert [w.id for w in await Wikis.get_wikis_by_root_folder_ids([folder, _id()])] == [wiki.id]
    assert await Wikis.get_wikis_by_root_folder_ids([]) == []

    updated = await Wikis.update_wiki_by_id(wiki.id, WikiUpdateForm(config={'b': 2, 'a': None}))
    assert updated.name == 'Datenbanken'
    assert updated.config == {'b': 2}
    assert await Wikis.update_wiki_by_id(_id(), WikiUpdateForm(name='x')) is None

    with pytest.raises(IntegrityError):
        await Wikis.insert_new_wiki(owner, WikiForm(root_folder_id=folder, name='Doppelt'))


async def test_concept_upsert_paths_and_extra():
    wiki = await make_wiki()
    note_id = _id()

    with pytest.raises(ValueError):
        await Wikis.upsert_concept(wiki.id, note_id, WikiConceptForm(type='concept'))

    concept = await Wikis.upsert_concept(
        wiki.id,
        note_id,
        WikiConceptForm(
            path='db/postgresql',
            type='technology',
            description='Relationale Datenbank',
            sources=[{'ref': 'https://www.postgresql.org'}],
            extra={'x-custom': {'nested': True}},
        ),
    )
    assert concept.extra == {'x-custom': {'nested': True}}
    assert concept.sources == [{'ref': 'https://www.postgresql.org'}]

    # Only the fields that are set change.
    concept = await Wikis.upsert_concept(wiki.id, note_id, WikiConceptForm(status='deprecated'))
    assert (concept.path, concept.type, concept.status) == ('db/postgresql', 'technology', 'deprecated')
    concept = await Wikis.upsert_concept(wiki.id, note_id, WikiConceptForm(description=None))
    assert concept.description is None

    assert (await Wikis.get_concept_by_path(wiki.id, 'db/postgresql')).note_id == note_id
    assert await Wikis.get_concept_by_path(wiki.id, 'db/mysql') is None
    assert [c.note_id for c in await Wikis.get_concepts_by_wiki_id(wiki.id, type='technology')] == [note_id]
    assert await Wikis.get_concepts_by_wiki_id(wiki.id, type='person') == []
    assert [c.note_id for c in await Wikis.get_concepts_by_wiki_id(wiki.id, status='deprecated')] == [note_id]

    # A path is unique within a wiki, but not across wikis.
    with pytest.raises(IntegrityError):
        await Wikis.upsert_concept(wiki.id, _id(), WikiConceptForm(path='db/postgresql'))
    other = await make_wiki()
    await Wikis.upsert_concept(other.id, _id(), WikiConceptForm(path='db/postgresql'))

    assert await Wikis.delete_concept_by_note_id(note_id)
    assert await Wikis.get_concept_by_note_id(note_id) is None
    assert not await Wikis.delete_concept_by_note_id(note_id)


async def test_stale_concepts():
    wiki = await make_wiki()
    now = int(time.time())
    old, soon, never = _id(), _id(), _id()
    await Wikis.upsert_concept(wiki.id, soon, WikiConceptForm(path='b', stale_after=now + 3600))
    await Wikis.upsert_concept(wiki.id, old, WikiConceptForm(path='a', stale_after=now - 3600))
    await Wikis.upsert_concept(wiki.id, never, WikiConceptForm(path='c'))
    assert [c.note_id for c in await Wikis.get_stale_concepts(wiki.id, now=now)] == [old]
    assert [c.note_id for c in await Wikis.get_stale_concepts(wiki.id, now=now + 7200)] == [old, soon]


async def test_sources():
    wiki = await make_wiki()
    user = _id()
    first = await Wikis.insert_new_source(wiki.id, user, WikiSourceForm(kind='url', ref='https://a.example', hash='h1'))
    second = await Wikis.insert_new_source(
        wiki.id, user, WikiSourceForm(kind='url', ref='https://a.example', hash='h2')
    )
    await Wikis.insert_new_source(wiki.id, user, WikiSourceForm(kind='file', ref='file-1', title='PDF'))
    assert {s.hash for s in await Wikis.get_sources_by_ref(wiki.id, 'url', 'https://a.example')} == {'h1', 'h2'}
    assert len(await Wikis.get_sources_by_wiki_id(wiki.id)) == 3
    assert len(await Wikis.get_sources_by_wiki_id(wiki.id, limit=2)) == 2
    assert (await Wikis.get_source_by_id(first.id)).ref == 'https://a.example'
    assert await Wikis.delete_source_by_id(second.id)
    assert await Wikis.get_source_by_id(second.id) is None

    with pytest.raises(ValidationError):
        WikiSourceForm(kind='video', ref='x')


async def test_job_lifecycle():
    wiki = await make_wiki()
    job = await Wikis.insert_new_job(wiki.id, _id(), WikiJobForm(kind='ingest', model='gpt', input={'sources': ['s1']}))
    assert job.status == 'queued' and job.started_at is None

    running = await Wikis.start_job(job.id)
    assert running.status == 'running' and running.started_at is not None
    # A second worker cannot start it again.
    assert await Wikis.start_job(job.id) is None

    done = await Wikis.finish_job(job.id, 'succeeded', result={'created': 2}, usage={'total_tokens': 123})
    assert (done.status, done.result, done.usage) == ('succeeded', {'created': 2}, {'total_tokens': 123})
    assert done.finished_at is not None
    assert await Wikis.finish_job(job.id, 'failed') is None
    with pytest.raises(ValueError):
        await Wikis.finish_job(job.id, 'running')

    queued = await Wikis.insert_new_job(wiki.id, _id(), WikiJobForm(kind='lint'))
    assert [j.id for j in await Wikis.get_jobs_by_wiki_id(wiki.id, status='queued')] == [queued.id]
    assert {j.id for j in await Wikis.get_jobs_by_wiki_id(wiki.id)} == {job.id, queued.id}
    cancelled = await Wikis.finish_job(queued.id, 'cancelled')
    assert cancelled.status == 'cancelled' and cancelled.started_at is None


async def test_changes_for_undo():
    wiki = await make_wiki()
    job = await Wikis.insert_new_job(wiki.id, _id(), WikiJobForm(kind='ingest'))
    note_id = _id()
    created = await Wikis.insert_new_change(
        wiki.id,
        WikiChangeForm(job_id=job.id, note_id=note_id, action='create', after={'title': 'A'}, actor='model:gpt'),
    )
    updated = await Wikis.insert_new_change(
        wiki.id,
        WikiChangeForm(job_id=job.id, note_id=note_id, action='update', before={'title': 'A'}, after={'title': 'B'}),
    )
    await Wikis.insert_new_change(wiki.id, WikiChangeForm(note_id=_id(), action='deprecate', actor='user:1'))

    assert created.status == 'applied' and created.before is None
    assert [c.id for c in await Wikis.get_changes_by_job_id(job.id)] == [created.id, updated.id]
    assert {c.id for c in await Wikis.get_changes_by_note_id(note_id)} == {created.id, updated.id}
    assert len(await Wikis.get_changes_by_wiki_id(wiki.id)) == 3

    assert await Wikis.mark_change_reverted(updated.id)
    assert not await Wikis.mark_change_reverted(updated.id)
    assert (await Wikis.get_change_by_id(updated.id)).status == 'reverted'

    with pytest.raises(ValidationError):
        WikiChangeForm(note_id='n', action='delete')


async def test_log():
    wiki = await make_wiki()
    folder = _id()
    await Wikis.insert_new_log_entry(wiki.id, WikiLogForm(date='2020-01-01', kind='ingest', text='erster'))
    await Wikis.insert_new_log_entry(
        wiki.id, WikiLogForm(date='2020-01-02', kind='ingest', text='zweiter', note_ids=['n1'], folder_id=folder)
    )
    await Wikis.insert_new_log_entry(wiki.id, WikiLogForm(date='2020-01-02', kind='lint', text='dritter'))
    today = await Wikis.insert_new_log_entry(wiki.id, WikiLogForm(kind='query', text='heute'))
    assert today.date == time.strftime('%Y-%m-%d', time.gmtime(today.created_at // 1_000_000_000))

    entries = await Wikis.get_log_by_wiki_id(wiki.id, date_to='2020-01-02')
    assert [e.text for e in entries] == ['zweiter', 'dritter', 'erster']
    assert [e.text for e in await Wikis.get_log_by_wiki_id(wiki.id, folder_id=folder)] == ['zweiter']
    assert [e.text for e in await Wikis.get_log_by_wiki_id(wiki.id, date_from='2020-01-02', date_to='2020-01-02')] == [
        'zweiter',
        'dritter',
    ]
    assert entries[0].note_ids == ['n1']

    with pytest.raises(ValidationError):
        WikiLogForm(date='2.12.2026', kind='x', text='y')


async def test_settings():
    key = f'test-{_id()}'
    assert await Wikis.get_setting(key, default='fallback') == 'fallback'
    await Wikis.set_setting(key, {'autonomy': 'autonom', 'models': ['a', 'b']})
    await Wikis.set_setting(key, {'autonomy': 'vorschlaege'})
    assert await Wikis.get_setting(key) == {'autonomy': 'vorschlaege'}
    assert (await Wikis.get_settings())[key] == {'autonomy': 'vorschlaege'}
    assert await Wikis.delete_setting(key)
    assert await Wikis.get_setting(key) is None


async def test_delete_wiki_removes_all_rows():
    wiki = await make_wiki()
    keep = await make_wiki()
    user = _id()
    note_id = _id()
    await Wikis.upsert_concept(wiki.id, note_id, WikiConceptForm(path='a'))
    await Wikis.upsert_concept(keep.id, _id(), WikiConceptForm(path='a'))
    await Wikis.insert_new_source(wiki.id, user, WikiSourceForm(kind='note', ref='n'))
    job = await Wikis.insert_new_job(wiki.id, user, WikiJobForm(kind='export'))
    await Wikis.insert_new_change(wiki.id, WikiChangeForm(job_id=job.id, note_id=note_id, action='create'))
    await Wikis.insert_new_log_entry(wiki.id, WikiLogForm(kind='export', text='x'))

    assert await Wikis.delete_wiki_by_id(wiki.id)
    assert await Wikis.get_wiki_by_id(wiki.id) is None
    assert await Wikis.get_concepts_by_wiki_id(wiki.id) == []
    assert await Wikis.get_sources_by_wiki_id(wiki.id) == []
    assert await Wikis.get_jobs_by_wiki_id(wiki.id) == []
    assert await Wikis.get_changes_by_wiki_id(wiki.id) == []
    assert await Wikis.get_log_by_wiki_id(wiki.id) == []
    assert len(await Wikis.get_concepts_by_wiki_id(keep.id)) == 1
    assert not await Wikis.delete_wiki_by_id(wiki.id)
