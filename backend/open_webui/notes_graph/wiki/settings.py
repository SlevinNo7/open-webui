"""Settings of the LLM wiki: global admin settings and the configuration of each wiki (fork:notes-graph).

Global settings live in ``wiki_settings``, one row per key; a key without a row has its
default from ``WikiGlobalSettings``. The configuration of one wiki lives in ``wiki.config``
and holds only what was set for that wiki; ``effective_config`` fills in the defaults.
Neither touches upstream's ``config.py``, so upstream merges stay free of conflicts.
"""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlalchemy.ext.asyncio import AsyncSession

from open_webui.notes_graph.wiki.models import Wikis

Autonomy = Literal['suggest', 'draft', 'autonomous']
LintSchedule = Literal['off', 'daily', 'weekly']

DEFAULT_TYPES = ['Konzept', 'Person', 'Projekt', 'Quelle', 'Zusammenfassung', 'Glossar']

DEFAULT_INSTRUCTIONS = """# Wiki-Anweisungen

Dieses Wiki wird von einem Sprachmodell gepflegt und von Menschen gelesen und geprüft.

## Zweck
Beschreibe hier in ein, zwei Sätzen, worum es in diesem Wiki geht und für wen es ist.

## Seiten
- Eine Seite beschreibt genau ein Konzept. Der Titel ist der übliche Name des Konzepts.
- Jede Seite hat einen Typ aus der Typenliste und eine Beschreibung in einem Satz.
- Der erste Absatz erklärt das Konzept so, dass er auch allein verständlich ist.
- Verwandte Seiten werden mit [[Wikilinks]] verlinkt, auch wenn es sie noch nicht gibt.

## Quellen
- Jede Aussage aus einer Quelle bekommt eine Fußnote mit der Quellen-ID, z. B. [^quelle-id].
- Widerspricht eine neue Quelle einer bestehenden Aussage, wird das sichtbar vermerkt
  und nicht still überschrieben.

## Stil
- Sachlich, knapp, in der Sprache der vorhandenen Seiten.
- Keine Vermutungen als Tatsachen; Unsicheres als offen kennzeichnen.
"""


class WikiGlobalSettings(BaseModel):
    """Global settings an admin sets under Admin settings → Wiki."""

    model_config = ConfigDict(extra='forbid')

    enabled: bool = True
    # 'all': everyone who may use notes and folders; 'groups': only members of group_ids.
    access: Literal['all', 'groups'] = 'all'
    group_ids: list[str] = Field(default_factory=list)
    # Empty: every model the user may use.
    allowed_models: list[str] = Field(default_factory=list)
    default_model: str | None = None
    max_steps: int = Field(default=30, ge=1, le=500)
    max_tokens: int = Field(default=200_000, ge=1_000, le=10_000_000)
    max_pages_per_ingest: int = Field(default=15, ge=1, le=200)
    max_source_mb: int = Field(default=20, ge=1, le=1_000)
    max_concurrent_jobs: int = Field(default=2, ge=1, le=50)
    allow_schedules: bool = True
    min_schedule_interval_hours: int = Field(default=24, ge=1, le=24 * 30)
    allow_url_ingest: bool = True

    @field_validator('default_model')
    @classmethod
    def _blank_is_none(cls, value: str | None) -> str | None:
        return value or None

    def check(self) -> None:
        if self.default_model and self.allowed_models and self.default_model not in self.allowed_models:
            raise ValueError('The default model must be one of the allowed models')


class WikiExportOptions(BaseModel):
    """How the OKF export (step 5) writes the bundle. Stored as ``wiki.config['export']``."""

    model_config = ConfigDict(extra='allow')

    include_drafts: bool = True
    include_deprecated: bool = True
    # Raw sources in references/; off by default because of copyright.
    include_references: bool = False
    link_style: Literal['relative', 'root'] = 'relative'


class WikiExportOptionsPatch(BaseModel):
    model_config = ConfigDict(extra='forbid')

    include_drafts: bool | None = None
    include_deprecated: bool | None = None
    include_references: bool | None = None
    link_style: Literal['relative', 'root'] | None = None


