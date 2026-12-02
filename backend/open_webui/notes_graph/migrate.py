"""Runs the fork's own Alembic migrations (fork:notes-graph).

They live in ``notes_graph/migrations`` and record their state in the separate
version table ``alembic_version_notes_graph``. Upstream's migration chain is never
touched, so upstream merges cannot create a second Alembic head.
"""

import logging
from pathlib import Path

log = logging.getLogger(__name__)

MIGRATIONS_DIR = Path(__file__).parent / 'migrations'
VERSION_TABLE = 'alembic_version_notes_graph'


def get_alembic_config():
    from alembic.config import Config as AlembicConfig

    alembic_cfg = AlembicConfig()
    alembic_cfg.set_main_option('script_location', str(MIGRATIONS_DIR))
    return alembic_cfg


def run_migrations():
    """Upgrade the notes graph tables to the newest revision. Runs after upstream's migrations."""
    log.info('Running notes graph migrations')
    try:
        from alembic import command

        command.upgrade(get_alembic_config(), 'head')
    except Exception as e:
        log.exception(f'Error running notes graph migrations: {e}')
        raise
