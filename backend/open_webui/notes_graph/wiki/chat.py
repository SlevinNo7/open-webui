"""Wikis in the chat: read-only wiki tools for the model (fork:notes-graph).

A wiki is picked in the chat's ``#`` picker like a note. It travels with the chat's files
as ``{'type': 'wiki', 'id': <wiki id>, 'name': ...}``; the id ``*`` stands for "all my
wikis" (the wiki tool). Upstream's retrieval ignores this type, so nothing of the wiki
goes into the prompt by itself: ``get_builtin_tools`` calls :func:`builtin_wiki_tools`
(one marked line in ``utils/tools.py``), which adds three read-only tools when a wiki is
picked. The model then navigates the wiki through its index, like the wiki agent does in
a ``query`` job.

Rights are checked again on every tool call: the wiki feature must be on and allowed for
the user (``access.check_wiki_feature``), the wiki's root folder readable, and every page
readable by the user (``WikiWorkspace``). A wiki that is no longer readable simply drops out.

"Add to wiki" under an answer is the ingest endpoint of W8
(``POST /wiki/{id}/sources`` with ``kind: 'chat'``); nothing of it lives here.
"""

import json
import logging

from fastapi import HTTPException, Request

from open_webui.internal.db import get_async_db_context
from open_webui.models.users import UserModel, Users
from open_webui.notes_graph.wiki import access
from open_webui.notes_graph.wiki.agent.workspace import ToolError, WikiWorkspace
from open_webui.notes_graph.wiki.models import WikiModel

log = logging.getLogger(__name__)

WIKI_FILE_TYPE = 'wiki'
ALL_WIKIS = '*'
MAX_INDEX_PAGES = 300


def selected_wiki_ids(files) -> list[str]:
    """Ids of the wikis picked in the chat (``*`` for all), in order, without duplicates."""
    ids: list[str] = []
    for item in files or []:
        if isinstance(item, dict) and item.get('type') == WIKI_FILE_TYPE and item.get('id'):
            wiki_id = str(item['id'])
            if wiki_id not in ids:
                ids.append(wiki_id)
    return ids


def _chat_files(metadata: dict | None, files: list | None = None) -> list:
    """Attachments of the request: request files plus those of the current user message."""
    metadata = metadata or {}
    found = list(metadata.get('files') or files or [])
    found += list((metadata.get('user_message') or {}).get('files') or [])
    return found


async def _history_files(metadata: dict | None, user_id: str | None) -> list:
    """Attachments of the user messages saved in the chat.

    The UI sends a wiki picked with ``#`` only on the user message, not as a request file,
    and it stays attached for the following turns like other chat attachments.
    """
    from open_webui.models.chats import Chats

    chat_id = (metadata or {}).get('chat_id')
    if not chat_id or not user_id or str(chat_id).startswith('local:'):
        return []
    chat = await Chats.get_chat_by_id_and_user_id(chat_id, user_id)
    messages = ((chat.chat or {}).get('history') or {}).get('messages') if chat else None
    files: list = []
    for message in (messages or {}).values():
        if isinstance(message, dict) and message.get('role') == 'user':
            files += [f for f in message.get('files') or [] if isinstance(f, dict) and f.get('type') == WIKI_FILE_TYPE]
    return files


async def _all_chat_files(metadata: dict | None, files: list | None, user_id: str | None) -> list:
    found = _chat_files(metadata, files)
    if selected_wiki_ids(found):
        return found
    return found + await _history_files(metadata, user_id)


async def _user(user: dict | None) -> UserModel | None:
    if not user or not user.get('id'):
        return None
    return await Users.get_user_by_id(user['id'])


async def chat_wikis(request: Request, user: UserModel | None, files) -> list[WikiModel]:
    """The picked wikis the user may read now. Empty if the wiki feature is off or not allowed."""
    wanted = selected_wiki_ids(files)
    if not wanted or user is None:
        return []
    async with get_async_db_context() as db:
        try:
            await access.check_wiki_feature(request, user, db)
        except HTTPException:
            return []
        readable = [wiki for wiki, _ in await access.readable_wikis(user.id, db)]
    if ALL_WIKIS in wanted:
        return readable
    by_id = {wiki.id: wiki for wiki in readable}
    return [by_id[wiki_id] for wiki_id in wanted if wiki_id in by_id]


def _pick(wikis: list[WikiModel], wiki: str | None) -> list[WikiModel]:
    if not wiki:
        return wikis
    key = wiki.strip().lower()
    picked = [w for w in wikis if w.id == wiki or w.name.lower() == key]
    if not picked:
        raise ToolError(f'unknown wiki: {wiki}. Available: ' + ', '.join(w.name for w in wikis))
    return picked


