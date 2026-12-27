"""Which reasoning efforts a model takes (connections.ModelReasoning, from OpenRouter's model list): what its
connection's settings offer, and what background work asks for."""
import asyncio

import httpx
import pytest
from nicegui.testing import user_simulation
from test_connections import fake_server

from rpapp.connections import (
    ModelError,
    ModelInfo,
    ModelReasoning,
    OpenRouterConnection,
    Reply,
    connection_store,
    generate_plainly,
)
from rpapp.ui import connection_editors
from rpapp.ui.app import build_root
from rpapp.ui.connection_editors import effort_note, effort_options

GEMINI = {'id': 'google/gemini-3.5-flash', 'name': 'Gemini', 'context_length': 1_000_000,
          'reasoning': {'supported_efforts': ['high', 'medium', 'low', 'minimal'], 'default_effort': 'medium',
                        'default_enabled': True, 'mandatory': True}}


async def test_from_the_model_list():
    """The model list's "reasoning": the efforts it takes (null: any; left out: none to choose), its default,
    whether it must think. None: it doesn't think, if the entry says what it supports; else not known."""
    def handler(request):
        return httpx.Response(200, json={'data': [
            GEMINI,
            {'id': 'openai/gpt-6', 'reasoning': {'supported_efforts': None, 'default_enabled': False}},
            {'id': 'x/hidden', 'reasoning': {'mandatory': False}},
            {'id': 'x/old', 'supported_parameters': ['temperature', 'reasoning']},
            {'id': 'x/plain', 'supported_parameters': ['temperature']},
            {'id': 'x/unknown'},
        ]})

    async with fake_server(handler) as client:
        models = {m.id: m.reasoning for m in await OpenRouterConnection().list_models(client=client)}
    assert models['google/gemini-3.5-flash'] == ModelReasoning(
        model='google/gemini-3.5-flash', efforts=['minimal', 'low', 'medium', 'high'], default='medium',
        default_on=True, mandatory=True)
    assert models['openai/gpt-6'] == ModelReasoning(model='openai/gpt-6', efforts=None, default_on=False)
    assert models['x/hidden'].efforts == []
    assert models['x/old'] == ModelReasoning(model='x/old')  # (it thinks: how, not said)
    assert models['x/plain'] == ModelReasoning(model='x/plain', thinks=False)
    assert models['x/unknown'] is None


def test_what_it_takes():
    gemini = ModelReasoning(model='g', efforts=['minimal', 'low', 'medium', 'high'], default='medium',
                            default_on=True, mandatory=True)
    assert [e for e in (None, 'none', 'minimal', 'high', 'xhigh', 'max') if gemini.takes(e)] == \
        [None, 'minimal', 'high']
    assert ModelReasoning(efforts=None).takes('max') and ModelReasoning(efforts=None).takes('none')
    assert not ModelReasoning(thinks=False).takes('low') and ModelReasoning(thinks=False).takes(None)

    conn = OpenRouterConnection(model='g', model_reasoning=gemini)
    assert conn.reasoning_info is gemini and conn.plain_efforts() == ['minimal', None]
    assert conn.reasoning_on() and conn.reasoning_on(background=True)  # (it always thinks)
    conn.model = 'other/model'  # (typed since: not known)
    assert conn.reasoning_info is None and conn.plain_efforts() == ['none', 'minimal', None]
    assert not conn.reasoning_on()
    plain = OpenRouterConnection(model='p', reasoning_effort='high',
                                 model_reasoning=ModelReasoning(model='p', thinks=False))
    assert plain.plain_efforts() == [None] and not plain.reasoning_on()
    hybrid = OpenRouterConnection(model='h', model_reasoning=ModelReasoning(model='h', default_on=False))
    assert hybrid.plain_efforts() == ['none', None] and not hybrid.reasoning_on()
    hybrid.reasoning_effort = 'low'
    assert hybrid.reasoning_on() and not hybrid.reasoning_on(background=True)


async def test_background_work_asks_for_what_it_takes(monkeypatch):
    """A model that must think: asked for as little as it takes, straight away (not refused first)."""
    asked = []

    async def generate(self, messages, params=None, **_):
        asked.append(self.reasoning_effort)
        if self.reasoning_effort == 'none':
            raise ModelError('400: Reasoning is mandatory for this endpoint and cannot be disabled.', status=400)
        return Reply(text='Done.')

    monkeypatch.setattr(OpenRouterConnection, 'generate', generate)
    info = ModelReasoning(model='g', efforts=['low', 'medium', 'high'], mandatory=True)
    reply = await generate_plainly(OpenRouterConnection(model='g', model_reasoning=info), [])
    assert (reply.text, asked) == ('Done.', ['low'])


