"""HTTP API of the notes graph, mounted at /api/v1/notes-graph (fork:notes-graph).

Access follows upstream's notes router: the notes feature must be enabled and
allowed for the user, a single note needs read access (admins may open any note),
and every list only contains notes the viewer may read themselves.
"""

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from open_webui.constants import ERROR_MESSAGES
from open_webui.events import EVENTS, publish_event
from open_webui.internal.db import get_async_session
from open_webui.models.notes import NotePageConflict, Notes, NoteUpdateForm, get_page
from open_webui.notes_graph import NOTES_GRAPH_VERSION, queries, rewrite, service, tree
from open_webui.notes_graph.wiki.router import router as wiki_router
from open_webui.routers.folders import check_folders_permission
from open_webui.routers.notes import check_notes_access
from open_webui.socket.main import close_changed_note_documents, sio
from open_webui.utils.access_control.notes import has_note_access
from open_webui.utils.auth import get_admin_user, get_verified_user
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

router = APIRouter()
# LLM wiki: /api/v1/notes-graph/wiki/...
router.include_router(wiki_router, prefix='/wiki')

# Wiki export (W5); kept in its own module to keep this file small.
from open_webui.notes_graph.wiki import export_router  # noqa: E402

router.include_router(export_router.router)


class LinkMentionsForm(BaseModel):
    source_note_id: str
    page_id: str | None = None


async def _readable_note(id: str, user, db: AsyncSession):
    note = await Notes.get_note_by_id(id, db=db)
    if not note:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)
    if user.role != 'admin' and not await has_note_access(user.id, note, 'read', db):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.DEFAULT())
    return note


async def _prepare(user, db: AsyncSession):
    await check_notes_access(user, db=db)
    await service.ensure_index(db=db)


@router.get('/status')
async def get_status(user=Depends(get_verified_user)):
    return {'status': 'ok', 'version': NOTES_GRAPH_VERSION}


@router.get('/notes/{id}/backlinks')
async def get_backlinks(id: str, user=Depends(get_verified_user), db: AsyncSession = Depends(get_async_session)):
    await _prepare(user, db)
    note = await _readable_note(id, user, db)
    return await queries.get_backlinks(note, user.id, db)


@router.get('/notes/{id}/mentions')
async def get_unlinked_mentions(
    id: str,
    limit: int = Query(default=50, ge=1, le=200),
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    await _prepare(user, db)
    note = await _readable_note(id, user, db)
    mentions = await queries.get_unlinked_mentions(note, user.id, db, limit=limit)
    writable: dict[str, bool] = {}
    for mention in mentions:
        source_id = mention['note_id']
        if source_id not in writable:
            source = await Notes.get_note_by_id(source_id, db=db)
            writable[source_id] = bool(source) and (
                user.role == 'admin' or await has_note_access(user.id, source, 'write', db)
            )
        mention['writable'] = writable[source_id] and rewrite.linkable_title(note.title) is not None
    return mentions


@router.post('/notes/{id}/mentions/link')
async def link_mentions(
    request: Request,
    id: str,
    form_data: LinkMentionsForm,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    """Turns the mentions of note ``id`` in one page of the source note into wikilinks.

    Needs read access to the linked note and write access to the source note, like an
    edit in the editor. Open editors of that page reload, as after any external edit.
    """
    await _prepare(user, db)
    target = await _readable_note(id, user, db)
    title = rewrite.linkable_title(target.title)
    if not title:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail='This title cannot be linked')
    source = await Notes.get_note_by_id(form_data.source_note_id, db=db)
    if not source:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)
    if user.role != 'admin' and not await has_note_access(user.id, source, 'write', db):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.DEFAULT())
    if source.id == target.id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail='A note cannot link to itself')

    try:
        page = get_page(source.data, form_data.page_id)
    except Exception:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)
    content, count = rewrite.link_mentions_in_content(page.get('content') or {}, target.id, title)
    if not count:
        return {'status': 'ok', 'linked': 0}

    try:
        updated = await Notes.update_note_by_id(
            source.id,
            NoteUpdateForm(page_id=page['id'], page_revision=page.get('revision', 0), data={'content': content}),
            db=db,
        )
    except NotePageConflict as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e))
    if not updated:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)

    # Same follow-up as upstream's note update endpoint.
    await close_changed_note_documents(source, updated)
    await sio.emit('events', {'data': {'type': 'note:updated', 'data': updated.model_dump()}}, to=f'note:{updated.id}')
    await publish_event(request, EVENTS.NOTE_UPDATED, actor=user, subject_id=updated.id, data={'title': updated.title})
    return {'status': 'ok', 'linked': count}


@router.get('/graph')
async def get_graph(
    include_unresolved: bool = True,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    await _prepare(user, db)
    return await queries.get_graph(user.id, db, include_unresolved=include_unresolved)


@router.get('/notes/{id}/graph')
async def get_local_graph(
    id: str,
    depth: int = Query(default=1, ge=1, le=3),
    include_unresolved: bool = True,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    await _prepare(user, db)
    note = await _readable_note(id, user, db)
    graph = await queries.get_graph(user.id, db, include_unresolved=include_unresolved)
    if not any(node['id'] == note.id for node in graph['nodes']):
        # An admin viewing someone else's note sees the note itself, but no unreadable neighbours.
        graph['nodes'].append({'id': note.id, 'type': 'note', 'title': note.title, 'degree': 0})
    return queries.local_subgraph(graph, note.id, depth)


@router.get('/tree')
async def get_tree(request: Request, user=Depends(get_verified_user), db: AsyncSession = Depends(get_async_session)):
    """Readable notes grouped by the folders the viewer may see.

    Folders are left out when the folders feature is off or not allowed for the user;
    every note then sits at the root.
    """
    await check_notes_access(user, db=db)
    try:
        await check_folders_permission(request, user, db=db)
        include_folders = True
    except HTTPException:
        include_folders = False
    return await tree.get_tree(user.id, db, include_folders=include_folders)


@router.get('/suggest')
async def suggest_notes(
    q: str = '',
    limit: int = Query(default=20, ge=1, le=50),
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    await _prepare(user, db)
    return await queries.suggest_notes(user.id, db, query=q, limit=limit)


@router.post('/reindex')
async def reindex(user=Depends(get_admin_user), db: AsyncSession = Depends(get_async_session)):
    count = await service.reindex_all(db=db)
    return {'status': 'ok', 'notes': count}


from open_webui.notes_graph.wiki import import_router as _wiki_import_router  # noqa: E402

router.include_router(_wiki_import_router.router)

# OKF properties of wiki notes (property bar in the note editor)
from open_webui.notes_graph.wiki.concept_router import router as _concept_router  # noqa: E402

router.include_router(_concept_router)
