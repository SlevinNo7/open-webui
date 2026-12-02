"""HTTP API of the notes graph, mounted at /api/v1/notes-graph (fork:notes-graph)."""

from fastapi import APIRouter, Depends
from open_webui.notes_graph import NOTES_GRAPH_VERSION
from open_webui.utils.auth import get_verified_user

router = APIRouter()


@router.get('/status')
async def get_status(user=Depends(get_verified_user)):
    return {'status': 'ok', 'version': NOTES_GRAPH_VERSION}
