"""Reading OKF frontmatter values: timestamps, actors, trust, lifecycle (fork:notes-graph).

All functions take the parsed frontmatter mapping and apply the consumer rules of
§11.2: null, an empty string and an empty list equal an absent key, and a single
item counts as a list with one item.
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass
from typing import Any

__all__ = [
    'HUMAN_REVIEWED',
    'MACHINE_CONFIRMED',
    'STATUSES',
    'UNVERIFIED',
    'Actor',
    'Event',
    'TimestampError',
    'agent_actor',
    'as_list',
    'current_events',
    'effective_status',
    'format_timestamp',
    'generated_at',
    'is_absent',
    'is_current_knowledge',
    'parse_actor',
    'parse_timestamp',
    'sources',
    'staleness',
    'tags',
    'trust_tier',
    'verification_events',
]

UNVERIFIED = 'unverified'
MACHINE_CONFIRMED = 'machine-confirmed'
HUMAN_REVIEWED = 'human-reviewed'

STATUSES = ('draft', 'stable', 'deprecated')

FRESH = 'fresh'
STALE = 'stale'
MALFORMED = 'malformed'


# --------------------------------------------------------------------------- absent values


def is_absent(value: Any) -> bool:
    return value is None or value == '' or value == [] or value == {}


def as_list(value: Any) -> list:
    """A list-valued field: absent → [], one item → [item]. Never splits strings at commas."""
    if is_absent(value):
        return []
    if isinstance(value, (list, tuple)):
        return [v for v in value if not is_absent(v)]
    return [value]


# --------------------------------------------------------------------------- timestamps


class TimestampError(ValueError):
    pass


_DATE = re.compile(r'^(\d{4})-(\d{2})-(\d{2})$')
_DATETIME = re.compile(r'^(\d{4})-(\d{2})-(\d{2})[Tt ](\d{2}):(\d{2}):(\d{2})(\.\d+)?([Zz]|[+-]\d{2}:\d{2})$')


def parse_timestamp(value: Any) -> dt.datetime:
    """Parses an OKF timestamp (§5) into an aware UTC datetime.

    Accepted: RFC 3339 date-time with an offset, or a full date (the start of that
    day in UTC), as a string or as a YAML-native date/datetime. A date-time without
    an offset is invalid.
    """
    if isinstance(value, dt.datetime):
        if value.tzinfo is None:
            raise TimestampError('date-time without offset')
        return value.astimezone(dt.UTC)
    if isinstance(value, dt.date):
        return dt.datetime(value.year, value.month, value.day, tzinfo=dt.UTC)
    if not isinstance(value, str):
        raise TimestampError(f'not a timestamp: {value!r}')
    text = value.strip()
    try:
        if _DATE.match(text):
            day = dt.date.fromisoformat(text)
            return dt.datetime(day.year, day.month, day.day, tzinfo=dt.UTC)
        if _DATETIME.match(text):
            normalized = text.replace('t', 'T').replace(' ', 'T')
            if normalized[-1] in 'Zz':
                normalized = normalized[:-1] + '+00:00'
            return dt.datetime.fromisoformat(normalized).astimezone(dt.UTC)
    except ValueError as e:
        raise TimestampError(str(e)) from e
    raise TimestampError(f'not an RFC 3339 date or date-time: {value!r}')


def format_timestamp(value: dt.datetime | int | float | None = None) -> str:
    """Formats a datetime or epoch seconds as ``YYYY-MM-DDTHH:MM:SSZ`` (UTC). Default: now."""
    if value is None:
        value = dt.datetime.now(dt.UTC)
    elif isinstance(value, (int, float)):
        # Open WebUI stores nanoseconds in some columns; accept s, ms, µs and ns.
        seconds = float(value)
        while seconds > 1e11:
            seconds /= 1000
        value = dt.datetime.fromtimestamp(seconds, dt.UTC)
    elif value.tzinfo is None:
        value = value.replace(tzinfo=dt.UTC)
    return value.astimezone(dt.UTC).strftime('%Y-%m-%dT%H:%M:%SZ')


def _try_timestamp(value: Any) -> dt.datetime | None:
    try:
        return parse_timestamp(value)
    except TimestampError:
        return None


# --------------------------------------------------------------------------- actors

_SCHEME = re.compile(r'^([A-Za-z][A-Za-z0-9+.\-]*):(.+)$')


@dataclass(frozen=True)
class Actor:
    """An actor (§7): ``<scheme>:<id>`` or ``<producer>/<version>``."""

    raw: str
    scheme: str | None = None  # human, team, process, or any other scheme
    id: str | None = None
    producer: str | None = None
    version: str | None = None

    @property
    def is_human(self) -> bool:
        return self.scheme == 'human'

    @property
    def is_agent(self) -> bool:
        return self.producer is not None


def parse_actor(value: Any) -> Actor:
    text = str(value).strip()
    slash = text.find('/')
    match = _SCHEME.match(text)
    if match and (slash == -1 or match.end(1) < slash):
        return Actor(text, scheme=match.group(1), id=match.group(2))
    if slash > 0:
        return Actor(text, producer=text[:slash], version=text[slash + 1 :])
    return Actor(text)


def agent_actor(producer: str, version: str) -> str:
    """``<producer>/<version>`` for an agent, e.g. ``open-webui-wiki/llama3.1:8b``.

    The producer must not look like a scheme, so colons and slashes are replaced there.
    """
    producer = re.sub(r'[\s:/]+', '-', producer.strip()) or 'agent'
    version = re.sub(r'\s+', '-', str(version).strip()) or 'unknown'
    return f'{producer}/{version}'


# --------------------------------------------------------------------------- trust


@dataclass(frozen=True)
class Event:
    by: Actor
    at: dt.datetime


def verification_events(fm: dict) -> list[Event]:
    """Valid ``verified`` events (§5.2). A bare mapping counts as one event; entries
    without ``by`` or with an unparseable ``at`` are ignored."""
    events = []
    for entry in as_list(fm.get('verified')):
        if not isinstance(entry, dict) or is_absent(entry.get('by')) or is_absent(entry.get('at')):
            continue
        at = _try_timestamp(entry.get('at'))
        if at is None:
            continue
        events.append(Event(parse_actor(entry['by']), at))
    return events


def generated_at(fm: dict, legacy: bool = False) -> dt.datetime | None:
    """``generated.at``; with ``legacy`` (bundles of v0.2 or older) falls back to ``timestamp``."""
    generated = fm.get('generated')
    if isinstance(generated, dict) and not is_absent(generated.get('at')):
        return _try_timestamp(generated.get('at'))
    if legacy and is_absent(generated) and not is_absent(fm.get('timestamp')):
        return _try_timestamp(fm.get('timestamp'))
    return None


def current_events(fm: dict, legacy: bool = False) -> list[Event]:
    """Events at or after ``generated.at`` (§5.3). Without ``generated`` all events are current.

    When ``generated`` is present but its ``at`` is missing or unparseable, no event can
    be shown to be current, so none is (the safe direction).
    """
    events = verification_events(fm)
    generated = fm.get('generated')
    has_generated = not is_absent(generated) or (legacy and not is_absent(fm.get('timestamp')))
    if not has_generated:
        return events
    at = generated_at(fm, legacy)
    if at is None:
        return []
    return [e for e in events if e.at >= at]


def trust_tier(fm: dict, legacy: bool = False) -> str:
    events = current_events(fm, legacy)
    if not events:
        return UNVERIFIED
    if any(e.by.is_human for e in events):
        return HUMAN_REVIEWED
    return MACHINE_CONFIRMED


# --------------------------------------------------------------------------- lifecycle


def effective_status(fm: dict) -> str:
    """The raw ``status`` value, or ``stable`` when absent (§5.4)."""
    status = fm.get('status')
    return 'stable' if is_absent(status) else str(status)


def is_current_knowledge(fm: dict) -> bool:
    """False for deprecated concepts and for unknown status values (§5.4)."""
    return effective_status(fm) in ('stable', 'draft')


def staleness(fm: dict, now: dt.datetime | None = None) -> str | None:
    """``None`` without ``stale_after``, else ``fresh``, ``stale`` or ``malformed`` (§5.5).

    A malformed value is never fresh.
    """
    value = fm.get('stale_after')
    if is_absent(value):
        return None
    at = _try_timestamp(value)
    if at is None:
        return MALFORMED
    now = now or dt.datetime.now(dt.UTC)
    return STALE if now >= at else FRESH


# --------------------------------------------------------------------------- simple fields


def tags(fm: dict) -> list[str]:
    return [str(t) for t in as_list(fm.get('tags'))]


def sources(fm: dict) -> list[dict]:
    """``sources`` entries that have the required ``resource`` (§5.1, §11.2 rule 3)."""
    return [s for s in as_list(fm.get('sources')) if isinstance(s, dict) and not is_absent(s.get('resource'))]
