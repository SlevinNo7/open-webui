"""Tables and data access of the LLM wiki (fork:notes-graph).

Timestamps of rows (``created_at``, ``updated_at``, ``ingested_at``, ``started_at``,
``finished_at``) are Unix epoch **nanoseconds**, like ``note.updated_at`` and the rest of the
fork. Within one process they strictly increase, so changes of a job keep their order for
undo. ``stale_after`` and ``wiki_source.last_modified`` come from outside (OKF frontmatter,
file metadata) and are epoch **seconds**. ``wiki_log.date`` is a ``YYYY-MM-DD`` string,
because the log is grouped by day.

There are no foreign keys, like in the rest of the fork: upstream may delete notes and
folders without knowing about these tables. ``Wikis.delete_wiki`` removes the rows of all
wiki tables itself, and readers must cope with a ``note_id`` whose note is gone.
"""

import re
import threading
import time
import uuid
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import JSON, BigInteger, Column, Index, Text, UniqueConstraint, delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from open_webui.internal.db import Base, get_async_db_context

WIKI_TABLES = (
    'wiki',
    'wiki_concept',
    'wiki_source',
    'wiki_job',
    'wiki_change',
    'wiki_log',
    'wiki_settings',
)

SourceKind = Literal['file', 'knowledge', 'url', 'chat', 'note']
JobKind = Literal['ingest', 'lint', 'query', 'import', 'export']
JobStatus = Literal['queued', 'running', 'succeeded', 'failed', 'cancelled']
ChangeAction = Literal['create', 'update', 'deprecate', 'revert']
# 'pending' is a proposal waiting for review (autonomy 'suggest' or 'draft'); accepting it makes
# it 'applied', rejecting it 'rejected'. Only 'applied' changes can be undone.
ChangeStatus = Literal['applied', 'reverted', 'pending', 'rejected']

JOB_DONE_STATUSES = ('succeeded', 'failed', 'cancelled')
_DATE_RE = re.compile(r'^\d{4}-\d{2}-\d{2}$')


_last_now = 0
_now_lock = threading.Lock()


def _now() -> int:
    """Epoch nanoseconds, strictly increasing within the process (clocks can be coarse)."""
    global _last_now
    with _now_lock:
        _last_now = max(time.time_ns(), _last_now + 1)
        return _last_now


def _new_id() -> str:
    return str(uuid.uuid4())


####################
# Tables
####################


class Wiki(Base):
    """One wiki: a note folder (and its subfolders) the LLM maintains."""

    __tablename__ = 'wiki'

    id = Column(Text, primary_key=True)
    user_id = Column(Text, nullable=False)
    # A folder belongs to at most one wiki.
    root_folder_id = Column(Text, nullable=False)
    name = Column(Text, nullable=False)
    # Per wiki settings (model, autonomy, prompts, ...); defaults come from wiki_settings.
    config = Column(JSON, nullable=True)
    created_at = Column(BigInteger, nullable=False)
    updated_at = Column(BigInteger, nullable=False)

    __table_args__ = (
        UniqueConstraint('root_folder_id', name='uq_wiki_root_folder_id'),
        Index('ix_wiki_user_id', 'user_id'),
    )


class WikiConcept(Base):
    """OKF metadata of one note of a wiki. The note itself stays in upstream's ``note`` table."""

    __tablename__ = 'wiki_concept'

    note_id = Column(Text, primary_key=True)
    wiki_id = Column(Text, nullable=False)
    # Concept path inside the wiki, e.g. 'datenbanken/postgresql' (without '.md').
    path = Column(Text, nullable=False)
    type = Column(Text, nullable=True)
    description = Column(Text, nullable=True)
    status = Column(Text, nullable=True)
    superseded_by = Column(Text, nullable=True)
    resource = Column(Text, nullable=True)
    stale_after = Column(BigInteger, nullable=True)
    generated = Column(JSON, nullable=True)
    verified = Column(JSON, nullable=True)
    sources = Column(JSON, nullable=True)
    usage_window = Column(JSON, nullable=True)
    # Frontmatter keys this version does not know, kept so an export round-trips them.
    extra = Column(JSON, nullable=True)
    updated_at = Column(BigInteger, nullable=False)

    __table_args__ = (
        UniqueConstraint('wiki_id', 'path', name='uq_wiki_concept_wiki_id_path'),
        Index('ix_wiki_concept_type', 'type'),
        Index('ix_wiki_concept_stale_after', 'stale_after'),
    )


