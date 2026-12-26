"""Pictures in greetings (descriptions.py): a card's are stored as the character's, shown in the chat's greeting,
and never sent to an AI model, nor anything of them (address, file name, alt text): not in the prompt, memories,
summaries, nor Reformat, which reworks the text between them and puts them back."""
import base64
import io
import json
import re
import shutil
import subprocess

from nicegui import ui
from nicegui.testing import user_simulation
from PIL import Image
from test_compaction import turn_on, written
from test_memory import LONG, TINY, make_chat, send, settled
from test_prompts import cast

from rpapp.cards import card_data, read_card, save_card
from rpapp.characters import CharacterStore, new_character
from rpapp.conversations import ChatMessage, Conversation, ProfileRef
from rpapp.descriptions import has_pictures, picture_pieces, pictures_in, with_inlined_pictures, without_pictures
from rpapp.lorebooks import lore_book_store
from rpapp.prompts import build_prompt
from rpapp.reformat import reformat, to_reformat
from rpapp.settings import Settings
from rpapp.ui.app import build_root
from rpapp.ui.widgets import MarkdownView


def png(color=(180, 90, 60), size=(40, 30)) -> bytes:
    out = io.BytesIO()
    Image.new('RGB', size, color).save(out, 'PNG')
    return out.getvalue()


def data_uri(content: bytes) -> str:
    return 'data:image/png;base64,' + base64.b64encode(content).decode()


# --- taken out of what a model gets ---------------------------------------------------------------------------

def test_without_pictures():
    text = ('*Fuyu walks.*\n\n![Fuyu in the rain](picture:3f9a2c81d0b4e5a7.webp)\n\n*She sits.* "Hi."\n\n'
            '<img src="picture:aa.webp" alt="Fuyu asleep">\n\n[![a link](picture:b.png)](https://example.com)\n\n'
            f'![rain](<{data_uri(b"x")}> "The rain") *The end.*')
    assert without_pictures(text) == '*Fuyu walks.*\n\n*She sits.* "Hi."\n\n*The end.*'
    for gone in ('picture:', 'Fuyu in the rain', 'Fuyu asleep', 'a link', 'example.com', 'data:', 'The rain'):
        assert gone not in without_pictures(text)
    assert without_pictures('Just text.') == 'Just text.'
    assert not has_pictures('Just text.') and has_pictures('<IMG src="x">')
    pieces = picture_pieces(text)
    assert ''.join(p for p, _ in pieces) == text
    assert [p for p, picture in pieces if picture][0] == '![Fuyu in the rain](picture:3f9a2c81d0b4e5a7.webp)'


# --- imported, exported -------------------------------------------------------------------------------------

def a_card(first: str, *alternates: str) -> bytes:
    return json.dumps({'spec': 'chara_card_v2', 'spec_version': '2.0', 'data': {
        'name': 'Fuyu', 'description': 'A silver fox demi-human.', 'first_mes': first,
        'alternate_greetings': list(alternates), 'creator_notes': 'Please adopt.'}}).encode()


def test_imported_as_files_and_exported_written_in(tmp_path):
    rain, night = png(), png((20, 30, 90))
    first = f'*Fuyu sits in the rain.*\n\n![Fuyu in the rain]({data_uri(rain)})\n\n*She looks up.*'
    card = read_card('fuyu.json', a_card(first, f'*Night falls.*\n\n<img src="{data_uri(night)}" alt="night">'))
    characters = CharacterStore(tmp_path)
    character = save_card(card, characters, lore_book_store(tmp_path)).character
    greeting, alternate = character.first_messages
    assert 'data:' not in greeting + alternate
    assert re.fullmatch(r'\*Fuyu sits in the rain\.\*\n\n!\[Fuyu in the rain\]\(picture:[0-9a-f]+\.webp\)\n\n'
                        r'\*She looks up\.\*', greeting)
    names = pictures_in(greeting) | pictures_in(alternate)
    assert len(names) == 2 and all(characters.images.path(n) is not None for n in names)
    assert names <= characters.get(character.id).pictures()  # (kept with the character)

    # Exported: written into the card again, as other apps have them.
    def read(name):
        path = characters.images.path(name)
        return path.read_bytes() if path else None
    data = card_data(character, pictures=lambda text: with_inlined_pictures(text, read))['data']
    assert data['first_mes'].count('data:image/webp;base64,') == 1 and 'picture:' not in data['first_mes']
    assert 'data:image/webp;base64,' in data['alternate_greetings'][0]
    assert 'picture:' in card_data(character)['data']['first_mes']  # (by their file's name, for fingerprints)


# --- never sent ---------------------------------------------------------------------------------------------

