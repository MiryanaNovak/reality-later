"""A chat's ⋮ › Change persona (chat_page.py, ConversationStore.change_persona): you, as another persona in the chat
from now on, chosen as a new chat's is. What's written stays as it is; a greeting that's still the only message is
written again for the new persona, but not a version of it you edited."""
import asyncio

from nicegui.testing import user_simulation
from test_memory import make_chat, send, settled

from rpapp.characters import CharacterStore, new_character
from rpapp.conversations import ConversationStore
from rpapp.folders import FolderStore
from rpapp.personas import PersonaStore, new_persona
from rpapp.ui.app import build_root


def cast(tmp_path):
    """Seraphina, whose greetings name you and use your pronouns; Mira (she/her) and Kai (he/him)."""
    characters, personas = CharacterStore(tmp_path), PersonaStore(tmp_path)
    seraphina = new_character('Seraphina')
    seraphina.first_messages = ['*Seraphina kneels beside {{user}}.* {{Sub}} is hurt.', 'Welcome, {{user}}.']
    mira, kai = new_persona('Mira'), new_persona('Kai')
    mira.pronouns, kai.pronouns = 'she/her', 'he/him'
    characters.save(seraphina)
    for persona in (mira, kai):
        personas.save(persona)
    return ConversationStore(tmp_path), seraphina, mira, kai


# --- the store ------------------------------------------------------------------------------------------------

def test_the_greeting_written_again_while_it_is_alone(tmp_path):
    store, seraphina, mira, kai = cast(tmp_path)
    chat = store.start(seraphina, mira)
    assert chat.messages[0].content == '*Seraphina kneels beside Mira.* She is hurt.'

    changed = store.change_persona(chat.id, kai, character=seraphina, was=mira)
    greeting = store.load(chat.id).messages[0]
    assert changed.persona.id == kai.id and store.load(chat.id).persona.title == 'Kai'
    assert greeting.content == '*Seraphina kneels beside Kai.* He is hurt.'
    assert greeting.alternatives == ['*Seraphina kneels beside Kai.* He is hurt.', 'Welcome, Kai.']

    # The second greeting chosen, and the first one edited: the edit is kept, the one shown follows
    chat = store.load(chat.id)
    chat.choose_greeting(1)
    chat.messages[0].alternatives[0] = 'Seraphina waits for Kai, who has a cold.'
    store.save(chat)
    store.change_persona(chat.id, mira, character=seraphina, was=kai)
    greeting = store.load(chat.id).messages[0]
    assert (greeting.content, greeting.alternative) == ('Welcome, Mira.', 1)
    assert greeting.alternatives == ['Seraphina waits for Kai, who has a cold.', 'Welcome, Mira.']


def test_what_is_written_stays(tmp_path):
    store, seraphina, mira, kai = cast(tmp_path)
    chat = store.start(seraphina, mira)
    chat.add('user', 'Mira sits up.')
    store.save(chat)
    before = [m.model_dump() for m in store.load(chat.id).messages]

    store.change_persona(chat.id, kai, character=seraphina, was=mira)
    after = store.load(chat.id)
    assert after.persona.id == kai.id and [m.model_dump() for m in after.messages] == before
    assert after.updated_at == chat.updated_at  # (it keeps its place among the recent chats)


def test_from_a_deleted_persona(tmp_path):
    """The persona it had was deleted: its title, as the chat remembers it, stands for its name (no pronouns)."""
    store, seraphina, _, kai = cast(tmp_path)
    ghost = new_persona('Ghost')
    chat = store.start(seraphina, ghost)
    assert chat.messages[0].content == '*Seraphina kneels beside Ghost.* They is hurt.'  # (they/them)
    store.change_persona(chat.id, kai, character=seraphina, was=None)
    assert store.load(chat.id).messages[0].content == '*Seraphina kneels beside Kai.* He is hurt.'

    # Without its character (deleted too): the greeting stays as it is
    store.change_persona(chat.id, ghost, character=None, was=kai)
    assert store.load(chat.id).messages[0].content == '*Seraphina kneels beside Kai.* He is hurt.'


# --- the chat page ---------------------------------------------------------------------------------------------

