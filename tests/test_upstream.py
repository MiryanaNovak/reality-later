"""What OpenRouter sends the provider (its debug option, echo_upstream_body): asked for with the connection's "Keep
what OpenRouter sends the provider", kept with the reply's details and the memory's requests, shown in their Details."""
import json

import httpx
import pytest
from nicegui import ui
from nicegui.testing import user_simulation
from test_chat import save_cast, send
from test_connections import HELLO, fake_server, sse
from test_memory import make_chat, memory_settled

from rpapp.connections import (
    ModelError,
    OpenRouterConnection,
    Reply,
    UpstreamBody,
    connection_from_dict,
)
from rpapp.conversations import ConversationStore
from rpapp.ui.app import build_root
from rpapp.ui.upstream_view import LONG, size

UPSTREAM = {'model': 'tencent/hy4', 'messages': [{'role': 'user', 'content': 'Hello'}], 'max_tokens': 4096,
            'chat_template_kwargs': {'enable_thinking': False}, 'stream': True}


def event(**fields) -> str:
    return 'data: ' + json.dumps({'id': 'gen-7', 'model': 'tencent/hy4', 'object': 'chat.completion.chunk',
                                  **fields})


def debug(provider: str, body: dict) -> str:
    return event(provider=provider, choices=[], debug={'echo_upstream_body': body})


async def test_off_nothing_is_asked_for_or_kept():
    sent = []

    def handler(request):
        sent.append(json.loads(request.content))
        return httpx.Response(200, content=sse(event(provider='Chutes', choices=[
            {'index': 0, 'delta': {'content': 'Hi.'}, 'finish_reason': 'stop'}]), 'data: [DONE]'))

    conn = OpenRouterConnection(api_key='k', model='tencent/hy4')
    assert conn.echo_upstream is False
    async with fake_server(handler) as client:
        reply = await conn.generate(HELLO, client=client)
    assert 'debug' not in sent[0]
    assert (reply.text, reply.sent, reply.upstream) == ('Hi.', None, [])


async def test_on_it_keeps_what_was_sent_and_what_each_provider_got():
    sent = []

    def handler(request):
        sent.append(json.loads(request.content))
        return httpx.Response(200, content=sse(
            ': OPENROUTER PROCESSING',
            debug('Novita', {**UPSTREAM, 'temperature': 0.8}),   # (a fallback: tried first)
            debug('Chutes', UPSTREAM),
            event(provider='Chutes', choices=[{'index': 0, 'delta': {'content': 'Hello '}}]),
            event(provider='Chutes', choices=[{'index': 0, 'delta': {'content': 'there.'}, 'finish_reason': 'stop'}]),
            'data: [DONE]'))

    conn = OpenRouterConnection(api_key='sk-or-secret', model='tencent/hy4', echo_upstream=True, reasoning_effort='low')
    async with fake_server(handler) as client:
        reply = await conn.generate(HELLO, client=client)
    assert sent[0]['debug'] == {'echo_upstream_body': True} and sent[0]['stream'] is True
    assert reply.sent == sent[0]  # (what the app sent: as it went)
    assert 'sk-or-secret' not in json.dumps(reply.sent)  # (the key goes in a header, never in the body)
    assert [(u.provider, u.body) for u in reply.upstream] == [('Novita', {**UPSTREAM, 'temperature': 0.8}),
                                                              ('Chutes', UPSTREAM)]
    assert (reply.text, reply.provider, reply.request_id) == ('Hello there.', 'Chutes', 'gen-7')


async def test_a_failure_keeps_them_as_far_as_it_went():
    def handler(request):
        return httpx.Response(200, content=sse(
            debug('Chutes', UPSTREAM),
            'data: ' + json.dumps({'error': {'code': 502, 'message': 'Provider returned error'}})))

    conn = OpenRouterConnection(api_key='k', model='tencent/hy4', echo_upstream=True)
    async with fake_server(handler) as client:
        with pytest.raises(ModelError) as caught:
            await conn.generate(HELLO, client=client)
    assert caught.value.sent['model'] == 'tencent/hy4'
    assert [(u.provider, u.body) for u in caught.value.upstream] == [('Chutes', UPSTREAM)]

    def refused(request):  # (refused before anything was passed on: what was sent, alone)
        return httpx.Response(400, json={'error': {'code': 400, 'message': 'Bad request'}})

    async with fake_server(refused) as client:
        with pytest.raises(ModelError) as caught:
            await conn.generate(HELLO, client=client)
    assert caught.value.sent is not None and caught.value.upstream == []


def test_the_option_is_saved():
    conn = OpenRouterConnection(api_key='k', model='tencent/hy4', echo_upstream=True)
    assert connection_from_dict(conn.model_dump()).echo_upstream is True
    assert connection_from_dict({'kind': 'openrouter', 'name': 'Old'}).echo_upstream is False  # (saved before it)


def test_sizes():
    assert size([1, 2]) == '2 items · 12 characters'  # (as shown: indented)
    assert size({'a': 1}) == '1 key · 12 characters'
    assert size('x' * 2000) == '2,000 characters'


