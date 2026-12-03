import pytest
from open_webui.models.notes import Notes, NoteUpdateForm
from open_webui.models.tags import Tags
from open_webui.notes_graph.inline_tags import tags_in_note_data, tags_in_page_content, tags_in_text


def test_tags_in_text():
    text = (
        '# Überschrift\n#projekt und #Projekt/Alpha, #größe-2. Nicht: #1, #2024, C#, a#b, '
        'https://x.de/#anker, &#123;, [[Notiz#Seite]], ##doppelt, #_'
    )
    assert tags_in_text(text) == ['projekt', 'Projekt/Alpha', 'größe-2']


def test_code_is_skipped():
    md = 'Vor #echt\n```\n#nicht\n```\nund `#auch_nicht`'
    assert tags_in_page_content({'json': None, 'md': md}) == ['echt']
    doc = {
        'type': 'doc',
        'content': [
            {'type': 'paragraph', 'content': [{'type': 'text', 'text': 'Text #a'}]},
            {'type': 'paragraph', 'content': [{'type': 'text', 'text': '#b', 'marks': [{'type': 'code'}]}]},
            {'type': 'codeBlock', 'content': [{'type': 'text', 'text': '#c'}]},
        ],
    }
    assert tags_in_page_content({'json': doc, 'md': '#ignoriert'}) == ['a']


def test_tags_merge_case_insensitively_across_pages():
    data = {
        'pages': [
            {'id': 'main', 'content': {'md': '#Projekt'}},
            {'id': 'p2', 'content': {'md': '#projekt #neu'}},
        ]
    }
    assert tags_in_note_data(data) == {'projekt': 'Projekt', 'neu': 'neu'}


async def tag_ids(note_id):
    return sorted(tag.id for tag in await Tags.get_tags_by_resource('note', note_id))


async def write(note_id, md):
    await Notes.update_note_by_id(
        note_id, NoteUpdateForm(page_id='main', data={'content': {'json': None, 'html': '', 'md': md}})
    )


@pytest.mark.asyncio(loop_scope='session')
async def test_sync_adds_and_removes_only_its_own_tags(make_user, make_note):
    owner = await make_user('tagger')
    note = await make_note(owner, 'Getaggt', md='Über #Projekt und #idee.')
    assert await tag_ids(note.id) == ['idee', 'projekt']
    assert [tag.name for tag in await Tags.get_tags_by_resource('note', note.id)] == ['Projekt', 'idee']

    # Tags added by hand stay, even when the same #tag is written and removed again.
    await Tags.add_tag_to_resource('note', note.id, 'manuell', owner.id)
    await write(note.id, 'Nur noch #idee und #manuell.')
    assert await tag_ids(note.id) == ['idee', 'manuell']
    await write(note.id, 'Kein Tag mehr.')
    assert await tag_ids(note.id) == ['manuell']