class WikiSource(Base):
    """A raw source a wiki has ingested: a file, a knowledge base, a URL, a chat or a note."""

    __tablename__ = 'wiki_source'

    id = Column(Text, primary_key=True)
    wiki_id = Column(Text, nullable=False)
    user_id = Column(Text, nullable=False)
    kind = Column(Text, nullable=False)
    # Id or URL of the source, depending on kind.
    ref = Column(Text, nullable=False)
    title = Column(Text, nullable=True)
    # Content hash, so an unchanged source is not ingested twice.
    hash = Column(Text, nullable=True)
    author = Column(Text, nullable=True)
    last_modified = Column(BigInteger, nullable=True)
    ingested_at = Column(BigInteger, nullable=False)

    __table_args__ = (Index('ix_wiki_source_wiki_id_kind_ref', 'wiki_id', 'kind', 'ref'),)


class WikiJob(Base):
    """One LLM run on a wiki: ingest, lint, query, import or export."""

    __tablename__ = 'wiki_job'

    id = Column(Text, primary_key=True)
    wiki_id = Column(Text, nullable=False)
    user_id = Column(Text, nullable=False)
    kind = Column(Text, nullable=False)
    status = Column(Text, nullable=False)
    model = Column(Text, nullable=True)
    input = Column(JSON, nullable=True)
    result = Column(JSON, nullable=True)
    # Token counts etc. as the model reported them.
    usage = Column(JSON, nullable=True)
    created_at = Column(BigInteger, nullable=False)
    started_at = Column(BigInteger, nullable=True)
    finished_at = Column(BigInteger, nullable=True)

    __table_args__ = (
        Index('ix_wiki_job_wiki_id_created_at', 'wiki_id', 'created_at'),
        Index('ix_wiki_job_status', 'status'),
    )


class WikiChange(Base):
    """One change to one note, with enough state before and after to undo it."""

    __tablename__ = 'wiki_change'

    id = Column(Text, primary_key=True)
    # NULL for changes made outside a job, e.g. by hand through the wiki API.
    job_id = Column(Text, nullable=True)
    wiki_id = Column(Text, nullable=False)
    note_id = Column(Text, nullable=False)
    action = Column(Text, nullable=False)
    # Snapshot of title, content and concept fields; NULL before a create.
    before = Column(JSON, nullable=True)
    after = Column(JSON, nullable=True)
    status = Column(Text, nullable=False)
    # 'human:<user id>', the agent actor of the model (runtime.agent_actor) or 'process:wiki-lint'.
    actor = Column(Text, nullable=True)
    created_at = Column(BigInteger, nullable=False)

    __table_args__ = (
        Index('ix_wiki_change_job_id', 'job_id'),
        Index('ix_wiki_change_wiki_id_created_at', 'wiki_id', 'created_at'),
        Index('ix_wiki_change_note_id', 'note_id'),
    )


class WikiLog(Base):
    """Human readable log of a wiki (OKF log.md), one row per entry."""

    __tablename__ = 'wiki_log'

    id = Column(Text, primary_key=True)
    wiki_id = Column(Text, nullable=False)
    # Folder the entry belongs to; a log.md can live in any folder of the wiki.
    folder_id = Column(Text, nullable=True)
    date = Column(Text, nullable=False)
    kind = Column(Text, nullable=False)
    text = Column(Text, nullable=False)
    note_ids = Column(JSON, nullable=True)
    actor = Column(Text, nullable=True)
    created_at = Column(BigInteger, nullable=False)

    __table_args__ = (Index('ix_wiki_log_wiki_id_date', 'wiki_id', 'date'),)


class WikiSettings(Base):
    """Global wiki settings set by an admin (defaults for every wiki)."""

    __tablename__ = 'wiki_settings'

    key = Column(Text, primary_key=True)
    value = Column(JSON, nullable=True)
    updated_at = Column(BigInteger, nullable=False)


####################
# Pydantic models
####################


class WikiModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    user_id: str
    root_folder_id: str
    name: str
    config: dict | None = None
    created_at: int
    updated_at: int


class WikiForm(BaseModel):
    root_folder_id: str
    name: str
    config: dict | None = None


