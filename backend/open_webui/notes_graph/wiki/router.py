"""HTTP API to set up and configure wikis, mounted at /api/v1/notes-graph/wiki (fork:notes-graph).

A wiki is a note folder (with its subfolders) that the LLM maintains. Rights come from the
root folder (see ``access``). Global settings are admin only. Jobs, export, import and the
agent add their own routers next to this one.
"""

import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, ValidationError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from open_webui.constants import ERROR_MESSAGES
from open_webui.internal.db import get_async_session
from open_webui.models.folders import Folders
from open_webui.notes_graph.wiki import access
from open_webui.notes_graph.wiki.models import WikiForm, WikiModel, Wikis, WikiUpdateForm
from open_webui.notes_graph.wiki.settings import (
    WikiConfig,
    WikiConfigPatch,
    WikiGlobalSettings,
    check_model,
    effective_config,
    get_global_settings,
    set_global_settings,
)
from open_webui.utils.auth import get_admin_user, get_verified_user

log = logging.getLogger(__name__)

router = APIRouter()

MAX_NAME_LENGTH = 200


class WikiResponse(BaseModel):
    id: str
    user_id: str
    root_folder_id: str
    folder_name: str | None = None
    name: str
    # Configuration with defaults filled in; ``config.model`` is None when the wiki uses the default.
    config: dict
    # The model the wiki runs with: its own, else the admin's default model.
    model: str | None = None
    permission: access.Permission
    created_at: int
    updated_at: int


class WikiCreateForm(BaseModel):
    model_config = ConfigDict(extra='forbid')

    folder_id: str
    # Defaults to the folder's name.
    name: str | None = None
    config: WikiConfigPatch | None = None


class WikiUpdateRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')

    name: str | None = None
    config: WikiConfigPatch | None = None


def _bad_request(error: Exception) -> HTTPException:
    if isinstance(error, ValidationError):
        detail = '; '.join(
            f'{".".join(str(part) for part in item["loc"])}: {item["msg"]}' if item.get('loc') else item['msg']
            for item in error.errors()
        )
    else:
        detail = str(error)
    return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=detail)


def _clean_name(name: str | None) -> str | None:
    if name is None:
        return None
    name = ' '.join(name.split())
    if not name:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail='The name must not be empty')
    return name[:MAX_NAME_LENGTH]


async def _response(
    wiki: WikiModel, permission: access.Permission, settings: WikiGlobalSettings, db: AsyncSession
) -> WikiResponse:
    folder = await Folders.get_folder_by_id(wiki.root_folder_id, db=db)
    config = effective_config(wiki.config)
    return WikiResponse(
        **wiki.model_dump(exclude={'config'}),
        folder_name=folder.name if folder else None,
        config=config.model_dump(),
        model=config.model or settings.default_model,
        permission=permission,
    )


def _apply_patch(stored: dict | None, patch: WikiConfigPatch) -> tuple[dict, dict]:
    """Returns (changes for ``Wikis.update_wiki_by_id``, stored config after the change).

    A key set to None is removed and goes back to its default. ``export`` is merged key by key.
    """
    stored = dict(stored or {})
    changes: dict[str, Any] = {}
    for key, value in patch.model_dump(exclude_unset=True).items():
        if key == 'export' and value is not None:
            export = dict(stored.get('export') or {})
            for option, option_value in value.items():
                if option_value is None:
                    export.pop(option, None)
                else:
                    export[option] = option_value
            value = export
        changes[key] = value
    after = {**stored, **changes}
    return changes, {key: value for key, value in after.items() if value is not None}


def _validated(stored: dict, settings: WikiGlobalSettings) -> WikiConfig:
    try:
        config = WikiConfig(**stored)
        check_model(config.model, settings)
    except (ValidationError, ValueError) as error:
        raise _bad_request(error)
    return config


####################
# Global settings (admin)
####################


@router.get('/settings', response_model=WikiGlobalSettings)
async def get_settings(user=Depends(get_admin_user), db: AsyncSession = Depends(get_async_session)):
    return await get_global_settings(db=db)


@router.post('/settings', response_model=WikiGlobalSettings)
async def update_settings(
    form: dict[str, Any], user=Depends(get_admin_user), db: AsyncSession = Depends(get_async_session)
):
    """Changes the keys sent; the others keep their values."""
    unknown = set(form) - set(WikiGlobalSettings.model_fields)
    if unknown:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=f'Unknown settings: {", ".join(sorted(unknown))}'
        )
    try:
        return await set_global_settings(form, db=db)
    except (ValidationError, ValueError) as error:
        raise _bad_request(error)


@router.get('/config')
async def get_user_config(
    request: Request, user=Depends(get_verified_user), db: AsyncSession = Depends(get_async_session)
):
    """What the wiki dialogs need to know: whether wikis are available, models, defaults."""
    settings = await get_global_settings(db=db)
    try:
        await access.check_wiki_feature(request, user, db)
        available = True
    except HTTPException:
        available = False
    return {
        'enabled': settings.enabled,
        'available': available,
        'allowed_models': settings.allowed_models,
        'default_model': settings.default_model,
        'allow_url_ingest': settings.allow_url_ingest,
        'allow_schedules': settings.allow_schedules,
        'defaults': WikiConfig().model_dump(),
    }


####################
# Wikis
####################


@router.get('/', response_model=list[WikiResponse])
async def list_wikis(request: Request, user=Depends(get_verified_user), db: AsyncSession = Depends(get_async_session)):
    """Wikis whose root folder the user may read."""
    settings = await access.check_wiki_feature(request, user, db)
    return [
        await _response(wiki, permission, settings, db) for wiki, permission in await access.readable_wikis(user.id, db)
    ]


