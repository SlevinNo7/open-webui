"""Create note_link table

Revision ID: ng0001
Revises:
Create Date: 2026-12-02 20:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

revision = 'ng0001'
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    inspector = sa.inspect(op.get_bind())
    if 'note_link' in inspector.get_table_names():
        return
    op.create_table(
        'note_link',
        sa.Column('id', sa.Text(), primary_key=True),
        sa.Column('source_note_id', sa.Text(), nullable=False),
        sa.Column('source_page_id', sa.Text(), nullable=False, server_default='main'),
        sa.Column('target_note_id', sa.Text(), nullable=True),
        sa.Column('target_page_id', sa.Text(), nullable=True),
        sa.Column('target_title', sa.Text(), nullable=False),
        sa.Column('target_key', sa.Text(), nullable=False),
        sa.Column('alias', sa.Text(), nullable=True),
        sa.Column('occurrences', sa.Integer(), nullable=False, server_default='1'),
        sa.Column('created_at', sa.BigInteger(), nullable=False),
    )
    op.create_index('ix_note_link_source_note_id', 'note_link', ['source_note_id'])
    op.create_index('ix_note_link_target_note_id', 'note_link', ['target_note_id'])
    op.create_index('ix_note_link_target_key', 'note_link', ['target_key'])


def downgrade():
    op.drop_index('ix_note_link_target_key', table_name='note_link')
    op.drop_index('ix_note_link_target_note_id', table_name='note_link')
    op.drop_index('ix_note_link_source_note_id', table_name='note_link')
    op.drop_table('note_link')
