"""Reading a source for the wiki, with the rights of the user who adds it (fork:notes-graph).

Each reader returns the text the agent ingests and the ``wiki_source`` fields that describe
it. The text comes from upstream wherever upstream already does the work: uploaded files
and files of knowledge bases are extracted by upstream's file processing (``file.data.content``),
URLs are fetched by upstream's web loader with its SSRF protection. Nothing is readable here
that the user could not open in Open WebUI itself: own or shared files, knowledge bases with
read access, chats the user may read, notes with read access.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from open_webui.models.chats import Chats
from open_webui.models.files import Files
from open_webui.models.knowledge import Knowledges
from open_webui.models.notes import Notes
from open_webui.notes_graph.wiki.agent.workspace import _main_md
from open_webui.notes_graph.wiki.settings import WikiConfig, WikiGlobalSettings
from open_webui.utils.access_control.files import has_access_to_file
from open_webui.utils.access_control.notes import has_note_access

log = logging.getLogger(__name__)

MAX_TITLE = 200


class IngestError(Exception):
    """A source that cannot be ingested; ``status_code`` is the HTTP status the API answers with."""

    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


@dataclass
class SourceText:
    kind: str
    ref: str
    title: str
    text: str
    # Where a reader finds the source: a URL or a path inside Open WebUI.
    resource: str
    author: str | None = None
    last_modified: int | None = None
    # Text the agent reads again from upstream (files) is not copied into the job.
    stored_upstream: bool = False
    extra: dict = field(default_factory=dict)


def _title(value: str | None, fallback: str) -> str:
    value = ' '.join((value or '').split())
    return (value or fallback)[:MAX_TITLE]


# --------------------------------------------------------------------------- files


async def file_text(file, user) -> str:
    """The extracted text of an upstream file the user may read."""
    data = file.data or {}
    if data.get('status') == 'pending':
        raise IngestError(409, 'The file is still being processed')
    if data.get('status') == 'failed':
        raise IngestError(400, f'The file could not be processed: {data.get("error") or "unknown error"}')
    text = data.get('content') or ''
    if not text.strip():
        raise IngestError(400, 'The file contains no text that could be extracted')
    return text


async def may_read_file(file, user) -> bool:
    return file.user_id == user.id or user.role == 'admin' or await has_access_to_file(file.id, 'read', user)


async def read_file(file_id: str, user) -> SourceText:
    file = await Files.get_file_by_id(file_id)
    if file is None or not await may_read_file(file, user):
        raise IngestError(404, 'File not found')
    meta = file.meta or {}
    return SourceText(
        kind='file',
        ref=file.id,
        title=_title(meta.get('name') or file.filename, file.id),
        text=await file_text(file, user),
        resource=f'/api/v1/files/{file.id}/content',
        author=file.user_id,
        last_modified=file.updated_at,
        stored_upstream=True,
    )


async def may_read_knowledge(knowledge, user) -> bool:
    if user.role == 'admin' or knowledge.user_id == user.id:
        return True
    return await Knowledges.check_access_by_user_id(knowledge.id, user.id, permission='read')


def knowledge_ref(knowledge_id: str, file_id: str) -> str:
    return f'{knowledge_id}/{file_id}'


async def read_knowledge_file(knowledge_id: str, file_id: str, user) -> SourceText:
    """A file of a knowledge base; read access to the knowledge base is enough, like in the chat."""
    knowledge = await Knowledges.get_knowledge_by_id(knowledge_id)
    if knowledge is None or not await may_read_knowledge(knowledge, user):
        raise IngestError(404, 'Knowledge base not found')
    if not await Knowledges.has_file(knowledge_id, file_id):
        raise IngestError(404, 'File not found in this knowledge base')
    file = await Files.get_file_by_id(file_id)
    if file is None:
        raise IngestError(404, 'File not found')
    meta = file.meta or {}
    return SourceText(
        kind='knowledge',
        ref=knowledge_ref(knowledge.id, file.id),
        title=_title(meta.get('name') or file.filename, file.id),
        text=await file_text(file, user),
        resource=f'/api/v1/files/{file.id}/content',
        author=file.user_id,
        last_modified=file.updated_at,
        stored_upstream=True,
        extra={'knowledge_name': knowledge.name},
    )


# --------------------------------------------------------------------------- URL


async def fetch_url(request, url: str) -> tuple[str, list]:
    """Upstream's web loader (SSRF protection, configured engine, YouTube transcripts)."""
    from open_webui.retrieval.utils import get_content_from_url

    return await get_content_from_url(request, url)


