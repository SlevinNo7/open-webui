"""The wiki tools as OpenAI function specs, and their dispatch (fork:notes-graph)."""

from __future__ import annotations

import json
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from open_webui.notes_graph.wiki.agent.workspace import ToolError, WikiWorkspace

log = logging.getLogger(__name__)


def _spec(name: str, description: str, properties: dict, required: list[str]) -> dict:
    return {
        'type': 'function',
        'function': {
            'name': name,
            'description': description,
            'parameters': {'type': 'object', 'properties': properties, 'required': required},
        },
    }


READ_TOOLS = [
    _spec(
        'wiki_index',
        'List every page of the wiki with its path, title, type, description and status. Start here.',
        {},
        [],
    ),
    _spec(
        'wiki_search',
        'Find pages whose title, path, description or text contain the words of the query.',
        {
            'query': {'type': 'string', 'description': 'Words to look for.'},
            'limit': {'type': 'integer', 'description': 'Maximum number of results (default 10).'},
        },
        ['query'],
    ),
    _spec(
        'wiki_read',
        'Read one page as Markdown with its OKF frontmatter.',
        {'page': {'type': 'string', 'description': 'Path of the page (e.g. "databases/postgresql"), its id or title.'}},
        ['page'],
    ),
]

WRITE_TOOLS = [
    _spec(
        'wiki_write',
        'Create a page or replace the text of an existing page. `content` is the whole Markdown body, '
        'optionally starting with YAML frontmatter between "---" lines. Frontmatter keys are merged into '
        'the existing ones (a key set to null is removed): use type, title, description, status '
        '(draft|stable|deprecated), sources (list of {resource, title}), tags. `verified` and `generated` '
        'are set by the system. Link other pages with [[Title]].',
        {
            'path': {'type': 'string', 'description': 'Path of the page, e.g. "databases/postgresql".'},
            'content': {'type': 'string', 'description': 'Markdown, optionally with frontmatter.'},
            'title': {'type': 'string', 'description': 'Title, if the frontmatter has none.'},
        },
        ['path', 'content'],
    ),
    _spec(
        'wiki_log',
        'Add an entry to the wiki log (log.md), e.g. what was ingested or changed and why.',
        {
            'text': {'type': 'string', 'description': 'One or two sentences.'},
            'kind': {'type': 'string', 'description': 'A word such as Ingest, Update, Lint (default Update).'},
            'pages': {'type': 'array', 'items': {'type': 'string'}, 'description': 'Paths of the pages concerned.'},
        },
        ['text'],
    ),
]

WRITE_TOOL_NAMES = {t['function']['name'] for t in WRITE_TOOLS}

ToolHandler = Callable[[WikiWorkspace, dict], Awaitable[dict]]
ToolCondition = Callable[[str | None, dict], bool]

# Tools that other steps add for some jobs (e.g. reading the source of an ingest):
# name -> (spec, handler, condition). ``condition(kind, job_input)`` says whether a job gets the tool.
EXTRA_TOOLS: dict[str, tuple[dict, ToolHandler, ToolCondition]] = {}


def register_tool(spec: dict, handler: ToolHandler, condition: ToolCondition) -> None:
    EXTRA_TOOLS[spec['function']['name']] = (spec, handler, condition)


def _extra_applies(name: str, kind: str | None, job_input: dict | None) -> bool:
    entry = EXTRA_TOOLS.get(name)
    return entry is not None and bool(entry[2](kind, job_input or {}))


def tool_specs(read_only: bool = False, kind: str | None = None, job_input: dict | None = None) -> list[dict]:
    specs = list(READ_TOOLS) if read_only else READ_TOOLS + WRITE_TOOLS
    return specs + [spec for name, (spec, _, _) in EXTRA_TOOLS.items() if _extra_applies(name, kind, job_input)]


def parse_arguments(raw: Any) -> dict:
    if isinstance(raw, dict):
        return raw
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except (TypeError, ValueError) as e:
        raise ToolError(f'arguments are not valid JSON: {e}') from e
    if not isinstance(value, dict):
        raise ToolError('arguments must be a JSON object')
    return value


async def call_tool(
    workspace: WikiWorkspace,
    name: str,
    arguments: Any,
    read_only: bool = False,
    kind: str | None = None,
    job_input: dict | None = None,
) -> dict:
    """Runs one tool. Never raises for the model's mistakes: they come back as ``{'error': ...}``."""
    try:
        args = parse_arguments(arguments)
        if read_only and name in WRITE_TOOL_NAMES:
            raise ToolError(f'{name} is not available in this job')
        if name == 'wiki_index':
            return await workspace.index()
        if name == 'wiki_search':
            return await workspace.search(str(args.get('query') or ''), args.get('limit') or 10)
        if name == 'wiki_read':
            return await workspace.read(str(args.get('page') or ''))
        if name == 'wiki_write':
            return await workspace.write(str(args.get('path') or ''), args.get('content'), args.get('title'))
        if name == 'wiki_log':
            pages = args.get('pages') or []
            if not isinstance(pages, list):
                pages = [pages]
            return await workspace.write_log(str(args.get('text') or ''), args.get('kind') or 'Update', pages)
        if _extra_applies(name, kind, job_input):
            return await EXTRA_TOOLS[name][1](workspace, args)
        raise ToolError(f'unknown tool: {name}')
    except ToolError as e:
        return {'error': str(e)}
    except Exception as e:  # a bug must not kill the job, but is logged
        log.exception('wiki tool %s failed', name)
        return {'error': f'tool failed: {type(e).__name__}'}
