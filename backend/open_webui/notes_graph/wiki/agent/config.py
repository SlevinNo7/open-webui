"""Settings the agent runtime reads (fork:notes-graph).

The admin's global settings and each wiki's configuration live in ``wiki.settings``. This
module flattens what the agent needs into one dict and adds a few agent-only limits that
have no admin setting yet (``AGENT_DEFAULTS``; a wiki may override them in its config).
"""

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from open_webui.notes_graph.wiki.models import WikiModel
from open_webui.notes_graph.wiki.settings import effective_config as wiki_config
from open_webui.notes_graph.wiki.settings import get_global_settings

PRODUCER = 'open-webui-wiki'

AGENT_DEFAULTS: dict[str, Any] = {
    # Characters of one page the agent may write.
    'max_page_chars': 60_000,
    # Wall clock limit of one job in seconds.
    'job_timeout': 900,
}

# Used where no wiki or settings are at hand (e.g. a bare WikiWorkspace in tests).
DEFAULTS: dict[str, Any] = {
    **AGENT_DEFAULTS,
    'model': None,
    'instructions': '',
    'autonomy': 'autonomous',
    'types': [],
    'default_type': 'concept',
    'max_steps': 30,
    'max_tokens': 200_000,
    'max_pages_per_job': 15,
    'max_concurrent_jobs': 2,
    'allowed_models': [],
}


async def effective_config(wiki: WikiModel, db: AsyncSession | None = None) -> dict[str, Any]:
    settings = await get_global_settings(db=db)
    config = wiki_config(wiki.config, settings)
    stored = wiki.config or {}
    result = {
        **DEFAULTS,
        'model': config.model,
        'instructions': config.instructions or '',
        'autonomy': config.autonomy,
        'types': list(config.types),
        'default_type': config.types[0] if config.types else DEFAULTS['default_type'],
        'max_steps': settings.max_steps,
        'max_tokens': settings.max_tokens,
        'max_pages_per_job': settings.max_pages_per_ingest,
        'max_concurrent_jobs': settings.max_concurrent_jobs,
        'allowed_models': list(settings.allowed_models),
    }
    for key, default in AGENT_DEFAULTS.items():
        try:
            result[key] = max(1, int(stored.get(key, default)))
        except (TypeError, ValueError):
            result[key] = default
    return result
