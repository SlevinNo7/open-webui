"""Link resolution, file names, link scanning, index.md and log.md (fork:notes-graph)."""

import datetime as dt

from open_webui.notes_graph.okf.markdown import (
    IndexEntry,
    IndexSection,
    LogDay,
    LogEntry,
    footnote_labels,
    legacy_citations,
    links,
    parse_log,
    render_index,
    render_log,
)
from open_webui.notes_graph.okf.paths import concept_id, is_hidden, is_reserved, relative_link, resolve, slugify
from open_webui.notes_graph.okf.tests.spec_examples import LOG, ROOT_INDEX


def test_resolve_forms():
    r = resolve('../tables/orders.md', 'playbooks/freshness-alert.md')
    assert (r.kind, r.path) == ('bundle', 'tables/orders.md')
    r = resolve('/metrics/gross-margin.md', 'deep/a/b.md')
    assert (r.kind, r.path) == ('bundle', 'metrics/gross-margin.md')
    assert resolve('./other.md', 'x/y.md').path == 'x/other.md'
    assert resolve('https://example.com/dash', 'a.md').kind == 'url'
    assert resolve('mailto:a@b.c', 'a.md').kind == 'url'
    assert resolve('all queries in BigQuery project X', 'a.md').kind == 'descriptor'
    assert resolve('../../outside.md', 'a/b.md').kind == 'external'
    assert resolve('', 'a.md').kind == 'empty'


def test_resolve_details():
    r = resolve('my%20concept.md#Schema', 'dir/a.md')
    assert (r.path, r.fragment) == ('dir/my concept.md', 'Schema')
    assert resolve('#Steps', 'dir/a.md').path == 'dir/a.md'
    assert resolve('subdir/', 'index.md').is_dir
    assert resolve('<b.md>', 'a.md').path == 'b.md'
    # Paths are case-sensitive.
    assert resolve('Orders.md', 'a.md').path == 'Orders.md'
    # v0.2 fallback: resolve from the root on request.
    assert resolve('references/x.md', 'deep/a.md', from_root=True).path == 'references/x.md'


def test_relative_link_round_trips_through_resolve():
    for src, dst in [
        ('a.md', 'b.md'),
        ('playbooks/x.md', 'tables/orders.md'),
        ('a/b/c.md', 'a/d.md'),
        ('x.md', 'Größe und (Klammern).md'),
    ]:
        link = relative_link(src, dst)
        assert ' ' not in link and '(' not in link
        assert resolve(link, src).path == dst
    assert relative_link('a.md', 'b c.md', 'Mein Abschnitt') == 'b%20c.md#Mein%20Abschnitt'


def test_slugify():
    assert slugify('Größe & Übermaß') == 'groesse-uebermass'
    assert slugify('Customer Orders (2026)') == 'customer-orders-2026'
    assert slugify('index') == 'index-1'
    assert slugify('Log') == 'log-1'
    assert slugify('') == 'concept'
    assert slugify('日本語のメモ') == '日本語のメモ'
    assert len(slugify('x' * 500)) <= 80


def test_file_classes():
    assert concept_id('/tables/orders.md') == 'tables/orders'
    assert is_reserved('a/index.md') and is_reserved('log.md') and not is_reserved('catalog.md')
    assert is_hidden('.git/config') and is_hidden('a/.obsidian/x.md') and not is_hidden('a/b.md')


def test_links_skip_images_code_and_wikilinks():
    body = (
        'See [orders](../tables/orders.md "Orders") and ![chart](img/c.png).\n'
        'Inline `[not](a.md)` and [[Wiki Link]] are no links.\n'
        '```\n[also not](b.md)\n```\n'
        'Nested [a [b] c](<my file.md>) and [ref][r] and [collapsed][].\n'
        '\n[r]: /refs/x.md\n[collapsed]: c.md\n'
        'Footnote[^src-1] and escaped \\[x](y.md).\n'
        '[^src-1]: Source one\n'
    )
    found = [(link.text, link.target, link.reference) for link in links(body)]
    assert found == [
        ('orders', '../tables/orders.md', False),
        ('a [b] c', 'my file.md', False),
        ('ref', '/refs/x.md', True),
        ('collapsed', 'c.md', True),
    ]
    assert footnote_labels(body) == ['src-1']


def test_legacy_citations():
    body = '# Body\n\nText\n\n# Citations\n\n* [Policy](https://wiki/p)\n* [Dash](https://bi/d)\n\n# Other\n[x](y.md)\n'
    assert legacy_citations(body) == [
        {'resource': 'https://wiki/p', 'title': 'Policy'},
        {'resource': 'https://bi/d', 'title': 'Dash'},
    ]


def test_log_parse_and_render():
    days, problems = parse_log(LOG)
    assert problems == []
    assert [d.date for d in days] == [dt.date(2026, 5, 22), dt.date(2026, 5, 15)]
    assert days[0].entries[1].kind == 'Creation'
    assert render_log(days, title='Directory Update Log') == LOG
    out = render_log(
        [LogDay(dt.date(2026, 1, 1), [LogEntry('a')]), LogDay(dt.date(2026, 2, 1), [LogEntry('b', 'Ingest')])]
    )
    assert out.index('## 2026-02-01') < out.index('## 2026-01-01')
    _, bad = parse_log('# Log\n\n## 22.05.2026\n* x\n')
    assert bad


def test_render_index_matches_the_spec_example():
    frontmatter = ROOT_INDEX.split('---\n')[1]
    sections = [
        IndexSection(
            'Metrics',
            [
                IndexEntry(
                    'Income statement (fiscal year)',
                    'metrics/income-statement.md',
                    'Headline income-statement figures for a fiscal year.',
                )
            ],
        ),
        IndexSection(
            'Computations',
            [
                IndexEntry(
                    'Revenue for fiscal year',
                    'computations/revenue.md',
                    "Recognized revenue for a fiscal year, per Finance's definition.",
                ),
                IndexEntry(
                    'Gross profit for fiscal year',
                    'computations/profit.md',
                    'Gross profit by segment for a fiscal year, per the cost-allocation standard.',
                ),
            ],
        ),
        IndexSection('Empty'),
    ]
    assert render_index(sections, frontmatter) == ROOT_INDEX
    assert render_index([IndexSection('A', [IndexEntry('T [x]', 'a.md')])]) == '# A\n\n* [T \\[x\\]](a.md)\n'
