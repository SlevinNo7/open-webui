"""Whole bundles: classification, graph, trust table of Appendix A, validation (fork:notes-graph)."""

import datetime as dt

from open_webui.notes_graph.okf import Bundle, model
from open_webui.notes_graph.okf.tests.spec_examples import FINANCE_BUNDLE, ORDERS, PLAYBOOK


def codes(issues, severity=None):
    return {(i.path, i.code) for i in issues if severity is None or i.severity == severity}


def test_appendix_a_bundle_is_conformant():
    bundle = Bundle.from_files(FINANCE_BUNDLE)
    assert set(bundle.concepts) == {
        'metrics/income-statement.md',
        'computations/revenue.md',
        'computations/profit.md',
    }
    assert bundle.indexes == ['index.md'] and bundle.logs == ['log.md']
    assert sorted(bundle.other_markdown) == ['references/skills/run-dbt.md', 'references/skills/run-on-bq.md']
    assert bundle.okf_version == '0.3' and not bundle.legacy
    assert bundle.metadata['license'] == 'CC-BY-4.0'
    issues = bundle.validate()
    assert bundle.is_conformant(issues), [i for i in issues if i.severity == 'error']
    assert ('references/skills/run-on-bq.md', 'not-a-concept') in codes(issues, 'warning')


def test_appendix_a_trust_table():
    """The table at the end of Appendix A, read between 2026-06-15 and 2026-12-31."""
    bundle = Bundle.from_files(FINANCE_BUNDLE)
    now = dt.datetime(2026, 7, 1, tzinfo=dt.UTC)
    result = {
        c.id: (model.trust_tier(c.frontmatter), model.staleness(c.frontmatter, now)) for c in bundle.concepts.values()
    }
    assert result == {
        'metrics/income-statement': ('human-reviewed', 'fresh'),
        'computations/revenue': ('human-reviewed', 'fresh'),
        'computations/profit': ('machine-confirmed', 'stale'),
    }


def test_graph_edges_from_links_and_path_fields():
    files = dict(FINANCE_BUNDLE)
    files['metrics/old.md'] = (
        '---\ntype: Metric\nstatus: deprecated\nsuperseded_by: /metrics/income-statement.md\n---\n'
    )
    edges = {(e.source, e.target, e.kind) for e in Bundle.from_files(files).edges()}
    assert ('metrics/income-statement.md', 'computations/revenue.md', 'link') in edges
    assert ('metrics/income-statement.md', 'computations/profit.md', 'link') in edges
    assert ('metrics/old.md', 'metrics/income-statement.md', 'superseded_by') in edges
    # executor.resource points at a non-concept .md: valid, but no edge
    assert not any(t.startswith('references/') for _, t, _ in edges)


def test_section_one_examples_with_broken_links_stay_conformant():
    bundle = Bundle.from_files({'tables/orders.md': ORDERS, 'playbooks/freshness-alert.md': PLAYBOOK})
    issues = bundle.validate()
    assert bundle.is_conformant(issues)
    assert ('tables/orders.md', 'broken-link') in codes(issues, 'info')  # customers.md is not written yet
    edges = {(e.source, e.target) for e in bundle.edges()}
    assert edges == {('playbooks/freshness-alert.md', 'tables/orders.md')}
    assert bundle.legacy  # no index.md, so no declared version


def test_conformance_errors():
    files = {
        'index.md': '---\nokf_version: "0.3"\n---\n',
        'sub/index.md': '---\ntitle: not allowed\n---\n* [a](a.md)\n',
        'log.md': '---\ntitle: x\n---\n# Log\n',
        'sub/log.md': '# Log\n\n## May 22\n* x\n',
        'bad.md': '---\n- a list\n---\n',
        'binary.md': b'\xff\xfe',
    }
    issues = Bundle.from_files(files).validate()
    assert codes(issues, 'error') == {
        ('sub/index.md', 'index-frontmatter'),
        ('log.md', 'log-frontmatter'),
        ('sub/log.md', 'log-date'),
        ('bad.md', 'frontmatter-invalid'),
        ('binary.md', 'not-utf8'),
    }
    assert not Bundle.from_files(files).is_conformant()


def test_warnings_do_not_break_conformance():
    files = {
        'a.md': (
            '---\n'
            'type: Note\n'
            'status: archived\n'
            'superseded_by: b.md\n'
            'stale_after: someday\n'
            'sources:\n  - id: s1\n  - resource: https://x\n    last_modified: yesterday\n'
            'verified: [{ by: "human:a" }]\n'
            'resource: ../../etc/passwd\n'
            '---\nText[^s2]\n'
        ),
    }
    bundle = Bundle.from_files(files)
    issues = bundle.validate()
    assert bundle.is_conformant(issues)
    assert {c for _, c in codes(issues, 'warning')} >= {
        'unknown-status',
        'superseded-not-deprecated',
        'stale-after-malformed',
        'source-without-resource',
        'timestamp-malformed',
        'verified-incomplete',
        'path-outside-bundle',
    }
    assert ('a.md', 'footnote-without-source') not in codes(issues)  # no source has an id


def test_hidden_files_and_assets():
    bundle = Bundle.from_files(
        {
            '.obsidian/workspace.md': '---\ntype: X\n---\n',
            'img/chart.png': b'\x89PNG',
            'a/.hidden.md': 'x',
            'AGENTS.md': '# Agents\n',
        }
    )
    assert bundle.concepts == {}
    assert sorted(bundle.ignored) == ['.obsidian/workspace.md', 'a/.hidden.md']
    assert bundle.assets == ['img/chart.png']
    assert bundle.other_markdown == ['AGENTS.md']


def test_v02_path_field_fallback_from_root():
    files = {
        'index.md': '---\nokf_version: "0.2"\n---\n',
        'metrics/old.md': '---\ntype: Metric\nstatus: deprecated\nsuperseded_by: metrics/new.md\n---\n',
        'metrics/new.md': '---\ntype: Metric\n---\n',
    }
    bundle = Bundle.from_files(files)
    assert bundle.legacy
    edges = {(e.source, e.target, e.kind) for e in bundle.edges()}
    assert ('metrics/old.md', 'metrics/new.md', 'superseded_by') in edges
    files['index.md'] = '---\nokf_version: "0.3"\n---\n'
    assert not Bundle.from_files(files).edges()  # v0.3: resolves to metrics/metrics/new.md