class WikiUpdateForm(BaseModel):
    name: str | None = None
    config: dict | None = None


class WikiConceptModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    note_id: str
    wiki_id: str
    path: str
    type: str | None = None
    description: str | None = None
    status: str | None = None
    superseded_by: str | None = None
    resource: str | None = None
    stale_after: int | None = None
    generated: Any | None = None
    verified: Any | None = None
    sources: Any | None = None
    usage_window: Any | None = None
    extra: dict | None = None
    updated_at: int


class WikiConceptForm(BaseModel):
    """Fields to write. On an update only the fields that were set are changed."""

    path: str | None = None
    type: str | None = None
    description: str | None = None
    status: str | None = None
    superseded_by: str | None = None
    resource: str | None = None
    stale_after: int | None = None
    generated: Any | None = None
    verified: Any | None = None
    sources: Any | None = None
    usage_window: Any | None = None
    extra: dict | None = None


class WikiSourceModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    wiki_id: str
    user_id: str
    kind: SourceKind
    ref: str
    title: str | None = None
    hash: str | None = None
    author: str | None = None
    last_modified: int | None = None
    ingested_at: int


class WikiSourceForm(BaseModel):
    kind: SourceKind
    ref: str
    title: str | None = None
    hash: str | None = None
    author: str | None = None
    last_modified: int | None = None


class WikiJobModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    wiki_id: str
    user_id: str
    kind: JobKind
    status: JobStatus
    model: str | None = None
    input: Any | None = None
    result: Any | None = None
    usage: dict | None = None
    created_at: int
    started_at: int | None = None
    finished_at: int | None = None


class WikiJobForm(BaseModel):
    kind: JobKind
    model: str | None = None
    input: Any | None = None


class WikiChangeModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    job_id: str | None = None
    wiki_id: str
    note_id: str
    action: ChangeAction
    before: dict | None = None
    after: dict | None = None
    status: ChangeStatus
    actor: str | None = None
    created_at: int


class WikiChangeForm(BaseModel):
    job_id: str | None = None
    note_id: str
    action: ChangeAction
    before: dict | None = None
    after: dict | None = None
    actor: str | None = None


class WikiLogModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    wiki_id: str
    folder_id: str | None = None
    date: str
    kind: str
    text: str
    note_ids: list[str] | None = None
    actor: str | None = None
    created_at: int


class WikiLogForm(BaseModel):
    folder_id: str | None = None
    # Defaults to today (UTC).
    date: str | None = None
    kind: str
    text: str
    note_ids: list[str] = Field(default_factory=list)
    actor: str | None = None

    @field_validator('date')
    @classmethod
    def _check_date(cls, value: str | None) -> str | None:
        if value is not None and not _DATE_RE.match(value):
            raise ValueError('date must be YYYY-MM-DD')
        return value


class WikiSettingModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    key: str
    value: Any | None = None
    updated_at: int


####################
# Data access
####################