async def test_from_the_chat_menu(tmp_path):
    store, seraphina, mira, kai = cast(tmp_path)
    folders = FolderStore(tmp_path, 'personas', exists=PersonaStore(tmp_path).exists)
    folders.put(kai.id, folders.create('Fantasy').id)
    chat = store.start(seraphina, mira)

    async with user_simulation(build_root(tmp_path)) as user:
        await user.open(f'/conversations/{chat.id}')
        await user.should_see('Seraphina, with you as Mira')
        with user.scope(marker='app-bar'):
            user.find(marker='menu-change-persona').click()
        await user.should_see(marker='persona-picker')
        with user.scope(marker='persona-picker'):
            await user.should_see('Change persona')
            assert not user.find(marker=f'picker-folder-{folders.list()[0].id}').elements.pop().value  # (folded)
            await user.should_not_see(marker='persona-picker-note')  # (the greeting alone: written again)
            with user.scope(marker=f'link-{mira.id}'):
                await user.should_see(marker='current')  # the one it has
            await user.should_not_see(marker=f'link-{kai.id}')  # (in its folder, folded: built as it's opened)
            user.find(marker=f'picker-folder-{folders.list()[0].id}').elements.pop().set_value(True)
            user.find(marker=f'link-{kai.id}').click()
        await user.should_see('Seraphina, with you as Kai')
        await user.should_see('Seraphina kneels beside Kai.')
        assert user.find(marker='chat-input').elements.pop().props['placeholder'] == 'Write as Kai…'
        assert store.load(chat.id).persona.id == kai.id

        # Once the chat goes on: what's written stays, the dialog says so; Cancel changes nothing
        chat = store.load(chat.id)
        chat.add('user', 'Kai sits up.')
        store.save(chat)
        await user.open(f'/conversations/{chat.id}')
        with user.scope(marker='app-bar'):
            user.find(marker='menu-change-persona').click()
        await user.should_see(marker='persona-picker-note')
        await user.should_see('What\'s already written stays as it is, with Kai in it.')
        with user.scope(marker='persona-picker'):
            assert user.find(marker=f'picker-folder-{folders.list()[0].id}').elements.pop().value  # (holds Kai)
            user.find(content='Cancel').click()
        await user.should_not_see(marker='persona-picker')
        assert store.load(chat.id).persona.id == kai.id

        with user.scope(marker='app-bar'):
            user.find(marker='menu-change-persona').click()
        await user.should_see(marker='persona-picker')
        with user.scope(marker='persona-picker'):
            user.find(marker=f'link-{mira.id}').click()
        await user.should_see('Seraphina, with you as Mira')
        await user.should_see('Kai sits up.')
        assert [m.content for m in store.load(chat.id).messages][0] == '*Seraphina kneels beside Kai.* He is hurt.'


async def test_not_while_a_reply_is_written(tmp_path, fake_model):
    conversations, chat = make_chat(tmp_path)
    kai = new_persona('Kai')
    PersonaStore(tmp_path).save(kai)
    fake_model.gate = asyncio.Event()  # the reply waits
    async with user_simulation(build_root(tmp_path)) as user:
        await user.open(f'/conversations/{chat.id}')
        user.find(marker='chat-input').type('Hello')
        user.find(marker='send').click()
        await user.should_see('Replying')
        with user.scope(marker='app-bar'):
            user.find(marker='menu-change-persona').click()
        await user.should_see('Wait for the reply, or stop it first.')
        await user.should_not_see(marker='persona-picker')
        fake_model.gate.set()
        await settled(user)
        assert conversations.load(chat.id).persona.title == 'Mira'


async def test_changed_elsewhere_isnt_undone(tmp_path, fake_model):
    """Changed on another device while the chat is open here: this page's next save keeps it."""
    conversations, chat = make_chat(tmp_path)
    kai = new_persona('Kai')
    PersonaStore(tmp_path).save(kai)
    async with user_simulation(build_root(tmp_path)) as user:
        await user.open(f'/conversations/{chat.id}')
        conversations.change_persona(chat.id, kai, character=None, was=None)
        await send(user, 'Hello?')
        assert conversations.load(chat.id).persona.id == kai.id


async def test_without_personas(tmp_path):
    """Its persona deleted, and no other: the dialog offers to create one."""
    store, seraphina, mira, kai = cast(tmp_path)
    chat = store.start(seraphina, mira)
    personas = PersonaStore(tmp_path)
    for persona in (mira, kai):
        personas.delete(persona.id)
    async with user_simulation(build_root(tmp_path)) as user:
        await user.open(f'/conversations/{chat.id}')
        with user.scope(marker='app-bar'):
            user.find(marker='menu-change-persona').click()
        await user.should_see('You need a persona first')
        with user.scope(marker='persona-picker'):
            user.find(content='Create a persona').click()
        await user.should_see('No personas yet')
