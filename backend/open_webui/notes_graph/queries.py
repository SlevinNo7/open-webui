"""Read side of the notes graph: backlinks, mentions, graph, suggestions (fork:notes-graph).

Every function takes the viewer's id and returns only notes the viewer may read.
Notes the viewer cannot read never appear, not as a title, a node or an edge.
"""

import re
from collections import defaultdict, deque
from typing import Optional

from open_webui.models.notes import Note, normalize_pages
from open_webui.models.tags import Tags
from open_webui.notes_graph.models import NoteLink
from open_webui.notes_graph.parser import WIKILINK_PATTERN, normalize_title
from open_webui.notes_graph.service import get_group_ids, readable_by
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

SNIPPET_RADIUS = 80
MAX_GRAPH_NODES = 5000


def _like_pattern(text: str) -> str:
    escaped = text.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')
    return f'%{escaped}%'


def _snippet(text: str, start: int, end: int) -> str:
    left = max(0, start - SNIPPET_RADIUS)
    right = min(len(text), end + SNIPPET_RADIUS)
    snippet = ' '.join(text[left:right].split())
    return ('…' if left > 0 else '') + snippet + ('…' if right < len(text) else '')


def _pages(note: Note) -> list[dict]:
    return normalize_pages(note.data, note.title)['pages']


def _page_title(pages: list[dict], page_id: Optional[str]) -> Optional[str]:
    if not page_id:
        return None
    return next((page['title'] for page in pages if page['id'] == page_id), None)


async def readable_ids_subquery(viewer_id: str, db: AsyncSession):
    group_ids = await get_group_ids(viewer_id, db)
    return readable_by(select(Note.id), viewer_id, group_ids, db).subquery()


async def get_backlinks(note: Note, viewer_id: str, db: AsyncSession) -> list[dict]:
    """Readable notes that link to ``note``, one entry per linking page, with a snippet."""
    readable = await readable_ids_subquery(viewer_id, db)
    rows = (
        await db.execute(
            select(NoteLink, Note)
            .join(Note, Note.id == NoteLink.source_note_id)
            .where(NoteLink.target_note_id == note.id, NoteLink.source_note_id.in_(select(readable.c.id)))
            .order_by(Note.updated_at.desc())
        )
    ).all()
    target_pages = _pages(note)
    result = []
    for link, source in rows:
        pages = _pages(source)
        page = next((page for page in pages if page['id'] == link.source_page_id), None)
        md = (page or {}).get('content', {}).get('md') or ''
        snippet = None
        for match in WIKILINK_PATTERN.finditer(md):
            if normalize_title(match[1]) == link.target_key:
                snippet = _snippet(md, match.start(), match.end())
                break
        result.append(
            {
                'note_id': source.id,
                'title': source.title,
                'page_id': link.source_page_id,
                'page_title': _page_title(pages, link.source_page_id) if len(pages) > 1 else None,
                'target_page_id': link.target_page_id,
                'target_page_title': _page_title(target_pages, link.target_page_id),
                'occurrences': link.occurrences,
                'snippet': snippet,
                'updated_at': source.updated_at,
            }
        )
    return result


def _mention_spans(md: str, title: str) -> list[tuple[int, int]]:
    """Places where ``title`` appears as a whole word outside of wikilinks."""
    linked = [(match.start(), match.end()) for match in WIKILINK_PATTERN.finditer(md)]
    pattern = re.compile(r'(?<!\w)' + re.escape(title) + r'(?!\w)', re.IGNORECASE)
    return [
        (match.start(), match.end())
        for match in pattern.finditer(md)
        if not any(start <= match.start() < end for start, end in linked)
    ]


async def get_unlinked_mentions(note: Note, viewer_id: str, db: AsyncSession, limit: int = 50) -> list[dict]:
    """Readable notes that mention ``note``'s title in plain text without linking to it."""
    title = ' '.join((note.title or '').split())
    if len(title) < 2:
        return []
    readable = await readable_ids_subquery(viewer_id, db)
    linked_sources = select(NoteLink.source_note_id).where(NoteLink.target_note_id == note.id)
    text = func.coalesce(Note.data['search_text'].as_string(), Note.data['content']['md'].as_string())
    candidates = (
        (
            await db.execute(
                select(Note)
                .where(
                    Note.id != note.id,
                    Note.id.in_(select(readable.c.id)),
                    Note.id.not_in(linked_sources),
                    text.ilike(_like_pattern(title), escape='\\'),
                )
                .order_by(Note.updated_at.desc())
                .limit(limit * 4)
            )
        )
        .scalars()
        .all()
    )
    result = []
    for source in candidates:
        pages = _pages(source)
        for page in pages:
            md = page['content'].get('md') or ''
            spans = _mention_spans(md, title)
            if not spans:
                continue
            start, end = spans[0]
            result.append(
                {
                    'note_id': source.id,
                    'title': source.title,
                    'page_id': page['id'],
                    'page_title': page['title'] if len(pages) > 1 else None,
                    'occurrences': len(spans),
                    'snippet': _snippet(md, start, end),
                    'updated_at': source.updated_at,
                }
            )
        if len(result) >= limit:
            break
    return result[:limit]


