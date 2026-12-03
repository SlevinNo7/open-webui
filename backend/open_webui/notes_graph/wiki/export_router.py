"""HTTP endpoint for the OKF export of a wiki (fork:notes-graph).

Mounted into the notes graph router, so it lives at
``/api/v1/notes-graph/wiki/{id}/export`` (next to the rest of the wiki API). The viewer needs the
wiki feature (``access.check_wiki_feature``) and read
access to the wiki's root folder (admins may export any wiki); the bundle then holds
only the notes the viewer may read themselves.
"""

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from open_webui.constants import ERROR_MESSAGES
from open_webui.internal.db import get_async_session
from open_webui.models.folders import Folders
from open_webui.notes_graph.okf.paths import slugify
from open_webui.notes_graph.wiki import access
from open_webui.notes_graph.wiki.export import ExportError, export_wiki, zip_files
from open_webui.notes_graph.wiki.models import WikiJobForm, Wikis
from open_webui.routers.notes import check_notes_access
from open_webui.utils.access_control.folders import has_folder_access
from open_webui.utils.auth import get_verified_user

router = APIRouter()


async def can_read_wiki(wiki, user, db: AsyncSession) -> bool:
    if user.role == 'admin' or wiki.user_id == user.id:
        return True
    folder = await Folders.get_folder_by_id(wiki.root_folder_id, db=db)
    return folder is not None and await has_folder_access(user.id, folder, 'read', db)


@router.get('/wiki/{id}/export')
async def export_wiki_zip(
    request: Request, id: str, user=Depends(get_verified_user), db: AsyncSession = Depends(get_async_session)
):
    await check_notes_access(user, db=db)
    await access.check_wiki_feature(request, user, db)
    wiki = await Wikis.get_wiki_by_id(id, db=db)
    if wiki is None or not await can_read_wiki(wiki, user, db):
        # Same answer for unknown and unreadable wikis, so ids cannot be probed.
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)

    job = await Wikis.insert_new_job(wiki.id, user.id, WikiJobForm(kind='export'), db=db)
    await Wikis.start_job(job.id, db=db)
    try:
        result = await export_wiki(wiki, user.id, db)
    except ExportError as e:
        issues = [{'path': i.path, 'code': i.code, 'message': i.message} for i in e.issues]
        await Wikis.finish_job(job.id, 'failed', result={'errors': issues}, db=db)
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={'message': 'The exported bundle is not OKF conformant', 'errors': issues},
        )
    except Exception:
        await Wikis.finish_job(job.id, 'failed', db=db)
        raise

    warnings = [i for i in result.issues if i.severity == 'warning']
    await Wikis.finish_job(
        job.id,
        'succeeded',
        result={'files': len(result.files), 'notes': result.notes, 'warnings': len(warnings)},
        db=db,
    )
    filename = f'{slugify(wiki.name, fallback="wiki")}.zip'
    return Response(
        content=zip_files(result.files),
        media_type='application/zip',
        headers={
            'Content-Disposition': f'attachment; filename="{filename}"',
            'X-OKF-Notes': str(result.notes),
            'X-OKF-Warnings': str(len(warnings)),
        },
    )
