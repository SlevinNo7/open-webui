"""Open Knowledge Format (OKF) v0.3 support (fork:notes-graph).

A small, dependency-free (PyYAML only) implementation of the OKF specification:
https://github.com/GoogleCloudPlatform/knowledge-catalog/blob/main/okf/SPEC.md

The package knows nothing about the database or about notes. It reads and writes
frontmatter, resolves links and path fields, computes trust tiers and staleness,
renders ``index.md`` and ``log.md`` and validates whole bundles. The wiki feature
(``notes_graph.wiki``) maps notes onto it.
"""

from open_webui.notes_graph.okf.bundle import Bundle, Concept, Edge, Issue
from open_webui.notes_graph.okf.frontmatter import Document, FrontmatterError, dump_value, load_yaml
from open_webui.notes_graph.okf.model import (
    HUMAN_REVIEWED,
    MACHINE_CONFIRMED,
    UNVERIFIED,
    Actor,
    TimestampError,
    agent_actor,
    format_timestamp,
    parse_actor,
    parse_timestamp,
    staleness,
    trust_tier,
)
from open_webui.notes_graph.okf.paths import Resolved, relative_link, resolve, slugify

OKF_VERSION = '0.3'

__all__ = [
    'OKF_VERSION',
    'Actor',
    'Bundle',
    'Concept',
    'Document',
    'Edge',
    'FrontmatterError',
    'HUMAN_REVIEWED',
    'Issue',
    'MACHINE_CONFIRMED',
    'Resolved',
    'TimestampError',
    'UNVERIFIED',
    'agent_actor',
    'dump_value',
    'format_timestamp',
    'load_yaml',
    'parse_actor',
    'parse_timestamp',
    'relative_link',
    'resolve',
    'slugify',
    'staleness',
    'trust_tier',
]
