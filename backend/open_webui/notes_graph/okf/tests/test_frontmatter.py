"""Frontmatter: YAML 1.2 core schema, small diffs, unknown keys kept (fork:notes-graph)."""

from open_webui.notes_graph.okf.frontmatter import Document, dump_value, load_yaml, split
from open_webui.notes_graph.okf.tests.spec_examples import INCOME_STATEMENT, ORDERS, REVENUE


def test_core_schema_keeps_yaml11_words_as_strings():
    data = load_yaml('a: no\nb: yes\nc: on\nd: 2026-06-30\ne: 017\nf: 0o17\ng: true\nh: ~\ni: 1.5\nj: 0x1F\n').data
    assert data == {
        'a': 'no',
        'b': 'yes',
        'c': 'on',
        'd': '2026-06-30',
        'e': 17,
        'f': 15,
        'g': True,
        'h': None,
        'i': 1.5,
        'j': 31,
    }


def test_split_requires_exact_first_line():
    assert split('---\ntype: A\n---\nbody') == ('type: A\n', 'body', False)
    assert split('--- \ntype: A\n---\n')[0] is None
    assert split('# Title\n---\na: b\n---\n')[0] is None
    assert split('---\r\ntype: A\r\n---\r\nbody') == ('type: A\r\n', 'body', False)
    assert split('﻿---\ntype: A\n---\n')[0] == 'type: A\n'
    assert split('---\ntype: A\n') == (None, '---\ntype: A\n', True)


def test_parse_spec_example():
    doc = Document.parse(ORDERS)
    assert doc.error is None
    assert doc.data['type'] == 'BigQuery Table'
    assert doc.data['tags'] == ['sales', 'orders', 'revenue']
    assert doc.data['generated'] == {'by': 'reference_agent/gemini-2.5-pro', 'at': '2026-05-28T14:30:00Z'}
    assert doc.body.startswith('\n# Schema')


def test_unchanged_document_round_trips_byte_for_byte():
    for text in (ORDERS, INCOME_STATEMENT, REVENUE):
        assert Document.parse(text).dumps() == text


def test_changing_one_key_leaves_the_others_untouched():
    text = (
        '---\n'
        'type: Metric   # the kind\n'
        'x-acme-owner: { team: "finance", since: 2026-01-01 }\n'
        'tags:\n'
        '- a\n'
        '- b\n'
        '# a comment about status\n'
        'status: draft\n'
        '---\n'
        'Body\n'
    )
    doc = Document.parse(text)
    doc.set('status', 'stable')
    assert doc.dumps() == text.replace('status: draft', 'status: stable')


def test_add_and_delete_keys():
    doc = Document.parse('---\ntype: Metric\nstatus: draft\ntitle: T\n---\nBody\n')
    doc.delete('status')
    doc.set('verified', {'by': 'human:ana', 'at': '2026-06-25T09:00:00Z'})
    doc.update({'title': None})
    assert doc.dumps() == '---\ntype: Metric\nverified: { by: "human:ana", at: "2026-06-25T09:00:00Z" }\n---\nBody\n'


def test_unknown_and_extension_keys_survive_edits():
    text = '---\ntype: A\nx-openwebui-id: abc\nfoo:\n  bar: [1, 2]\n---\n'
    doc = Document.parse(text)
    doc.set('description', 'New')
    again = Document.parse(doc.dumps())
    assert again.data['x-openwebui-id'] == 'abc'
    assert again.data['foo'] == {'bar': [1, 2]}
    assert again.data['description'] == 'New'


def test_dump_quotes_values_that_look_like_other_types():
    assert dump_value('okf_version', '0.3') == 'okf_version: "0.3"\n'
    assert dump_value('stale_after', '2026-12-31T00:00:00Z') == 'stale_after: "2026-12-31T00:00:00Z"\n'
    assert dump_value('flag', 'no') == 'flag: "no"\n'
    assert dump_value('n', '017') == 'n: "017"\n'
    assert dump_value('status', 'draft') == 'status: draft\n'
    assert dump_value('tags', ['a', 'true']) == 'tags: [a, "true"]\n'


def test_dump_uses_flow_style_for_small_mappings_and_block_style_for_sources():
    assert dump_value('generated', {'by': 'agent/v1', 'at': '2026-06-20T14:00:00Z'}) == (
        'generated: { by: agent/v1, at: "2026-06-20T14:00:00Z" }\n'
    )
    text = dump_value('sources', [{'id': 's1', 'resource': 'https://example.com/a', 'usage_count': 5}])
    assert text == 'sources:\n- id: s1\n  resource: https://example.com/a\n  usage_count: 5\n'
    assert load_yaml(text).data['sources'][0]['usage_count'] == 5


def test_dumped_values_read_back_identically():
    values = {
        'title': 'Größe: "Umsatz" & Marge',
        'description': 'Line with # hash and: colon',
        'tags': ['ä', 'yes', '1', 'null', ''],
        'verified': [{'by': 'human:ana', 'at': '2026-06-25T09:00:00Z'}, {'by': 'process:x', 'at': '2026-06-26'}],
        'nested': {'a': {'b': [1, {'c': None}]}},
    }
    doc = Document(dict(values), 'Body\n')
    assert Document.parse(doc.dumps()).data == values


def test_duplicate_keys_and_custom_tags_are_reported_not_fatal():
    doc = Document.parse('---\ntype: A\ntype: B\nx: !custom value\n---\n')
    assert doc.error is None
    assert doc.duplicate_keys == ['type']
    assert doc.custom_tags == ['!custom']
    assert doc.data['x'] == 'value'


def test_frontmatter_that_is_not_a_mapping_is_an_error():
    for text in ('---\n- a\n- b\n---\nbody', '---\njust text\n---\n', '---\na: [unclosed\n---\n'):
        doc = Document.parse(text)
        assert doc.error
        assert doc.data == {}


def test_empty_frontmatter_is_an_empty_mapping():
    doc = Document.parse('---\n---\nbody')
    assert doc.error is None and doc.data == {} and doc.has_frontmatter


def test_document_without_frontmatter_is_returned_unchanged():
    doc = Document.parse('# README\n\nText\n')
    assert not doc.has_frontmatter
    assert doc.dumps() == '# README\n\nText\n'
    doc.set('type', 'Reference')
    assert doc.dumps() == '---\ntype: Reference\n---\n# README\n\nText\n'
