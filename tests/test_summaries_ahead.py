"""Summaries written while the reply is (replies.py): as a reply that adds a message is asked for, those the prompt
will want once it's there, unless their connection and the reply's would wait on each other."""
import asyncio

from nicegui.testing import user_simulation
from test_compaction import turn_on, written
from test_memory import make_chat, settled

from rpapp import replies as replies_module
from rpapp.connections import (
    OpenAICompatibleConnection,
    OpenRouterConnection,
    wait_on_each_other,
)
from rpapp.local_models import LocalConnection
from rpapp.ui.app import build_root


def test_what_waits_on_what():
    local, other_local = LocalConnection(name='Qwen'), LocalConnection(name='Gemma')
    studio = OpenAICompatibleConnection(name='LM Studio', base_url='http://localhost:1234/v1')
    ollama = OpenAICompatibleConnection(name='Ollama', base_url='http://127.0.0.1:11434/v1/')
    lan = OpenAICompatibleConnection(name='Upstairs', base_url='http://192.168.1.20:8080/v1')
    lan_again = OpenAICompatibleConnection(name='Upstairs too', base_url='http://192.168.1.20:8080/v1/')
    service = OpenAICompatibleConnection(name='A service', base_url='https://api.example.com/v1')
    router, router_too = OpenRouterConnection(name='Big'), OpenRouterConnection(name='Cheap')
    assert wait_on_each_other(local, other_local) and wait_on_each_other(local, local)  # (this computer's)
    assert wait_on_each_other(local, studio) and wait_on_each_other(studio, ollama)
    assert wait_on_each_other(lan, lan_again)  # (one server of yours)
    assert not wait_on_each_other(lan, service) and not wait_on_each_other(local, lan)
    assert not wait_on_each_other(router, router_too) and not wait_on_each_other(router, local)


async def test_written_while_the_reply_is(tmp_path, fake_model):
    """Your message sent: the summary the prompt will want once the reply is there, written meanwhile (the reply's
    own prompt: as it was, in full). The reply fails: the summary waits until its exchange is old enough."""
    conversations, conversation = make_chat(tmp_path, context=4_000)
    turn_on(tmp_path, keep_full=2, batch=1)
    fake_model.summaries = ['Seraphina tends to Mira.']

    def story(call) -> bool:
        return any('The story so far' in m.content for m in call)

    async with user_simulation(build_root(tmp_path)) as user:
        await user.open(f'/conversations/{conversation.id}')
        fake_model.gate = asyncio.Event()  # (the reply: held, then it fails)
        fake_model.error = 'Down.'
        user.find(marker='chat-input').type('Hello.')
        user.find(marker='send').click()
        summaries = await written(conversations, conversation.id, 1)  # (while the reply is held)
        assert [s.text for s in summaries.items.values()] == ['Seraphina tends to Mira.']
        assert len(fake_model.calls) == 1 and not story(fake_model.calls[0])
        fake_model.gate.set()
        await settled(user)
        await user.should_see('Down.')

        fake_model.gate, fake_model.error = None, ''
        user.find(marker='send').click()  # (with nothing written: the menu)
        user.find(marker='continue-scene').click()  # (a reply to your message, at last)
        await settled(user)
        assert not story(fake_model.calls[-1])  # (the greeting: still among the last 2, in full)
        user.find(marker='chat-input').type('And then?')
        user.find(marker='send').click()
        await settled(user)
        assert story(fake_model.calls[-1])  # (now older: its summary, the one written early, not again)
        assert sum('Seraphina kneels' in call[-1].content for call in fake_model.summary_calls) == 1


async def test_not_if_they_wait_on_each_other(tmp_path, fake_model, monkeypatch):
    """Local models, say: the summary waits for the reply, as before (after it)."""
    monkeypatch.setattr(replies_module, 'wait_on_each_other', lambda first, second: True)
    conversations, conversation = make_chat(tmp_path, context=4_000)
    turn_on(tmp_path, keep_full=2, batch=1)
    async with user_simulation(build_root(tmp_path)) as user:
        await user.open(f'/conversations/{conversation.id}')
        fake_model.gate = asyncio.Event()
        user.find(marker='chat-input').type('Hello.')
        user.find(marker='send').click()
        await asyncio.sleep(0.3)
        assert fake_model.summary_calls == [] and len(fake_model.calls) == 1  # (the reply first)
        fake_model.gate.set()
        await settled(user)
        await written(conversations, conversation.id, 1)  # (then: after it)
