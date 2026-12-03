"""Timestamps, actors, trust tiers and lifecycle (fork:notes-graph)."""

import datetime as dt

import pytest

from open_webui.notes_graph.okf.model import (
    HUMAN_REVIEWED,
    MACHINE_CONFIRMED,
    UNVERIFIED,
    TimestampError,
    agent_actor,
    as_list,
    effective_status,
    format_timestamp,
    is_current_knowledge,
    parse_actor,
    parse_timestamp,
    sources,
    staleness,
    tags,
    trust_tier,
)

UTC = dt.UTC


def test_timestamps():
    assert parse_timestamp('2026-06-30') == dt.datetime(2026, 6, 30, tzinfo=UTC)
    assert parse_timestamp('2026-06-30T14:00:00Z') == dt.datetime(2026, 6, 30, 14, tzinfo=UTC)
    assert parse_timestamp('2026-06-30T16:00:00+02:00') == dt.datetime(2026, 6, 30, 14, tzinfo=UTC)
    assert parse_timestamp('2026-06-30T14:00:00.5Z').microsecond == 500000
    assert parse_timestamp(dt.date(2026, 6, 30)) == dt.datetime(2026, 6, 30, tzinfo=UTC)
    for bad in ('2026-06-30T14:00:00', '30.06.2026', '2026-13-01', 'soon', 20260630):
        with pytest.raises(TimestampError):
            parse_timestamp(bad)


def test_format_timestamp_accepts_epoch_units():
    expected = '2026-06-30T14:00:00Z'
    seconds = int(dt.datetime(2026, 6, 30, 14, tzinfo=UTC).timestamp())
    for value in (seconds, seconds * 1000, seconds * 1_000_000_000):
        assert format_timestamp(value) == expected
    assert parse_timestamp(format_timestamp()) <= dt.datetime.now(UTC)


def test_actors():
    assert parse_actor('human:ahormati').is_human
    team = parse_actor('team:finance-fpa')
    assert team.scheme == 'team' and not team.is_human
    agent = parse_actor('reference_agent/gemini-2.5-pro')
    assert agent.is_agent and agent.producer == 'reference_agent' and agent.version == 'gemini-2.5-pro'
    ollama = parse_actor('open-webui-wiki/llama3.1:8b')
    assert ollama.is_agent and ollama.version == 'llama3.1:8b'
    assert parse_actor('someone').scheme is None
    assert agent_actor('open webui:wiki', 'llama3.1:8b') == 'open-webui-wiki/llama3.1:8b'
    assert parse_actor(agent_actor('x', 'gpt-4o/mini')).is_agent


def test_trust_tiers():
    gen = {'by': 'agent/v1', 'at': '2026-06-20T14:00:00Z'}
    assert trust_tier({}) == UNVERIFIED
    assert trust_tier({'generated': gen}) == UNVERIFIED
    assert trust_tier({'generated': gen, 'verified': {'by': 'human:a', 'at': '2026-06-25T09:00:00Z'}}) == HUMAN_REVIEWED
    assert trust_tier({'generated': gen, 'verified': [{'by': 'team:t', 'at': '2026-06-25'}]}) == MACHINE_CONFIRMED
    # The agent rewrote the concept after the human review: the review no longer counts.
    rewritten = {'generated': {'by': 'agent/v1', 'at': '2026-07-01T00:00:00Z'}}
    rewritten['verified'] = [{'by': 'human:a', 'at': '2026-06-25T09:00:00Z'}]
    assert trust_tier(rewritten) == UNVERIFIED
    # Same instant counts as current.
    assert trust_tier({'generated': gen, 'verified': {'by': 'human:a', 'at': gen['at']}}) == HUMAN_REVIEWED
    # Without generated, every valid event is current.
    assert trust_tier({'verified': [{'by': 'process:n', 'at': '2020-01-01'}]}) == MACHINE_CONFIRMED
    # Incomplete or unparseable events are ignored.
    assert (
        trust_tier({'verified': [{'by': 'human:a'}, {'at': '2026-01-01'}, {'by': 'human:b', 'at': 'x'}]}) == UNVERIFIED
    )
    # generated without a usable "at": nothing can be shown to be current.
    assert (
        trust_tier({'generated': {'by': 'agent/v1'}, 'verified': {'by': 'human:a', 'at': '2026-01-01'}}) == UNVERIFIED
    )


def test_legacy_timestamp_counts_as_generated_at_only_for_legacy_bundles():
    fm = {'timestamp': '2026-07-01T00:00:00Z', 'verified': {'by': 'human:a', 'at': '2026-06-01'}}
    assert trust_tier(fm, legacy=True) == UNVERIFIED
    assert trust_tier(fm) == HUMAN_REVIEWED


def test_staleness():
    now = dt.datetime(2026, 7, 1, tzinfo=UTC)
    assert staleness({}, now) is None
    assert staleness({'stale_after': ''}, now) is None
    assert staleness({'stale_after': '2026-12-31T00:00:00Z'}, now) == 'fresh'
    assert staleness({'stale_after': '2026-07-01'}, now) == 'stale'  # now >= stale_after
    assert staleness({'stale_after': '2026-06-15T00:00:00Z'}, now) == 'stale'
    assert staleness({'stale_after': 'next year'}, now) == 'malformed'


def test_status():
    assert effective_status({}) == 'stable'
    assert effective_status({'status': None}) == 'stable'
    assert is_current_knowledge({'status': 'draft'})
    assert not is_current_knowledge({'status': 'deprecated'})
    assert not is_current_knowledge({'status': 'archived'})
    assert effective_status({'status': 'archived'}) == 'archived'


def test_absent_and_single_values():
    assert as_list(None) == [] and as_list('') == [] and as_list([]) == []
    assert tags({'tags': 'sales, revenue'}) == ['sales, revenue']  # never split at commas
    assert tags({'tags': ['a', None, '', 'b']}) == ['a', 'b']
    assert sources({'sources': {'resource': 'https://a'}}) == [{'resource': 'https://a'}]
    assert sources({'sources': [{'id': 'x'}, {'resource': 'https://b'}]}) == [{'resource': 'https://b'}]
