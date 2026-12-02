"""Add note_link.target_page_title and note_graph_meta

Revision ID: ng0002
Revises: ng0001
Create Date: 2026-12-02 21:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

revision = 'ng0002'
down_revision = 'ng0001'
branch_labels = None
depends_on = None


def upgrade():
    inspector = sa.inspect(op.get_bind())
    if 'target_page_title' not in {column['name'] for column in inspector.get_columns('note_link')}:
        op.add_column('note_link', sa.Column('target_page_title', sa.Text(), nullable=True))
    if 'note_graph_meta' not in inspector.get_table_names():
        op.create_table(
            'note_graph_meta',
            sa.Column('key', sa.Text(), primary_key=True),
            sa.Column('value', sa.Text(), nullable=True),
            sa.Column('updated_at', sa.BigInteger(), nullable=False),
        )


def downgrade():
    op.drop_table('note_graph_meta')
    with op.batch_alter_table('note_link') as batch_op:
        batch_op.drop_column('target_page_title')
