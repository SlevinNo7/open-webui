"""Create the LLM wiki tables

Revision ID: ng0003
Revises: ng0002
Create Date: 2026-12-02 23:30:00.000000

"""

import sqlalchemy as sa
from alembic import op

revision = 'ng0003'
down_revision = 'ng0002'
branch_labels = None
depends_on = None


def _tables():
    return {
        'wiki': (
            [
                sa.Column('id', sa.Text(), primary_key=True),
                sa.Column('user_id', sa.Text(), nullable=False),
                sa.Column('root_folder_id', sa.Text(), nullable=False),
                sa.Column('name', sa.Text(), nullable=False),
                sa.Column('config', sa.JSON(), nullable=True),
                sa.Column('created_at', sa.BigInteger(), nullable=False),
                sa.Column('updated_at', sa.BigInteger(), nullable=False),
                sa.UniqueConstraint('root_folder_id', name='uq_wiki_root_folder_id'),
            ],
            [('ix_wiki_user_id', ['user_id'])],
        ),
        'wiki_concept': (
            [
                sa.Column('note_id', sa.Text(), primary_key=True),
                sa.Column('wiki_id', sa.Text(), nullable=False),
                sa.Column('path', sa.Text(), nullable=False),
                sa.Column('type', sa.Text(), nullable=True),
                sa.Column('description', sa.Text(), nullable=True),
                sa.Column('status', sa.Text(), nullable=True),
                sa.Column('superseded_by', sa.Text(), nullable=True),
                sa.Column('resource', sa.Text(), nullable=True),
                sa.Column('stale_after', sa.BigInteger(), nullable=True),
                sa.Column('generated', sa.JSON(), nullable=True),
                sa.Column('verified', sa.JSON(), nullable=True),
                sa.Column('sources', sa.JSON(), nullable=True),
                sa.Column('usage_window', sa.JSON(), nullable=True),
                sa.Column('extra', sa.JSON(), nullable=True),
                sa.Column('updated_at', sa.BigInteger(), nullable=False),
                sa.UniqueConstraint('wiki_id', 'path', name='uq_wiki_concept_wiki_id_path'),
            ],
            [('ix_wiki_concept_type', ['type']), ('ix_wiki_concept_stale_after', ['stale_after'])],
        ),
        'wiki_source': (
            [
                sa.Column('id', sa.Text(), primary_key=True),
                sa.Column('wiki_id', sa.Text(), nullable=False),
                sa.Column('user_id', sa.Text(), nullable=False),
                sa.Column('kind', sa.Text(), nullable=False),
                sa.Column('ref', sa.Text(), nullable=False),
                sa.Column('title', sa.Text(), nullable=True),
                sa.Column('hash', sa.Text(), nullable=True),
                sa.Column('author', sa.Text(), nullable=True),
                sa.Column('last_modified', sa.BigInteger(), nullable=True),
                sa.Column('ingested_at', sa.BigInteger(), nullable=False),
            ],
            [('ix_wiki_source_wiki_id_kind_ref', ['wiki_id', 'kind', 'ref'])],
        ),
        'wiki_job': (
            [
                sa.Column('id', sa.Text(), primary_key=True),
                sa.Column('wiki_id', sa.Text(), nullable=False),
                sa.Column('user_id', sa.Text(), nullable=False),
                sa.Column('kind', sa.Text(), nullable=False),
                sa.Column('status', sa.Text(), nullable=False),
                sa.Column('model', sa.Text(), nullable=True),
                sa.Column('input', sa.JSON(), nullable=True),
                sa.Column('result', sa.JSON(), nullable=True),
                sa.Column('usage', sa.JSON(), nullable=True),
                sa.Column('created_at', sa.BigInteger(), nullable=False),
                sa.Column('started_at', sa.BigInteger(), nullable=True),
                sa.Column('finished_at', sa.BigInteger(), nullable=True),
            ],
            [('ix_wiki_job_wiki_id_created_at', ['wiki_id', 'created_at']), ('ix_wiki_job_status', ['status'])],
        ),
        'wiki_change': (
            [
                sa.Column('id', sa.Text(), primary_key=True),
                sa.Column('job_id', sa.Text(), nullable=True),
                sa.Column('wiki_id', sa.Text(), nullable=False),
                sa.Column('note_id', sa.Text(), nullable=False),
                sa.Column('action', sa.Text(), nullable=False),
                sa.Column('before', sa.JSON(), nullable=True),
                sa.Column('after', sa.JSON(), nullable=True),
                sa.Column('status', sa.Text(), nullable=False),
                sa.Column('actor', sa.Text(), nullable=True),
                sa.Column('created_at', sa.BigInteger(), nullable=False),
            ],
            [
                ('ix_wiki_change_job_id', ['job_id']),
                ('ix_wiki_change_wiki_id_created_at', ['wiki_id', 'created_at']),
                ('ix_wiki_change_note_id', ['note_id']),
            ],
        ),
        'wiki_log': (
            [
                sa.Column('id', sa.Text(), primary_key=True),
                sa.Column('wiki_id', sa.Text(), nullable=False),
                sa.Column('folder_id', sa.Text(), nullable=True),
                sa.Column('date', sa.Text(), nullable=False),
                sa.Column('kind', sa.Text(), nullable=False),
                sa.Column('text', sa.Text(), nullable=False),
                sa.Column('note_ids', sa.JSON(), nullable=True),
                sa.Column('actor', sa.Text(), nullable=True),
                sa.Column('created_at', sa.BigInteger(), nullable=False),
            ],
            [('ix_wiki_log_wiki_id_date', ['wiki_id', 'date'])],
        ),
        'wiki_settings': (
            [
                sa.Column('key', sa.Text(), primary_key=True),
                sa.Column('value', sa.JSON(), nullable=True),
                sa.Column('updated_at', sa.BigInteger(), nullable=False),
            ],
            [],
        ),
    }


def upgrade():
    existing = set(sa.inspect(op.get_bind()).get_table_names())
    for name, (columns, indexes) in _tables().items():
        if name in existing:
            continue
        op.create_table(name, *columns)
        for index_name, index_columns in indexes:
            op.create_index(index_name, name, index_columns)


def downgrade():
    existing = set(sa.inspect(op.get_bind()).get_table_names())
    for name, (_, indexes) in reversed(list(_tables().items())):
        if name not in existing:
            continue
        for index_name, _ in indexes:
            op.drop_index(index_name, table_name=name)
        op.drop_table(name)
