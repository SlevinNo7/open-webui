"""Test setup for the notes graph: a throwaway SQLite database with all migrations applied.

The environment must be set before anything from open_webui is imported.
"""

import os
import tempfile

_data_dir = tempfile.mkdtemp(prefix='notes-graph-tests-')
os.environ.setdefault('DATA_DIR', _data_dir)
os.environ.setdefault('DATABASE_URL', f'sqlite:///{_data_dir}/webui.db')
os.environ.setdefault('USE_SLIM_DOCKER', 'true')
os.environ.setdefault('WEBUI_SECRET_KEY', 'notes-graph-test-secret')
os.environ.setdefault('ENABLE_DB_MIGRATIONS', 'true')

import uuid  # noqa: E402

import pytest  # noqa: E402

import open_webui.config  # noqa: E402,F401  (runs upstream and notes graph migrations)


@pytest.fixture
def make_user():
    from open_webui.models.users import Users

    async def _make(name='user'):
        user_id = str(uuid.uuid4())
        return await Users.insert_new_user(user_id, name, f'{user_id}@example.com', role='user')

    return _make


@pytest.fixture
def make_note():
    from open_webui.models.notes import NoteForm, Notes

    async def _make(user, title, md='', access_grants=None):
        data = {'content': {'json': None, 'html': '', 'md': md}} if md else None
        return await Notes.insert_new_note(user.id, NoteForm(title=title, data=data, access_grants=access_grants or []))

    return _make