def test_the_prompt_has_none():
    character, persona = cast()
    character.first_messages = ['*Fuyu sits in the rain.*\n\n![Fuyu in the rain](picture:3f9a2c81d0b4e5a7.webp)\n\n'
                                '*She looks up.*', '![Only a picture](picture:aaaaaaaaaaaaaaaa.webp)']
    conversation = Conversation(character=ProfileRef(id=character.id, title='Fuyu'),
                                persona=ProfileRef(id=persona.id, title='Mira'),
                                messages=[ChatMessage(role='assistant', content=character.first_messages[0],
                                                      greeting=True)])
    conversation.add('user', 'Come with me.')
    prompt = build_prompt(conversation, character=character, persona=persona, settings=Settings())
    sent = '\n'.join(m.content for m in prompt.messages())
    assert '*Fuyu sits in the rain.*\n\n*She looks up.*' in sent
    assert 'picture:' not in sent and 'Fuyu in the rain' not in sent and '![' not in sent
    assert conversation.messages[0].content.count('picture:') == 1  # (the chat keeps it)

    conversation.messages[0].content = character.first_messages[1]  # (a greeting that's only a picture)
    prompt = build_prompt(conversation, character=character, persona=persona, settings=Settings())
    assert [p.kind for p in prompt.parts if p.kind in ('message', 'start')] == ['message']  # (yours only)
    assert 'Only a picture' not in '\n'.join(m.content for m in prompt.messages())


async def test_reformat_puts_them_back(fake_model):
    from conftest import FakeConnection
    text = ('Fuyu sits in the rain.\n\n![Fuyu in the rain](picture:3f9a2c81d0b4e5a7.webp)\n\n'
            'She looks up. "Hello?"')
    assert to_reformat([text, '![Only](picture:aaaaaaaaaaaaaaaa.webp)'], Settings()) == [0]
    fake_model.reformatted = {'Fuyu sits in the rain.': '*Fuyu sits in the rain.*',
                              'She looks up. "Hello?"': '*She looks up.* "Hello?"'}
    outcome = await reformat(text, 'first_messages', connection=FakeConnection(name='Fake'), rules='rules')
    sent = [call[1].content for call in fake_model.reformat_calls]
    assert sorted(sent) == ['Fuyu sits in the rain.', 'She looks up. "Hello?"']  # (each piece on its own)
    assert (outcome.status, outcome.text) == ('changed', '*Fuyu sits in the rain.*\n\n![Fuyu in the rain]('
                                              'picture:3f9a2c81d0b4e5a7.webp)\n\n*She looks up.* "Hello?"')


def pictured(tmp_path, **chat):
    """make_chat's, with a picture in the greeting (the character's and the chat's)."""
    conversations, conversation = make_chat(tmp_path, **chat)
    characters = CharacterStore(tmp_path)
    name = characters.images.add(png())
    character = characters.get(conversation.character.id)
    character.first_messages = [f'*Seraphina kneels beside {{{{user}}}}.*\n\n![The glade at dawn](picture:{name})']
    characters.save(character)
    conversation.messages[0].content = f'*Seraphina kneels beside Mira.*\n\n![The glade at dawn](picture:{name})'
    conversations.save(conversation)
    return conversations, conversation, characters, name


def no_picture_in(text: str) -> bool:
    return 'picture:' not in text and 'glade at dawn' not in text and '![' not in text


async def test_shown_in_the_chat_only_in_the_greeting(tmp_path, fake_model):
    conversations, conversation, characters, name = pictured(tmp_path)
    async with user_simulation(build_root(tmp_path)) as user:
        await user.open(f'/conversations/{conversation.id}')
        await user.should_see('Seraphina kneels beside Mira.')
        [greeting] = [e for e in user.client.layout.descendants() if isinstance(e, MarkdownView)
                      and 'Seraphina kneels' in str(e._props.get('innerHTML'))]
        assert f'<img src="/media/characters/{name}" alt="The glade at dawn"' in greeting._props['innerHTML']
        response = await user.http_client.get(f'/media/characters/{name}')
        assert response.status_code == 200

        await send(user, f'Look: ![mine](picture:{name})')  # (yours, or a reply: not shown as the character's)
        [mine] = [e for e in user.client.layout.descendants() if isinstance(e, MarkdownView)
                  and 'Look:' in str(e._props.get('innerHTML'))]
        assert f'/media/characters/{name}' not in mine._props['innerHTML']
        assert no_picture_in(fake_model.calls[-1][-1].content)  # (and the AI got neither)
        assert all(no_picture_in(m.content) for m in fake_model.calls[-1])

        characters.images.delete(name)  # (its file gone: not shown, rather than broken)
        await user.open(f'/conversations/{conversation.id}')
        [greeting] = [e for e in user.client.layout.descendants() if isinstance(e, MarkdownView)
                      and 'Seraphina kneels' in str(e._props.get('innerHTML'))]
        assert '<img' not in greeting._props['innerHTML']


