from open_webui.notes_graph.parser import (
    links_in_markdown,
    links_in_note_data,
    links_in_page_content,
    normalize_title,
)


def doc(*paragraphs):
    return {'type': 'doc', 'content': [{'type': 'paragraph', 'content': list(p)} for p in paragraphs]}


def text(value, *marks):
    node = {'type': 'text', 'text': value}
    if marks:
        node['marks'] = [{'type': mark} for mark in marks]
    return node


def wikilink(**attrs):
    return {'type': 'wikiLink', 'attrs': attrs}


def test_normalize_title():
    assert normalize_title('  Projekt   Alpha ') == 'projekt alpha'
    assert normalize_title('STRASSE') == normalize_title('Straße')
    # NFD and NFC spellings of an umlaut match.
    assert normalize_title('München') == normalize_title('München')


def test_markdown_variants():
    links = links_in_markdown('Siehe [[Alpha]], [[Beta#Ziele]], [[Gamma|das G]] und [[Delta#Plan|Plan D]].')
    assert [(link.target_title, link.target_page_title, link.alias) for link in links] == [
        ('Alpha', None, None),
        ('Beta', 'Ziele', None),
        ('Gamma', None, 'das G'),
        ('Delta', 'Plan', 'Plan D'),
    ]


def test_markdown_ignores_code_and_broken_links():
    md = '\n'.join(
        [
            'Echt: [[Alpha]]',
            '`[[Inline]]` ist Code',
            '```',
            '[[Block]]',
            '```',
            '[[]] und [[ ]] und [[Offen',
            '[[Zeilen',
            'umbruch]]',
        ]
    )
    assert [link.target_title for link in links_in_markdown(md)] == ['Alpha']


def test_json_wikilink_nodes_carry_ids():
    content = {
        'json': doc(
            [
                text('Vorher '),
                wikilink(noteId='n-1', pageId='p-2', title='Alpha', pageTitle='Ziele', alias='A'),
            ]
        )
    }
    [link] = links_in_page_content(content)
    assert link.target_note_id == 'n-1'
    assert link.target_page_id == 'p-2'
    assert link.target_title == 'Alpha'
    assert link.target_key == 'alpha'
    assert link.alias == 'A'


def test_json_text_links_and_code_are_handled():
    content = {
        'json': {
            'type': 'doc',
            'content': [
                {'type': 'paragraph', 'content': [text('getippt [[Beta]]'), text('[[NurCode]]', 'code')]},
                {'type': 'codeBlock', 'content': [text('[[ImBlock]]')]},
            ],
        },
        # Markdown is ignored when JSON exists.
        'md': '[[AusMarkdown]]',
    }
    assert [link.target_title for link in links_in_page_content(content)] == ['Beta']


def test_markdown_used_without_json():
    assert [link.target_title for link in links_in_page_content({'json': None, 'md': '[[Alpha]]'})] == ['Alpha']


def test_duplicates_are_merged_and_counted():
    content = {
        'json': doc(
            [wikilink(title='Alpha'), text(' und [[alpha]] '), wikilink(noteId='n-1', title='Alpha')],
            [text('[[Alpha#Ziele]]')],
        )
    }
    links = links_in_page_content(content)
    by_id = {(link.target_note_id, link.target_page_title): link for link in links}
    # Title-only links merge with each other; the id-carrying link is its own target.
    assert by_id[(None, None)].occurrences == 2
    assert by_id[('n-1', None)].occurrences == 1
    assert by_id[(None, 'Ziele')].occurrences == 1


def test_links_per_page():
    data = {
        'pages': [
            {'id': 'main', 'content': {'json': None, 'md': '[[Alpha]]'}},
            {'id': 'p2', 'content': {'json': None, 'md': 'keine Links'}},
            {'id': 'p3', 'content': {'json': doc([wikilink(title='Beta')])}},
        ]
    }
    result = links_in_note_data(data)
    assert set(result) == {'main', 'p3'}
    assert result['p3'][0].target_title == 'Beta'


def test_empty_and_malformed_input():
    assert links_in_page_content(None) == []
    assert links_in_page_content({'json': None, 'md': None}) == []
    assert links_in_note_data(None) == {}
    assert links_in_note_data({'pages': [None, {'content': {}}]}) == {}