class WikiTable:
    # ---- wiki ----

    async def insert_new_wiki(self, user_id: str, form: WikiForm, db: AsyncSession | None = None) -> WikiModel:
        """Raises ``sqlalchemy.exc.IntegrityError`` if the folder already is the root of a wiki."""
        async with get_async_db_context(db) as db:
            now = _now()
            row = Wiki(id=_new_id(), user_id=user_id, **form.model_dump(), created_at=now, updated_at=now)
            db.add(row)
            await db.commit()
            return WikiModel.model_validate(row)

    async def get_wiki_by_id(self, id: str, db: AsyncSession | None = None) -> WikiModel | None:
        async with get_async_db_context(db) as db:
            row = await db.get(Wiki, id)
            return WikiModel.model_validate(row) if row else None

    async def get_wiki_by_root_folder_id(self, folder_id: str, db: AsyncSession | None = None) -> WikiModel | None:
        async with get_async_db_context(db) as db:
            row = (await db.execute(select(Wiki).where(Wiki.root_folder_id == folder_id))).scalars().first()
            return WikiModel.model_validate(row) if row else None

    async def get_wikis_by_user_id(self, user_id: str, db: AsyncSession | None = None) -> list[WikiModel]:
        async with get_async_db_context(db) as db:
            rows = (await db.execute(select(Wiki).where(Wiki.user_id == user_id).order_by(Wiki.name))).scalars()
            return [WikiModel.model_validate(row) for row in rows]

    async def get_wikis_by_root_folder_ids(
        self, folder_ids: list[str], db: AsyncSession | None = None
    ) -> list[WikiModel]:
        """Wikis rooted in any of the folders, e.g. the folders a viewer may read."""
        if not folder_ids:
            return []
        async with get_async_db_context(db) as db:
            rows = (await db.execute(select(Wiki).where(Wiki.root_folder_id.in_(folder_ids)))).scalars()
            return [WikiModel.model_validate(row) for row in rows]

    async def update_wiki_by_id(
        self, id: str, form: WikiUpdateForm, db: AsyncSession | None = None
    ) -> WikiModel | None:
        """Updates the fields that were set. ``config`` is merged key by key; a key set to None is removed."""
        values = form.model_dump(exclude_unset=True)
        async with get_async_db_context(db) as db:
            row = await db.get(Wiki, id)
            if not row:
                return None
            if 'name' in values and values['name'] is not None:
                row.name = values['name']
            if 'config' in values:
                merged = {**(row.config or {}), **(values['config'] or {})}
                row.config = {key: value for key, value in merged.items() if value is not None}
            row.updated_at = _now()
            await db.commit()
            await db.refresh(row)
            return WikiModel.model_validate(row)

    async def delete_wiki_by_id(self, id: str, db: AsyncSession | None = None) -> bool:
        """Deletes the wiki and every row of it in the other wiki tables. The notes stay."""
        async with get_async_db_context(db) as db:
            for table in (WikiConcept, WikiSource, WikiJob, WikiChange, WikiLog):
                await db.execute(delete(table).where(table.wiki_id == id))
            result = await db.execute(delete(Wiki).where(Wiki.id == id))
            await db.commit()
            return bool(result.rowcount)

    # ---- concepts ----

    async def upsert_concept(
        self, wiki_id: str, note_id: str, form: WikiConceptForm, db: AsyncSession | None = None
    ) -> WikiConceptModel:
        """Creates the concept of a note or updates the fields set in ``form``.

        A new concept needs a ``path``. A note belongs to one wiki; upserting it into another
        wiki moves it. Raises ``IntegrityError`` if the path is taken in the wiki.
        """
        values = form.model_dump(exclude_unset=True)
        async with get_async_db_context(db) as db:
            row = await db.get(WikiConcept, note_id)
            if row is None:
                if not values.get('path'):
                    raise ValueError('A new concept needs a path')
                row = WikiConcept(note_id=note_id, wiki_id=wiki_id, **values, updated_at=_now())
                db.add(row)
            else:
                row.wiki_id = wiki_id
                for key, value in values.items():
                    if key == 'path' and not value:
                        continue
                    setattr(row, key, value)
                row.updated_at = _now()
            await db.commit()
            await db.refresh(row)
            return WikiConceptModel.model_validate(row)

    async def get_concept_by_note_id(self, note_id: str, db: AsyncSession | None = None) -> WikiConceptModel | None:
        async with get_async_db_context(db) as db:
            row = await db.get(WikiConcept, note_id)
            return WikiConceptModel.model_validate(row) if row else None

    async def get_concept_by_path(
        self, wiki_id: str, path: str, db: AsyncSession | None = None
    ) -> WikiConceptModel | None:
        async with get_async_db_context(db) as db:
            stmt = select(WikiConcept).where(WikiConcept.wiki_id == wiki_id, WikiConcept.path == path)
            row = (await db.execute(stmt)).scalars().first()
            return WikiConceptModel.model_validate(row) if row else None

    async def get_concepts_by_wiki_id(
        self,
        wiki_id: str,
        type: str | None = None,
        status: str | None = None,
        db: AsyncSession | None = None,
    ) -> list[WikiConceptModel]:
        async with get_async_db_context(db) as db:
            stmt = select(WikiConcept).where(WikiConcept.wiki_id == wiki_id)
            if type is not None:
                stmt = stmt.where(WikiConcept.type == type)
            if status is not None:
                stmt = stmt.where(WikiConcept.status == status)
            rows = (await db.execute(stmt.order_by(WikiConcept.path))).scalars()
            return [WikiConceptModel.model_validate(row) for row in rows]

    async def get_stale_concepts(
        self, wiki_id: str, now: int | None = None, db: AsyncSession | None = None
    ) -> list[WikiConceptModel]:
        """Concepts whose ``stale_after`` (epoch seconds) has passed, oldest first (input for lint)."""
        async with get_async_db_context(db) as db:
            stmt = (
                select(WikiConcept)
                .where(
                    WikiConcept.wiki_id == wiki_id,
                    WikiConcept.stale_after.is_not(None),
                    WikiConcept.stale_after <= (now if now is not None else int(time.time())),
                )
                .order_by(WikiConcept.stale_after)
            )
            return [WikiConceptModel.model_validate(row) for row in (await db.execute(stmt)).scalars()]

    async def delete_concept_by_note_id(self, note_id: str, db: AsyncSession | None = None) -> bool:
        async with get_async_db_context(db) as db:
            result = await db.execute(delete(WikiConcept).where(WikiConcept.note_id == note_id))
            await db.commit()
            return bool(result.rowcount)

    # ---- sources ----

    async def insert_new_source(
        self, wiki_id: str, user_id: str, form: WikiSourceForm, db: AsyncSession | None = None
    ) -> WikiSourceModel:
        async with get_async_db_context(db) as db:
            row = WikiSource(id=_new_id(), wiki_id=wiki_id, user_id=user_id, **form.model_dump(), ingested_at=_now())
            db.add(row)
            await db.commit()
            return WikiSourceModel.model_validate(row)

    async def get_source_by_id(self, id: str, db: AsyncSession | None = None) -> WikiSourceModel | None:
        async with get_async_db_context(db) as db:
            row = await db.get(WikiSource, id)
            return WikiSourceModel.model_validate(row) if row else None

    async def get_sources_by_ref(
        self, wiki_id: str, kind: SourceKind, ref: str, db: AsyncSession | None = None
    ) -> list[WikiSourceModel]:
        """Every ingest of one source, newest first; compare ``hash`` to skip unchanged ones."""
        async with get_async_db_context(db) as db:
            stmt = (
                select(WikiSource)
                .where(WikiSource.wiki_id == wiki_id, WikiSource.kind == kind, WikiSource.ref == ref)
                .order_by(WikiSource.ingested_at.desc())
            )
            return [WikiSourceModel.model_validate(row) for row in (await db.execute(stmt)).scalars()]

    async def get_sources_by_wiki_id(
        self, wiki_id: str, skip: int = 0, limit: int = 100, db: AsyncSession | None = None
    ) -> list[WikiSourceModel]:
        async with get_async_db_context(db) as db:
            stmt = (
                select(WikiSource)
                .where(WikiSource.wiki_id == wiki_id)
                .order_by(WikiSource.ingested_at.desc())
                .offset(skip)
                .limit(limit)
            )
            return [WikiSourceModel.model_validate(row) for row in (await db.execute(stmt)).scalars()]

    async def delete_source_by_id(self, id: str, db: AsyncSession | None = None) -> bool:
        async with get_async_db_context(db) as db:
            result = await db.execute(delete(WikiSource).where(WikiSource.id == id))
            await db.commit()
            return bool(result.rowcount)

    # ---- jobs ----

    async def insert_new_job(
        self, wiki_id: str, user_id: str, form: WikiJobForm, db: AsyncSession | None = None
    ) -> WikiJobModel:
        async with get_async_db_context(db) as db:
            row = WikiJob(
                id=_new_id(), wiki_id=wiki_id, user_id=user_id, status='queued', **form.model_dump(), created_at=_now()
            )
            db.add(row)
            await db.commit()
            return WikiJobModel.model_validate(row)

    async def get_job_by_id(self, id: str, db: AsyncSession | None = None) -> WikiJobModel | None:
        async with get_async_db_context(db) as db:
            row = await db.get(WikiJob, id)
            return WikiJobModel.model_validate(row) if row else None

    async def get_jobs_by_wiki_id(
        self,
        wiki_id: str,
        status: JobStatus | None = None,
        skip: int = 0,
        limit: int = 50,
        db: AsyncSession | None = None,
    ) -> list[WikiJobModel]:
        async with get_async_db_context(db) as db:
            stmt = select(WikiJob).where(WikiJob.wiki_id == wiki_id)
            if status is not None:
                stmt = stmt.where(WikiJob.status == status)
            stmt = stmt.order_by(WikiJob.created_at.desc(), WikiJob.id).offset(skip).limit(limit)
            return [WikiJobModel.model_validate(row) for row in (await db.execute(stmt)).scalars()]

    async def start_job(self, id: str, db: AsyncSession | None = None) -> WikiJobModel | None:
        """Moves a queued job to running. Returns None if it was not queued, so two workers never both run it."""
        async with get_async_db_context(db) as db:
            result = await db.execute(
                update(WikiJob)
                .where(WikiJob.id == id, WikiJob.status == 'queued')
                .values(status='running', started_at=_now())
                .execution_options(synchronize_session=False)
            )
            await db.commit()
            if not result.rowcount:
                return None
            return await self.get_job_by_id(id, db=db)

    async def finish_job(
        self,
        id: str,
        status: Literal['succeeded', 'failed', 'cancelled'],
        result: Any | None = None,
        usage: dict | None = None,
        db: AsyncSession | None = None,
    ) -> WikiJobModel | None:
        """Ends a queued or running job. Returns None if the job is unknown or already ended."""
        if status not in JOB_DONE_STATUSES:
            raise ValueError(f'Not a final job status: {status}')
        async with get_async_db_context(db) as db:
            res = await db.execute(
                update(WikiJob)
                .where(WikiJob.id == id, WikiJob.status.in_(('queued', 'running')))
                .values(status=status, result=result, usage=usage, finished_at=_now())
                .execution_options(synchronize_session=False)
            )
            await db.commit()
            if not res.rowcount:
                return None
            return await self.get_job_by_id(id, db=db)

    # ---- changes ----

    async def insert_new_change(
        self, wiki_id: str, form: WikiChangeForm, status: ChangeStatus = 'applied', db: AsyncSession | None = None
    ) -> WikiChangeModel:
        async with get_async_db_context(db) as db:
            row = WikiChange(id=_new_id(), wiki_id=wiki_id, status=status, **form.model_dump(), created_at=_now())
            db.add(row)
            await db.commit()
            return WikiChangeModel.model_validate(row)

    async def get_change_by_id(self, id: str, db: AsyncSession | None = None) -> WikiChangeModel | None:
        async with get_async_db_context(db) as db:
            row = await db.get(WikiChange, id)
            return WikiChangeModel.model_validate(row) if row else None

    async def get_changes_by_job_id(self, job_id: str, db: AsyncSession | None = None) -> list[WikiChangeModel]:
        """Changes of a job in the order they were made; undo walks them backwards."""
        async with get_async_db_context(db) as db:
            stmt = select(WikiChange).where(WikiChange.job_id == job_id).order_by(WikiChange.created_at, WikiChange.id)
            return [WikiChangeModel.model_validate(row) for row in (await db.execute(stmt)).scalars()]

    async def get_changes_by_note_id(
        self, note_id: str, limit: int = 50, db: AsyncSession | None = None
    ) -> list[WikiChangeModel]:
        async with get_async_db_context(db) as db:
            stmt = (
                select(WikiChange)
                .where(WikiChange.note_id == note_id)
                .order_by(WikiChange.created_at.desc(), WikiChange.id)
                .limit(limit)
            )
            return [WikiChangeModel.model_validate(row) for row in (await db.execute(stmt)).scalars()]

    async def get_changes_by_wiki_id(
        self, wiki_id: str, skip: int = 0, limit: int = 50, db: AsyncSession | None = None
    ) -> list[WikiChangeModel]:
        async with get_async_db_context(db) as db:
            stmt = (
                select(WikiChange)
                .where(WikiChange.wiki_id == wiki_id)
                .order_by(WikiChange.created_at.desc(), WikiChange.id)
                .offset(skip)
                .limit(limit)
            )
            return [WikiChangeModel.model_validate(row) for row in (await db.execute(stmt)).scalars()]

    async def get_changes(
        self,
        wiki_id: str,
        *,
        note_id: str | None = None,
        job_id: str | None = None,
        status: ChangeStatus | None = None,
        skip: int = 0,
        limit: int = 50,
        db: AsyncSession | None = None,
    ) -> list[WikiChangeModel]:
        """Changes of a wiki, newest first, optionally of one note, one job or with one status."""
        async with get_async_db_context(db) as db:
            stmt = select(WikiChange).where(WikiChange.wiki_id == wiki_id)
            if note_id is not None:
                stmt = stmt.where(WikiChange.note_id == note_id)
            if job_id is not None:
                stmt = stmt.where(WikiChange.job_id == job_id)
            if status is not None:
                stmt = stmt.where(WikiChange.status == status)
            stmt = stmt.order_by(WikiChange.created_at.desc(), WikiChange.id).offset(skip).limit(limit)
            return [WikiChangeModel.model_validate(row) for row in (await db.execute(stmt)).scalars()]

    async def update_change(
        self, id: str, from_status: ChangeStatus, values: dict, db: AsyncSession | None = None
    ) -> WikiChangeModel | None:
        """Sets ``values`` (status, note_id, before, after) if the change still has ``from_status``.

        None when it is unknown or another request changed its status first.
        """
        allowed = {k: v for k, v in values.items() if k in ('status', 'note_id', 'before', 'after')}
        async with get_async_db_context(db) as db:
            result = await db.execute(
                update(WikiChange)
                .where(WikiChange.id == id, WikiChange.status == from_status)
                .values(**allowed)
                .execution_options(synchronize_session=False)
            )
            await db.commit()
            if not result.rowcount:
                return None
        return await self.get_change_by_id(id)

    async def mark_change_reverted(self, id: str, db: AsyncSession | None = None) -> bool:
        """Marks an applied change as reverted. False if it is unknown or was reverted already."""
        async with get_async_db_context(db) as db:
            result = await db.execute(
                update(WikiChange)
                .where(WikiChange.id == id, WikiChange.status == 'applied')
                .values(status='reverted')
                .execution_options(synchronize_session=False)
            )
            await db.commit()
            return bool(result.rowcount)

    # ---- log ----

    async def insert_new_log_entry(
        self, wiki_id: str, form: WikiLogForm, db: AsyncSession | None = None
    ) -> WikiLogModel:
        async with get_async_db_context(db) as db:
            now = _now()
            values = form.model_dump()
            values['date'] = values['date'] or time.strftime('%Y-%m-%d', time.gmtime(now // 1_000_000_000))
            row = WikiLog(id=_new_id(), wiki_id=wiki_id, **values, created_at=now)
            db.add(row)
            await db.commit()
            return WikiLogModel.model_validate(row)

    async def get_log_by_wiki_id(
        self,
        wiki_id: str,
        folder_id: str | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
        limit: int = 200,
        db: AsyncSession | None = None,
    ) -> list[WikiLogModel]:
        """Entries newest day first, and within a day in the order they were written."""
        async with get_async_db_context(db) as db:
            stmt = select(WikiLog).where(WikiLog.wiki_id == wiki_id)
            if folder_id is not None:
                stmt = stmt.where(WikiLog.folder_id == folder_id)
            if date_from is not None:
                stmt = stmt.where(WikiLog.date >= date_from)
            if date_to is not None:
                stmt = stmt.where(WikiLog.date <= date_to)
            stmt = stmt.order_by(WikiLog.date.desc(), WikiLog.created_at, WikiLog.id).limit(limit)
            return [WikiLogModel.model_validate(row) for row in (await db.execute(stmt)).scalars()]

    # ---- settings ----

    async def get_setting(self, key: str, default: Any = None, db: AsyncSession | None = None) -> Any:
        async with get_async_db_context(db) as db:
            row = await db.get(WikiSettings, key)
            return row.value if row is not None else default

    async def get_settings(self, db: AsyncSession | None = None) -> dict[str, Any]:
        async with get_async_db_context(db) as db:
            return {row.key: row.value for row in (await db.execute(select(WikiSettings))).scalars()}

    async def set_setting(self, key: str, value: Any, db: AsyncSession | None = None) -> WikiSettingModel:
        async with get_async_db_context(db) as db:
            row = await db.get(WikiSettings, key)
            if row is None:
                row = WikiSettings(key=key, value=value, updated_at=_now())
                db.add(row)
            else:
                row.value = value
                row.updated_at = _now()
            await db.commit()
            await db.refresh(row)
            return WikiSettingModel.model_validate(row)

    async def delete_setting(self, key: str, db: AsyncSession | None = None) -> bool:
        async with get_async_db_context(db) as db:
            result = await db.execute(delete(WikiSettings).where(WikiSettings.key == key))
            await db.commit()
            return bool(result.rowcount)


Wikis = WikiTable()
