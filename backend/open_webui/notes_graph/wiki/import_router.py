"""HTTP API of the OKF import, mounted below /api/v1/notes-graph (fork:notes-graph).

``POST /wiki/import/preview`` and ``POST /wiki/import`` take the same multipart form: the
ZIP, the target folder and the options. The preview only reads; the import plans again
with the same options (the database may have changed in between) and carries it out.
Both need the notes feature and write access to the target folder.
"""

import json

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile, status
from sqlalchemy.ext.asyncio import AsyncSession

from open_webui.constants import ERROR_MESSAGES
from open_webui.internal.db import get_async_session
from open_webui.notes_graph.okf import Bundle
from open_webui.notes_graph.wiki import okf_import
from open_webui.routers.folders import check_folders_permission
from open_webui.routers.notes import check_notes_access
from open_webui.utils.auth import get_verified_user

router = APIRouter()


async def _read(
    request: Request,
    user,
    db: AsyncSession,
    file: UploadFile,
    folder_id: str,
    on_conflict: str,
    untyped: str,
    overrides: str | None,
    wiki_name: str | None,
) -> tuple[Bundle, okf_import.ImportOptions]:
    await check_notes_access(user, db=db)
    await check_folders_permission(request, user, db=db)
    if on_conflict not in okf_import.CONFLICT_ACTIONS or untyped not in ('note', 'skip'):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=ERROR_MESSAGES.DEFAULT('Invalid option'))
    try:
        parsed_overrides = json.loads(overrides) if overrides else {}
        if not isinstance(parsed_overrides, dict) or any(
            v not in okf_import.CONFLICT_ACTIONS for v in parsed_overrides.values()
        ):
            raise ValueError
    except ValueError:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=ERROR_MESSAGES.DEFAULT('Invalid overrides'))

    data = await file.read(okf_import.MAX_ZIP_BYTES + 1)
    try:
        bundle = Bundle.from_files(okf_import.read_zip(data))
    except okf_import.OkfImportError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=ERROR_MESSAGES.DEFAULT(str(e)))
    options = okf_import.ImportOptions(
        folder_id=folder_id,
        on_conflict=on_conflict,
        untyped=untyped,
        overrides=parsed_overrides,
        wiki_name=(wiki_name or '').strip() or None,
    )
    return bundle, options


async def _plan(bundle, user, options, db):
    try:
        return await okf_import.plan_import(bundle, user, options, db=db)
    except okf_import.OkfImportError:
        # Same answer for a missing and a foreign folder, like upstream's notes router.
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)


@router.post('/wiki/import/preview')
async def preview_import(
    request: Request,
    file: UploadFile = File(...),
    folder_id: str = Form(...),
    on_conflict: str = Form('update'),
    untyped: str = Form('note'),
    overrides: str | None = Form(None),
    wiki_name: str | None = Form(None),
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    bundle, options = await _read(request, user, db, file, folder_id, on_conflict, untyped, overrides, wiki_name)
    plan = await _plan(bundle, user, options, db)
    return plan.to_dict()


@router.post('/wiki/import')
async def run_import(
    request: Request,
    file: UploadFile = File(...),
    folder_id: str = Form(...),
    on_conflict: str = Form('update'),
    untyped: str = Form('note'),
    overrides: str | None = Form(None),
    wiki_name: str | None = Form(None),
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    bundle, options = await _read(request, user, db, file, folder_id, on_conflict, untyped, overrides, wiki_name)
    plan = await _plan(bundle, user, options, db)
    try:
        result = await okf_import.apply_import(bundle, plan, user, db=db, filename=file.filename)
    except okf_import.OkfImportError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=ERROR_MESSAGES.DEFAULT(str(e)))
    return {'plan': plan.to_dict(), 'result': result}
