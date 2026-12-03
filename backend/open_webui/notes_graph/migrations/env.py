"""Alembic environment of the notes graph (fork:notes-graph).

Mirrors the connection handling of ``open_webui/migrations/env.py`` (SQLCipher,
DATABASE_SCHEMA, IAM auth) but keeps its own version table, so the fork's revisions
never join upstream's chain.
"""

from __future__ import annotations

import alembic.context
from open_webui.env import DATABASE_PASSWORD, DATABASE_SCHEMA, DATABASE_URL
from open_webui.internal.db import enable_iam_token_auth, extract_ssl_params_from_url, reattach_ssl_params_to_url
from open_webui.notes_graph.migrate import VERSION_TABLE
from open_webui.notes_graph.models import NoteLink
from open_webui.notes_graph.wiki.models import WIKI_TABLES
from sqlalchemy import create_engine, inspect, pool

alembic_config = alembic.context.config
target_metadata = NoteLink.metadata

target_db_url = DATABASE_URL
base_url, ssl_query_params = extract_ssl_params_from_url(target_db_url)
if ssl_query_params:
    target_db_url = reattach_ssl_params_to_url(base_url, ssl_query_params)


def include_object(object, name, type_, reflected, compare_to):
    # Autogenerate must only ever see the fork's own tables.
    if type_ == 'table':
        return name in {'note_link', 'note_graph_meta', *WIKI_TABLES}
    return True


def _configure_kwargs():
    kwargs = {
        'target_metadata': target_metadata,
        'version_table': VERSION_TABLE,
        'include_object': include_object,
    }
    if DATABASE_SCHEMA:
        kwargs['version_table_schema'] = DATABASE_SCHEMA
    return kwargs


def run_migrations_offline() -> None:
    alembic.context.configure(
        url=target_db_url,
        literal_binds=True,
        dialect_opts={'paramstyle': 'named'},
        **_configure_kwargs(),
    )
    with alembic.context.begin_transaction():
        alembic.context.run_migrations()


def _get_engine():
    if target_db_url and target_db_url.startswith('sqlite+sqlcipher://'):
        if not DATABASE_PASSWORD or not DATABASE_PASSWORD.strip():
            raise ValueError('DATABASE_PASSWORD is required when using sqlite+sqlcipher:// URLs')
        raw_db_path = target_db_url.replace('sqlite+sqlcipher://', '')
        if raw_db_path.startswith('/'):
            raw_db_path = raw_db_path[1:]

        def _sqlite_cipher_creator():
            import sqlcipher3

            cipher_conn = sqlcipher3.connect(raw_db_path, check_same_thread=False)
            cipher_conn.execute(f"PRAGMA key = '{DATABASE_PASSWORD}'")
            return cipher_conn

        return create_engine('sqlite://', creator=_sqlite_cipher_creator, echo=False)
    return create_engine(target_db_url, poolclass=pool.NullPool)


def run_migrations_online() -> None:
    engine = _get_engine()
    enable_iam_token_auth(engine)
    with engine.connect() as connection:
        if DATABASE_SCHEMA and connection.dialect.name == 'postgresql':
            if not inspect(connection).has_schema(DATABASE_SCHEMA):
                raise RuntimeError(f'DATABASE_SCHEMA={DATABASE_SCHEMA!r} does not exist.')
            schema = connection.dialect.identifier_preparer.quote_identifier(DATABASE_SCHEMA)
            connection.exec_driver_sql(f'SET search_path TO {schema}')
            connection.commit()
        alembic.context.configure(connection=connection, **_configure_kwargs())
        with alembic.context.begin_transaction():
            alembic.context.run_migrations()


if alembic.context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