@router.post('/create', response_model=WikiResponse)
async def create_wiki(
    request: Request,
    form: WikiCreateForm,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    """Sets up a folder as a wiki. Needs write access to the folder.

    A folder can belong to one wiki only, so neither the folder, nor a parent, nor a subfolder
    may be a wiki already.
    """
    settings = await access.check_wiki_feature(request, user, db)
    folder = await Folders.get_folder_by_id(form.folder_id, db=db)
    permission = await access.folder_permission(user.id, folder, db) if folder else None
    if permission is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)
    if permission != 'write':
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.ACCESS_PROHIBITED)

    if await access.get_wiki_for_folder(folder, db):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail='This folder already belongs to a wiki')
    subfolders = await access.descendant_folder_ids(folder.id, db)
    if subfolders and await Wikis.get_wikis_by_root_folder_ids(subfolders, db=db):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail='A subfolder of this folder is a wiki')

    _, stored = _apply_patch({}, form.config or WikiConfigPatch())
    # Everything is written out, so readers of wiki.config (export, agent) find every value
    # there even without the defaults of this module.
    config = _validated(stored, settings).model_dump(exclude_none=True)
    config.update(schedule_owner_changes(form.config, user))
    config.update(subscription_changes(None, form.config))
    try:
        wiki = await Wikis.insert_new_wiki(
            user.id,
            WikiForm(root_folder_id=folder.id, name=_clean_name(form.name) or folder.name, config=config),
            db=db,
        )
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail='This folder already belongs to a wiki')
    return await _response(wiki, 'write', settings, db)


@router.get('/folder/{folder_id}', response_model=WikiResponse | None)
async def get_wiki_by_folder(
    request: Request, folder_id: str, user=Depends(get_verified_user), db: AsyncSession = Depends(get_async_session)
):
    """The wiki the folder belongs to (as root or subfolder), or null.

    Also null if the user may read the folder but not the wiki's root folder.
    """
    settings = await access.check_wiki_feature(request, user, db)
    folder = await Folders.get_folder_by_id(folder_id, db=db)
    if not folder or not await access.folder_permission(user.id, folder, db):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)
    wiki = await access.get_wiki_for_folder(folder, db)
    if not wiki:
        return None
    try:
        wiki, permission = await access.require_wiki(wiki.id, user, 'read', db)
    except HTTPException:
        return None
    return await _response(wiki, permission, settings, db)


@router.get('/{id}', response_model=WikiResponse)
async def get_wiki(
    request: Request, id: str, user=Depends(get_verified_user), db: AsyncSession = Depends(get_async_session)
):
    settings = await access.check_wiki_feature(request, user, db)
    wiki, permission = await access.require_wiki(id, user, 'read', db)
    return await _response(wiki, permission, settings, db)


@router.post('/{id}/update', response_model=WikiResponse)
async def update_wiki(
    request: Request,
    id: str,
    form: WikiUpdateRequest,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    """Changes the name and the configuration keys sent. Needs write access to the root folder."""
    settings = await access.check_wiki_feature(request, user, db)
    wiki, _ = await access.require_wiki(id, user, 'write', db)
    update = WikiUpdateForm()
    if form.name is not None:
        update.name = _clean_name(form.name)
    if form.config is not None:
        changes, stored = _apply_patch(wiki.config, form.config)
        _validated(stored, settings)
        changes = {**changes, **schedule_owner_changes(form.config, user)} if changes else changes
        changes = {**changes, **subscription_changes(wiki.config, form.config)} if changes else changes
        if changes:
            update.config = changes
    updated = await Wikis.update_wiki_by_id(id, update, db=db)
    if not updated:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)
    return await _response(updated, 'write', settings, db)


@router.delete('/{id}/delete')
async def delete_wiki(
    request: Request, id: str, user=Depends(get_verified_user), db: AsyncSession = Depends(get_async_session)
):
    """Removes the wiki and its history (sources, jobs, changes, log). The notes and folders stay.

    Only the owner of the root folder, the person who set up the wiki, or an admin may do this,
    because the change history is lost with it.
    """
    await access.check_wiki_feature(request, user, db)
    wiki = await Wikis.get_wiki_by_id(id, db=db)
    if not wiki:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)
    if user.role != 'admin':
        wiki, _ = await access.require_wiki(id, user, 'read', db)
        folder = await Folders.get_folder_by_id(wiki.root_folder_id, db=db)
        if user.id != wiki.user_id and (not folder or folder.user_id != user.id):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ERROR_MESSAGES.ACCESS_PROHIBITED)
    await Wikis.delete_wiki_by_id(id, db=db)
    return {'status': True}


# Agent jobs and change history (step 7): /{id}/jobs..., /{id}/changes...
from open_webui.notes_graph.wiki.agent.router import router as agent_router  # noqa: E402

router.include_router(agent_router)

# Ingest of sources (step 8): /{id}/sources...
from open_webui.notes_graph.wiki.ingest.auto import install_event_sink, subscription_changes  # noqa: E402
from open_webui.notes_graph.wiki.ingest.router import router as ingest_router  # noqa: E402

router.include_router(ingest_router)
install_event_sink()

# Lint jobs, report and schedule (step 11): /{id}/lint...
from open_webui.notes_graph.wiki.lint.router import router as lint_router  # noqa: E402
from open_webui.notes_graph.wiki.lint.scheduler import schedule_owner_changes  # noqa: E402

router.include_router(lint_router)