async def test_memories_and_summaries_get_none(tmp_path, fake_model, monkeypatch):
    from rpapp import memory
    monkeypatch.setattr(memory, 'BATCH_MIN', 10)  # (small batches: read once the first ones leave the prompt)
    conversations, conversation, _, _ = pictured(tmp_path, context=TINY)
    turn_on(tmp_path, keep_full=2, batch=1)
    async with user_simulation(build_root(tmp_path)) as user:
        await user.open(f'/conversations/{conversation.id}')
        await send(user, 'Hello.')
        await written(conversations, conversation.id, 1)
        [summary_call] = fake_model.summary_calls[:1]
        assert summary_call[1].content.endswith('Narrator (day 1): *Seraphina kneels beside Mira.*')  # (the greeting's)
        user.find(marker='chat-input').type(LONG + 'Brann helped me cross.')
        user.find(marker='send').click()
        await settled(user)
        for _ in range(100):
            if fake_model.memory_calls:
                break
            await user.should_see('Seraphina', retries=1)
        [memory_call] = fake_model.memory_calls
        remembered = memory_call[1].content.split('# Messages to remember\n')[1]
        assert remembered.startswith('Narrator (day 1): *Seraphina kneels beside Mira.*')
    for call in [*fake_model.calls, *fake_model.summary_calls, *fake_model.memory_calls]:
        assert all(no_picture_in(m.content) for m in call)


async def test_conversations_keep_them(tmp_path, fake_model):
    conversations, conversation, characters, name = pictured(tmp_path)
    character = characters.get(conversation.character.id)
    character.first_messages = ['*Seraphina waits.*']  # (the greeting edited: the picture gone from it)
    characters.save(character)
    characters.elsewhere = conversations.pictures_used
    assert characters.sweep_pictures() == 0 and characters.images.path(name) is not None  # (the chat shows it)
    characters.delete(character.id)
    assert characters.images.path(name) is not None  # (the character gone too: still the chat's)
    conversations.delete(conversation.id)
    assert characters.sweep_pictures() == 1 and characters.images.path(name) is None  # (no chat shows it now)


# --- the character's page: Write and Preview ------------------------------------------------------------------

async def test_write_and_preview(tmp_path):
    characters = CharacterStore(tmp_path)
    name = characters.images.add(png())
    character = new_character('Fuyu')
    character.first_messages = [f'*Fuyu sits in the rain.*\n\n![Fuyu in the rain](picture:{name})',
                                '*She looks up.* "Hello?"', '']
    characters.save(character)

    def inside(user, marker, kind):
        return [e for e in user.client.layout.descendants() if isinstance(e, kind)
                and any(marker in a._markers for a in [e, *ancestors(e)])]

    async with user_simulation(build_root(tmp_path)) as user:
        await user.open(f'/characters/{character.id}/edit')
        await user.should_see('First messages')
        # With pictures: in Preview, as the chat shows it; without, in Write.
        [view] = inside(user, 'message-0', MarkdownView)
        assert view.visible and f'<img src="/media/characters/{name}" alt="Fuyu in the rain"' in view._props['innerHTML']
        [area] = inside(user, 'message-0', ui.textarea)
        assert not area.visible
        [area] = inside(user, 'message-1', ui.textarea)
        assert area.visible

        [mode] = inside(user, 'message-1', ui.toggle)
        mode.set_value('preview')
        [view] = inside(user, 'message-1', MarkdownView)
        assert view.visible and '<em>She looks up.</em>' in view._props['innerHTML'] and not area.visible
        assert 'dialogue' in view._props['innerHTML']  # (its dialogue marked, as in the chat)

        [mode] = inside(user, 'message-2', ui.toggle)
        mode.set_value('preview')
        with user.scope(marker='message-2'):
            await user.should_see('Nothing yet: write it in Write.')

        [mode] = inside(user, 'message-0', ui.toggle)
        mode.set_value('write')
        [area] = inside(user, 'message-0', ui.textarea)
        assert area.visible and area.value.endswith(f'(picture:{name})')  # (the text, as it is written)


def ancestors(element):
    found = []
    while (element := element.parent_slot.parent if element.parent_slot else None) is not None:
        found.append(element)
    return found


def test_lightbox():
    """A chat picture opens over the page (theme.HEAD's script, on every page): a click or Enter on one, but not
    on one inside a link; Escape, the close button or a click anywhere closes it."""
    from rpapp.ui.theme import HEAD
    assert '.chat-text img {' in HEAD and 'cursor: zoom-in' in HEAD and '.rp-lightbox {' in HEAD
    script = HEAD[HEAD.index('<script>') + len('<script>'):HEAD.index('</script>')]
    start = script.index("const PICTURES = '.chat-text img'")
    lightbox = script[start:]
    for piece in ("closest('a')", "'Escape'", "'Enter'", "aria-modal", "rp-lightbox-close", "'tabindex', '0'",
                  'document.body.style.overflow', 'shown.from'):
        assert piece in lightbox, piece
    node = shutil.which('node')
    if node:  # (the braces of an f-string, written right)
        checked = subprocess.run([node, '--check', '--input-type=commonjs'], input=script, encoding='utf-8',
                                 capture_output=True)
        assert checked.returncode == 0, checked.stderr