def _workspace(wiki: WikiModel, user: UserModel) -> WikiWorkspace:
    # Read-only: the actor is never recorded because nothing is written.
    return WikiWorkspace(wiki, user, actor=f'human:{user.id}')


def _page_link(page: dict) -> dict:
    if page.get('id'):
        page['url'] = f'/notes/{page["id"]}'
    return page


async def _context(request, __user__, __metadata__, __files__, wiki):
    user = await _user(__user__)
    files = await _all_chat_files(__metadata__, __files__, user.id if user else None)
    wikis = await chat_wikis(request, user, files)
    if not wikis:
        raise ToolError('no wiki is selected in this chat or it is not readable')
    return user, _pick(wikis, wiki)


def _dump(value) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


# --------------------------------------------------------------------------- tools
# Signatures follow upstream's builtin tools: the docstring is the tool description and the
# ``__x__`` parameters are filled in by ``get_builtin_tools``.


async def list_wiki_pages(
    wiki: str | None = None,
    __request__: Request = None,
    __user__: dict = None,
    __metadata__: dict = None,
    __files__: list = None,
) -> str:
    """
    List the selected wikis and their pages (path, title, type, description). Start here to find
    the pages that answer the question, then read them with read_wiki_page.

    :param wiki: Name or id of one wiki; omit to list every selected wiki
    :return: JSON with each wiki and its pages
    """
    try:
        user, wikis = await _context(__request__, __user__, __metadata__, __files__, wiki)
        out = []
        for item in wikis:
            index = await _workspace(item, user).index()
            pages = [_page_link(p) for p in index['pages']]
            out.append(
                {
                    'wiki': item.name,
                    'wiki_id': item.id,
                    'pages': pages[:MAX_INDEX_PAGES],
                    'truncated': index['truncated'] or len(pages) > MAX_INDEX_PAGES,
                }
            )
        return _dump({'wikis': out})
    except ToolError as e:
        return _dump({'error': str(e)})
    except Exception as e:
        log.exception('list_wiki_pages failed')
        return _dump({'error': f'tool failed: {type(e).__name__}'})


async def search_wiki(
    query: str,
    wiki: str | None = None,
    count: int = 8,
    __request__: Request = None,
    __user__: dict = None,
    __metadata__: dict = None,
    __files__: list = None,
) -> str:
    """
    Search the pages of the selected wikis by title, path, description and text.

    :param query: Words to look for
    :param wiki: Name or id of one wiki; omit to search every selected wiki
    :param count: Maximum number of results per wiki (default 8)
    :return: JSON with matching pages and a snippet of each
    """
    try:
        user, wikis = await _context(__request__, __user__, __metadata__, __files__, wiki)
        results = []
        for item in wikis:
            found = await _workspace(item, user).search(query, count or 8)
            results += [{'wiki': item.name, **_page_link(hit)} for hit in found['results']]
        return _dump({'results': results})
    except ToolError as e:
        return _dump({'error': str(e)})
    except Exception as e:
        log.exception('search_wiki failed')
        return _dump({'error': f'tool failed: {type(e).__name__}'})


async def read_wiki_page(
    page: str,
    wiki: str | None = None,
    __request__: Request = None,
    __user__: dict = None,
    __metadata__: dict = None,
    __files__: list = None,
) -> str:
    """
    Read one wiki page as Markdown with its OKF frontmatter. Cite the pages you use as [[Title]].

    :param page: Path (e.g. "databases/postgresql"), id or title of the page
    :param wiki: Name or id of the wiki; omit to look in every selected wiki
    :return: JSON with the page's path, id, link and content
    """
    try:
        user, wikis = await _context(__request__, __user__, __metadata__, __files__, wiki)
        for item in wikis:
            try:
                result = await _workspace(item, user).read(page)
            except ToolError:
                continue
            return _dump({'wiki': item.name, **_page_link(result)})
        raise ToolError(f'page not found: {page}')
    except ToolError as e:
        return _dump({'error': str(e)})
    except Exception as e:
        log.exception('read_wiki_page failed')
        return _dump({'error': f'tool failed: {type(e).__name__}'})


WIKI_CHAT_TOOLS = [list_wiki_pages, search_wiki, read_wiki_page]


async def builtin_wiki_tools(request: Request, extra_params: dict) -> list:
    """Hook for ``utils/tools.get_builtin_tools``: the wiki tools if a readable wiki is picked."""
    try:
        metadata = extra_params.get('__metadata__') or {}
        user = await _user(extra_params.get('__user__'))
        files = await _all_chat_files(metadata, extra_params.get('__files__'), user.id if user else None)
        if not selected_wiki_ids(files):
            return []
        if not await chat_wikis(request, user, files):
            return []
        return list(WIKI_CHAT_TOOLS)
    except Exception:
        # The chat must never fail because of the wiki.
        log.exception('wiki chat tools unavailable')
        return []
