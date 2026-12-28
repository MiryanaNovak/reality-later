"""The Send button (chat_page.py): the field's text comes with the press; the button answers it at once in the
browser (a spinner, SEND_CLICK_JS), until the app has it (SENT_JS); a press right after a reply starts isn't a Stop
(SEND_GUARD)."""
import asyncio

import pytest
from nicegui.testing import user_simulation
from test_chat import save_cast, send, the

from rpapp.conversations import ConversationStore
from rpapp.ui import chat_page
from rpapp.ui.app import build_root


@pytest.fixture
async def setup(tmp_path, fake_model, monkeypatch):
    ran: list[str] = []  # (the JavaScript the page runs)
    js = chat_page.ChatPage._js

    def recorded(self, code: str) -> None:
        ran.append(code)
        js(self, code)

    monkeypatch.setattr(chat_page.ChatPage, '_js', recorded)
    character, persona = save_cast(tmp_path, '*{{char}} kneels beside {{user}}.*')
    conversations = ConversationStore(tmp_path)
    conversation = conversations.start(character, persona)
    async with user_simulation(build_root(tmp_path)) as user:
        await user.open(f'/conversations/{conversation.id}')
        yield user, conversations, conversation, ran


def answered(ran: list[str]) -> bool:
    """The press reached the app: the button's spinner told to go."""
    return any('removeAttribute("data-sending")' in code for code in ran)


async def test_the_text_comes_with_the_press(setup):
    """What the field shows as it's pressed: sent, even if its latest change hadn't reached the app."""
    user, store, conversation, ran = setup
    user.find(marker='send').trigger('click', 'Where am I?')  # (the field's text, from the browser)
    await user.should_see('Rest now.')
    assert [m.content for m in store.load(conversation.id).messages][1:] == ['Where am I?',
                                                                             '*Seraphina smiles.* Rest now.']
    assert answered(ran) and the(user, 'chat-input').value == ''
    ran.clear()
    user.find(marker='send').trigger('click', '   ')  # (nothing written: the menu, and the spinner goes too)
    await user.should_see(marker='continue-scene')
    assert answered(ran)


async def test_a_press_right_after_isnt_a_stop(setup, fake_model, monkeypatch):
    """Pressed again right after (the keyboard closing, nothing seen yet): it doesn't stop the reply. Later: Stop."""
    user, _, _, _ = setup
    monkeypatch.setattr(chat_page, 'SEND_GUARD', 0.4)
    fake_model.gate = asyncio.Event()
    await send(user, 'Where am I?', wait=False)
    await user.should_see(marker='replying')
    assert the(user, 'send').props.get('data-busy')  # (for the browser: a press now is a Stop)
    user.find(marker='send').click()  # (at once: doesn't count)
    await asyncio.sleep(0.1)
    await user.should_not_see('You stopped the reply.')
    await asyncio.sleep(0.4)
    user.find(marker='send').click()  # (later: Stop)
    await user.should_see('You stopped the reply.')
    assert 'data-busy' not in the(user, 'send').props


async def test_return_answers_too(setup):
    user, store, conversation, ran = setup
    user.find(marker='chat-input').trigger('keydown', 'Hello there.')  # (Return, with the field's text)
    await user.should_see('Rest now.')
    assert store.load(conversation.id).messages[1].content == 'Hello there.' and answered(ran)