async def get_graph(viewer_id: str, db: AsyncSession, include_unresolved: bool = True) -> dict:
    """All readable notes as nodes and the links between them as edges.

    Unresolved links of readable notes become ``ghost`` nodes keyed by their title.
    A link to a note the viewer cannot read is left out entirely.
    """
    readable = await readable_ids_subquery(viewer_id, db)
    notes = (
        await db.execute(
            select(Note.id, Note.title, Note.folder_id, Note.user_id, Note.updated_at)
            .where(Note.id.in_(select(readable.c.id)))
            .order_by(Note.updated_at.desc())
            .limit(MAX_GRAPH_NODES)
        )
    ).all()
    node_ids = {row.id for row in notes}
    tags = await Tags.get_tags_by_resources('note', list(node_ids), db=db) if node_ids else {}

    links = (
        await db.execute(
            select(
                NoteLink.source_note_id,
                NoteLink.target_note_id,
                NoteLink.target_key,
                NoteLink.target_title,
                NoteLink.occurrences,
            ).where(NoteLink.source_note_id.in_(select(readable.c.id)))
        )
    ).all()

    weights: dict[tuple[str, str], int] = defaultdict(int)
    ghosts: dict[str, dict] = {}
    for link in links:
        if link.source_note_id not in node_ids:
            continue
        if link.target_note_id is not None:
            if link.target_note_id in node_ids:
                weights[(link.source_note_id, link.target_note_id)] += link.occurrences
            continue
        if not include_unresolved:
            continue
        ghost_id = f'ghost:{link.target_key}'
        ghosts.setdefault(ghost_id, {'id': ghost_id, 'type': 'ghost', 'title': link.target_title})
        weights[(link.source_note_id, ghost_id)] += link.occurrences

    degree: dict[str, int] = defaultdict(int)
    for source, target in weights:
        degree[source] += 1
        degree[target] += 1

    nodes = [
        {
            'id': row.id,
            'type': 'note',
            'title': row.title,
            'folder_id': row.folder_id,
            'own': row.user_id == viewer_id,
            'tags': [tag['name'] for tag in tags.get(row.id, [])],
            'updated_at': row.updated_at,
            'degree': degree[row.id],
        }
        for row in notes
    ]
    nodes += [{**ghost, 'degree': degree[ghost['id']]} for ghost in ghosts.values()]
    edges = [{'source': source, 'target': target, 'weight': weight} for (source, target), weight in weights.items()]
    return {'nodes': nodes, 'edges': edges}


def local_subgraph(graph: dict, center_id: str, depth: int) -> dict:
    """The part of ``graph`` within ``depth`` links of ``center_id``, following links both ways."""
    neighbours: dict[str, set[str]] = defaultdict(set)
    for edge in graph['edges']:
        neighbours[edge['source']].add(edge['target'])
        neighbours[edge['target']].add(edge['source'])
    distance = {center_id: 0}
    queue = deque([center_id])
    while queue:
        current = queue.popleft()
        if distance[current] >= depth:
            continue
        for neighbour in neighbours[current]:
            if neighbour not in distance:
                distance[neighbour] = distance[current] + 1
                queue.append(neighbour)
    nodes = [{**node, 'distance': distance[node['id']]} for node in graph['nodes'] if node['id'] in distance]
    edges = [edge for edge in graph['edges'] if edge['source'] in distance and edge['target'] in distance]
    return {'nodes': nodes, 'edges': edges}


async def suggest_notes(viewer_id: str, db: AsyncSession, query: str = '', limit: int = 20) -> list[dict]:
    """Readable notes for ``[[`` autocompletion: title matches first, then most recently edited."""
    readable = await readable_ids_subquery(viewer_id, db)
    stmt = select(Note).where(Note.id.in_(select(readable.c.id)))
    query = ' '.join(query.split())
    if query:
        stmt = stmt.where(Note.title.ilike(_like_pattern(query), escape='\\'))
    notes = (await db.execute(stmt.order_by(Note.updated_at.desc()).limit(limit * 3))).scalars().all()
    key = normalize_title(query)
    notes = sorted(
        notes,
        key=lambda note: (
            normalize_title(note.title) != key,
            not normalize_title(note.title).startswith(key),
            -(note.updated_at or 0),
        ),
    )[:limit]
    return [
        {
            'id': note.id,
            'title': note.title,
            'folder_id': note.folder_id,
            'pages': [{'id': page['id'], 'title': page['title']} for page in _pages(note)],
            'updated_at': note.updated_at,
        }
        for note in notes
    ]