async def test_the_reply_details_show_them(tmp_path, fake_model):
    long = 'The rain falls. ' * 200  # (the messages: folded away)
    sent = {'model': 'tencent/hy4', 'messages': [{'role': 'system', 'content': long}], 'temperature': 0.8,
            'reasoning': {'effort': 'low'}, 'debug': {'echo_upstream_body': True}}
    got = {'model': 'hy4', 'messages': [{'role': 'system', 'content': long}], 'temperature': 0.8,
           'chat_template_kwargs': {'enable_thinking': True}}
    fake_model.replies = [Reply(text='*She smiles.*', provider='Chutes', sent=sent,
                                upstream=[UpstreamBody(provider='Novita', body={'model': 'hy4'}),
                                          UpstreamBody(provider='Chutes', body=got)]),
                          Reply(text='*She nods.*')]
    character, persona = save_cast(tmp_path, 'Hello.')
    conversations = ConversationStore(tmp_path)
    conversation = conversations.start(character, persona)
    async with user_simulation(build_root(tmp_path)) as user:
        await user.open(f'/conversations/{conversation.id}')
        await send(user, 'Where am I?')
        reply = conversations.load(conversation.id).messages[-1]
        details = conversations.replies.get(conversation.id, reply.id).get(0)
        assert details.sent == sent and [u.provider for u in details.upstream] == ['Novita', 'Chutes']
        with user.scope(marker=f'message-{reply.id}'):
            user.find(marker='actions').click()
            user.find(marker='menu-details').click()
        await user.should_see(marker='reply-dialog')
        with user.scope(marker='reply-dialog'):
            panel = user.find(marker='reply-upstream').elements.pop()
            assert (panel.text, panel.props['caption']) == ('What the provider got', 'Tried Novita, then Chutes')
            await user.should_see('Sent to OpenRouter')
            await user.should_see('What Novita got (tried first)')
            await user.should_see('What Chutes got (tried second)')
            settings = [label.text for label in user.find(marker='reply-upstream-upstream-settings').elements]
            assert any('"enable_thinking": true' in text for text in settings)  # (the settings: at a glance)
            assert all(long[:40] not in text for text in settings)  # (not the messages: folded away)
            parts = list(user.find(marker='reply-upstream-sent-part').elements)
            assert len(parts) == 1 and parts[0].text == '"messages"' and parts[0].props['caption'] == size(
                sent['messages'])
            await user.should_not_see(marker='reply-upstream-sent-part-text')  # (shown when opened)
            parts[0].set_value(True)
            await user.should_see(marker='reply-upstream-sent-part-text')
            assert len(json.dumps(sent['messages'], indent=2)) > LONG
        user.find(marker='reply-dialog').elements.pop().parent_slot.parent.close()
        await user.should_not_see(marker='reply-dialog')

        # Another reply, without them: no such panel
        await send(user, 'And now?')
        second = conversations.load(conversation.id).messages[-1]
        with user.scope(marker=f'message-{second.id}'):
            user.find(marker='actions').click()
            user.find(marker='menu-details').click()
        await user.should_see(marker='reply-dialog')
        await user.should_not_see(marker='reply-upstream')


async def test_memory_requests_show_them_even_failed(tmp_path, fake_model, memory_reads_everything):
    conversations, conversation = make_chat(tmp_path, context=50_000)
    async with user_simulation(build_root(tmp_path)) as user:
        await user.open(f'/conversations/{conversation.id}')
        fake_model.memory_error, fake_model.memory_error_status = 'Provider returned error', 502
        fake_model.memory_error_sent = ({'model': 'tencent/hy4', 'temperature': 0.2},
                                        [UpstreamBody(provider='Chutes', body={'model': 'hy4', 'temperature': 0.2})])
        await send(user, 'Hello.')
        await user.should_see('The memory wasn\'t updated: Provider returned error')
        [failed] = conversations.memory_requests_of(conversation.id)
        assert failed.sent == {'model': 'tencent/hy4', 'temperature': 0.2}
        assert [(u.provider, u.body) for u in failed.upstream] == [('Chutes', {'model': 'hy4', 'temperature': 0.2})]
        user.find(marker='memory-details').click()
        await user.should_see(marker='memory-request-dialog')
        with user.scope(marker='memory-request-dialog'):
            assert user.find(marker='memory-request-upstream').elements.pop().props['caption'] == \
                'Passed on to Chutes'
            await user.should_see('What Chutes got')
            user.find(marker='memory-request-close').click()

        fake_model.memory_error, fake_model.memory_error_sent = '', ()  # (answered: kept from the reply)
        fake_model.memory_answers = [Reply(text='{}', sent={'model': 'tencent/hy4'}, upstream=[])]
        user.find(marker='memory-retry').click()
        await memory_settled(conversations, conversation.id, 1)
        newest = conversations.memory_requests_of(conversation.id)[0]
        assert newest.sent == {'model': 'tencent/hy4'} and newest.upstream == []


async def test_the_switch_is_in_the_connection_editor(tmp_path):
    from rpapp.connections import connection_store
    store = connection_store(tmp_path)
    conn = OpenRouterConnection(name='Hy', api_key='k', model='tencent/hy4')
    store.save(conn)
    async with user_simulation(build_root(tmp_path)) as user:
        await user.open(f'/connections/{conn.id}')
        await user.should_see('Keep what OpenRouter sends the provider')
        switch = user.find(marker='echo-upstream').elements.pop()
        assert isinstance(switch, ui.switch) and switch.value is False
        switch.set_value(True)
    assert store.load(conn.id).echo_upstream is True