async def read_url(request, url: str, settings: WikiGlobalSettings, config: WikiConfig) -> SourceText:
    url = (url or '').strip()
    if not settings.allow_url_ingest:
        raise IngestError(403, 'Adding web pages is turned off by the administrator')
    if not config.allow_url_ingest:
        raise IngestError(403, 'Adding web pages is turned off for this wiki')
    if not url.lower().startswith(('http://', 'https://')):
        raise IngestError(400, 'Only http and https addresses can be added')
    try:
        content, docs = await fetch_url(request, url)
    except IngestError:
        raise
    except Exception as e:
        # The web loader rejects blocked hosts with ValueError; do not echo internals.
        log.info('wiki ingest: could not read %s: %s', url, e)
        raise IngestError(400, f'Could not read content from {url}')
    if not docs or not (content or '').strip():
        raise IngestError(400, f'Could not read content from {url}')
    meta = getattr(docs[0], 'metadata', None) or {}
    return SourceText(
        kind='url',
        ref=url,
        title=_title(meta.get('title'), url),
        text=content,
        resource=url,
    )


# --------------------------------------------------------------------------- chats


def chat_transcript(chat: dict, message_id: str | None = None) -> tuple[str, str | None]:
    """The chat's current branch up to ``message_id`` as text, and the id of its last message."""
    from open_webui.utils.misc import get_content_from_message, get_message_list

    history = (chat or {}).get('history') or {}
    messages_map = history.get('messages') or {}
    last_id = message_id or history.get('currentId')
    if message_id and message_id not in messages_map:
        raise IngestError(404, 'Message not found in this chat')
    lines = []
    for message in get_message_list(messages_map, last_id):
        role = message.get('role')
        if role not in ('user', 'assistant'):
            continue
        text = (get_content_from_message(message) or '').strip()
        if not text:
            continue
        lines.append(f'{"User" if role == "user" else "Assistant"}: {text}')
    return '\n\n'.join(lines), last_id


async def read_chat(chat_id: str, message_id: str | None, user, config: WikiConfig) -> SourceText:
    if not config.allow_chat_ingest:
        raise IngestError(403, 'Adding chats is turned off for this wiki')
    chat = await Chats.get_accessible_chat_by_id(chat_id, user, permission='read')
    if chat is None:
        raise IngestError(404, 'Chat not found')
    text, _ = chat_transcript(chat.chat or {}, message_id)
    if not text:
        raise IngestError(400, 'The chat has no messages')
    return SourceText(
        kind='chat',
        ref=f'{chat.id}#{message_id}' if message_id else chat.id,
        title=_title(chat.title, 'Chat'),
        text=text,
        resource=f'/c/{chat.id}',
        author=chat.user_id,
        last_modified=chat.updated_at,
    )


# --------------------------------------------------------------------------- notes


async def read_note(note_id: str, user) -> SourceText:
    note = await Notes.get_note_by_id(note_id)
    if note is None or not await has_note_access(user.id, note, 'read'):
        raise IngestError(404, 'Note not found')
    text = _main_md(note)
    if not text.strip():
        raise IngestError(400, 'The note is empty')
    return SourceText(
        kind='note',
        ref=note.id,
        title=_title(note.title, 'Notiz'),
        text=text,
        resource=f'/notes/{note.id}',
        author=note.user_id,
        # Notes count in nanoseconds, wiki_source.last_modified in seconds.
        last_modified=note.updated_at // 1_000_000_000 if note.updated_at else None,
    )