class WikiConfig(BaseModel):
    """Configuration of one wiki, shown in the wiki settings dialog at the folder.

    Unknown keys are kept, so later steps can store their own options without a change here.
    """

    model_config = ConfigDict(extra='allow')

    description: str = ''
    license: str | None = None
    # None: the admin's default model.
    model: str | None = None
    # Karpathy's "schema": purpose, page types, style; exported as AGENTS.md.
    instructions: str = DEFAULT_INSTRUCTIONS
    types: list[str] = Field(default_factory=lambda: list(DEFAULT_TYPES))
    # Knowledge bases whose new files are ingested automatically.
    knowledge_ids: list[str] = Field(default_factory=list)
    allow_url_ingest: bool = True
    allow_chat_ingest: bool = True
    autonomy: Autonomy = 'autonomous'
    lint_schedule: LintSchedule = 'off'
    lint_with_ai: bool = False
    # OKF options
    okf_version: Literal['0.3'] = '0.3'
    actor_naming: Literal['username', 'pseudonym'] = 'username'
    # Default stale_after of new concepts in days; None: no default.
    stale_after_days: int | None = Field(default=None, ge=1, le=3650)
    export: WikiExportOptions = Field(default_factory=lambda: WikiExportOptions())


class WikiConfigPatch(BaseModel):
    """Keys to change in a wiki's configuration. A key set to None goes back to its default."""

    model_config = ConfigDict(extra='forbid')

    description: str | None = None
    license: str | None = None
    model: str | None = None
    instructions: str | None = None
    types: list[str] | None = None
    knowledge_ids: list[str] | None = None
    allow_url_ingest: bool | None = None
    allow_chat_ingest: bool | None = None
    autonomy: Autonomy | None = None
    lint_schedule: LintSchedule | None = None
    lint_with_ai: bool | None = None
    okf_version: Literal['0.3'] | None = None
    actor_naming: Literal['username', 'pseudonym'] | None = None
    stale_after_days: int | None = Field(default=None, ge=1, le=3650)
    # Merged key by key into the stored export options.
    export: WikiExportOptionsPatch | None = None

    @field_validator('types')
    @classmethod
    def _clean_types(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        seen: list[str] = []
        for item in value:
            item = item.strip()
            if item and item not in seen:
                seen.append(item)
        return seen


async def get_global_settings(db: AsyncSession | None = None) -> WikiGlobalSettings:
    """Stored values over the defaults. A stored value that no longer validates falls back to its default."""
    stored = await Wikis.get_settings(db=db)
    known = {key: value for key, value in stored.items() if key in WikiGlobalSettings.model_fields}
    try:
        return WikiGlobalSettings(**known)
    except ValidationError:
        values = {}
        for key, value in known.items():
            try:
                WikiGlobalSettings(**{key: value})
                values[key] = value
            except ValidationError:
                pass
        return WikiGlobalSettings(**values)


async def set_global_settings(form: dict[str, Any], db: AsyncSession | None = None) -> WikiGlobalSettings:
    """Validates the changed keys together with the stored ones and writes the changed keys.

    Raises ``ValueError`` (or ``ValidationError``) when the result is not valid.
    """
    current = await get_global_settings(db=db)
    merged = WikiGlobalSettings(**{**current.model_dump(), **form})
    merged.check()
    for key in form:
        await Wikis.set_setting(key, getattr(merged, key), db=db)
    return merged


def effective_config(stored: dict | None, settings: WikiGlobalSettings | None = None) -> WikiConfig:
    """The wiki's configuration with defaults filled in.

    Stored values that do not validate (for example after a downgrade) fall back to their default.
    """
    stored = stored or {}
    try:
        config = WikiConfig(**stored)
    except ValidationError as error:
        bad = {str(item['loc'][0]) for item in error.errors() if item.get('loc')}
        config = WikiConfig(**{key: value for key, value in stored.items() if key not in bad})
    if settings is not None and not config.model:
        config.model = settings.default_model
    return config


def check_model(model: str | None, settings: WikiGlobalSettings) -> None:
    """Raises ``ValueError`` if the admin did not allow the model."""
    if model and settings.allowed_models and model not in settings.allowed_models:
        raise ValueError(f'Model {model} is not allowed for wikis')