def test_what_the_settings_offer():
    gemini = ModelReasoning(model='g', efforts=['minimal', 'low', 'medium', 'high'], default='medium',
                            default_on=True, mandatory=True)
    assert effort_options(gemini, None) == {'': 'Model default (Medium)', 'minimal': 'Minimal', 'low': 'Low',
                                            'medium': 'Medium', 'high': 'High'}  # (no Off: it must think)
    assert effort_options(gemini, 'max')['max'] == 'Maximum (not for this model)'  # (the one set: still there)
    assert effort_note(gemini, 'max') == (('This model doesn\'t have "Maximum": OpenRouter uses the nearest effort '
                                           'it has.'), 'warning')
    assert effort_note(gemini, 'none')[1] == 'negative' and effort_note(gemini, 'low') == ('', '')
    assert effort_options(None, None) == connection_editors.REASONING_OPTIONS  # (not known: all)
    hybrid = ModelReasoning(model='h', efforts=None, default_on=False)
    assert list(effort_options(hybrid, None).items())[:2] == [('', 'Model default (Off)'), ('none', 'Off')]
    plain = ModelReasoning(model='p', thinks=False)
    assert effort_options(plain, None) == {'': 'Model default'}
    assert effort_note(plain, None) == ('This model doesn\'t think: there\'s no effort to set.', 'muted')
    assert effort_note(plain, 'high')[1] == 'warning'


@pytest.fixture
async def setup(tmp_path):
    async with user_simulation(build_root(tmp_path)) as user:
        yield user, connection_store(tmp_path)


async def test_the_settings(setup, monkeypatch):
    """Picked from the list, or typed (looked up once the typing pauses): only the model's efforts. Not in the list:
    said, all offered. Opened: looked up again. The list: loaded once."""
    user, store = setup
    gemini = ModelInfo(id='google/gemini-3.5-flash', name='Gemini', context_length=1_000_000,
                       reasoning=OpenRouterConnection()._model_info(GEMINI).reasoning)
    loads = []

    async def list_models(self, *, client=None):
        loads.append(1)
        return [gemini, ModelInfo(id='x/plain', name='Plain', reasoning=ModelReasoning(model='x/plain',
                                                                                       thinks=False))]

    monkeypatch.setattr(OpenRouterConnection, 'list_models', list_models)
    monkeypatch.setattr(connection_editors, 'CHECK_MODEL_LIST', True)
    monkeypatch.setattr(connection_editors, 'TYPING_PAUSE', 0.05)

    async def offered() -> list[str]:
        await asyncio.sleep(0.15)  # (the typing's pause, then the menu redrawn)
        return list(user.find(marker='reasoning-effort').elements.pop().options)

    conn = OpenRouterConnection(name='Gem', reasoning_effort='none')
    store.save(conn)
    await user.open(f'/connections/{conn.id}')
    assert 'max' in await offered()  # (no model yet: all)
    user.find(marker='browse-models').click()
    await user.should_see(marker='model-google/gemini-3.5-flash')
    user.find(marker='model-google/gemini-3.5-flash').click()
    await user.should_see('This model always thinks: it refuses requests with thinking off, so replies would fail. '
                          'Choose another effort.')
    saved = store.load(conn.id)
    assert saved.model == 'google/gemini-3.5-flash' and saved.reasoning_info.mandatory
    assert await offered() == ['', 'minimal', 'low', 'medium', 'high', 'none']
    user.find(marker='reasoning-effort').elements.pop().set_value('low')
    await user.should_not_see(marker='reasoning-note')
    assert store.load(conn.id).reasoning_effort == 'low'

    model = next(e for e in user.find('Model id').elements)
    model.set_value('x/plain')  # (typed: looked up)
    await user.should_see('This model doesn\'t think: the effort set does nothing for it. Choose "Model default".')
    assert not store.load(conn.id).reasoning_info.thinks
    model.set_value('google/gemini-3.5-flash:nitro')  # (a routing shortcut: the model before it)
    assert await offered() == ['', 'minimal', 'low', 'medium', 'high']
    assert store.load(conn.id).reasoning_info.model == 'google/gemini-3.5-flash:nitro'
    model.set_value('no/such-model')
    await user.should_see('OpenRouter\'s model list has no "no/such-model": check the model id. Every reasoning '
                          'effort is offered meanwhile.')
    assert 'max' in await offered()
    assert len(loads) == 1  # (loaded once: the picker's and the lookups')

    plain = OpenRouterConnection(name='Plain', model='x/plain')  # Opened: looked up again
    store.save(plain)
    await user.open(f'/connections/{plain.id}')
    await user.should_see('This model doesn\'t think: there\'s no effort to set.')
    await user.should_not_see(marker='reasoning-effort')
    assert not store.load(plain.id).reasoning_info.thinks
