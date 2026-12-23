"""A prompt's prefill (presets.py): the start of every reply, written for the AI, at the very end of the prompt as the
start of its own message. Empty by default: none. Not sent to extend a reply by prefill (the reply is the start of
the message then), nor with memories, summaries or reformatting. The AI's answer is only what it adds: the prefill
stays in the reply only if the prompt keeps it."""
import pytest
from nicegui.testing import user_simulation

from rpapp.connections import Message, Reply, connection_store
from rpapp.conversations import Conversation, ConversationStore, ProfileRef
from rpapp.presets import EXTEND_INSTRUCTION, CONTINUE_INSTRUCTION, PromptPreset, new_preset, preset_store
from rpapp.prompts import build_prompt
from rpapp.settings import Settings, SettingsStore
from rpapp.ui.app import build_root
from test_chat import choose, mira, save_cast, seraphina, settled
from test_presets import the

FIRST = '*Seraphina smiles.* Rest now.'  # the fake model's reply


def test_none_by_default():
    preset = new_preset('Plain')
    assert (preset.prefill, preset.keep_prefill) == ('', False)
    assert PromptPreset.model_validate({'id': 'old-123456', 'name': 'Old'}).prefill == ''  # (a file from before)


# --- the prompt ---------------------------------------------------------------------------------------------------

def chat(*messages: tuple[str, str]) -> tuple[Conversation, dict]:
    character, persona = seraphina('Hello, Mira.'), mira()
    c = Conversation(title='t', character=ProfileRef.to(character), persona=ProfileRef.to(persona))
    for role, text in messages:
        c.add(role, text)
    preset = new_preset('Careful')
    preset.final_instructions = 'Write only what {{char}} says.'
    return c, dict(character=character, persona=persona, settings=Settings(), preset=preset)


def test_at_the_very_end():
    c, kw = chat(('assistant', 'Hello, Mira.'), ('user', 'Where am I?'))
    assert not any(p.kind == 'prefill' for p in build_prompt(c, **kw).parts)  # (none set)
    for blank in (' ', '\n\t '):
        kw['preset'].prefill = blank
        prompt = build_prompt(c, **kw)
        assert not any(p.kind == 'prefill' for p in prompt.parts) and prompt.report.prefill == ''

    kw['preset'].prefill = '*{{char}} looks at {{user}} and  \n'
    prompt = build_prompt(c, **kw)
    assert [(p.kind, p.role) for p in prompt.parts][-4:] == [
        ('message', 'user'), ('final', 'system'), ('final', 'system'), ('prefill', 'assistant')]  # (then the day)
    last = prompt.parts[-1]
    assert last.content == '*Seraphina looks at Mira and'  # (its placeholders filled; trailing spaces trimmed)
    assert last.source == 'Prefill (Careful)'
    assert prompt.messages()[-1] == Message(role='assistant', content='*Seraphina looks at Mira and')
    assert prompt.report.prefill == '*Seraphina looks at Mira and' and prompt.report.keep_prefill is False
    kw['preset'].keep_prefill = True
    assert build_prompt(c, **kw).report.keep_prefill is True
    assert build_prompt(c, **kw).tokens > build_prompt(c, **{**kw, 'preset': new_preset('Empty')}).tokens


def test_after_a_hidden_instruction():
    """Extending by hidden instruction, and continuing the scene: the prefill after the instruction."""
    c, kw = chat(('assistant', 'Hello, Mira.'), ('user', 'Where am I?'), ('assistant', 'In my glade.'))
    kw['preset'].prefill = 'Seraphina:'
    extending = build_prompt(c, **kw, extend='instruction')
    assert [(p.kind, p.role) for p in extending.parts][-3:] == [
        ('final', 'system'), ('extend', 'user'), ('prefill', 'assistant')]
    assert extending.messages()[-2:] == [Message(role='user', content=EXTEND_INSTRUCTION),
                                         Message(role='assistant', content='Seraphina:')]
    continuing = build_prompt(c, **kw, continue_scene=True)
    assert [p.kind for p in continuing.parts][-2:] == ['continue', 'prefill']
    assert continuing.parts[-2].content == CONTINUE_INSTRUCTION.replace('{{user}}', 'Mira').replace(
        '{{char}}', 'Seraphina')


def test_not_to_extend_by_prefill():
    """The reply is the start of the model's message then: it alone goes last."""
    c, kw = chat(('assistant', 'Hello, Mira.'), ('user', 'Where am I?'), ('assistant', 'In my glade.'))
    kw['preset'].prefill = 'Seraphina:'
    prompt = build_prompt(c, **kw, extend='prefill')
    assert not any(p.kind == 'prefill' for p in prompt.parts) and prompt.report.prefill == ''
    assert prompt.messages()[-1] == Message(role='assistant', content='In my glade.')


def test_without_a_prompt():
    c, kw = chat(('user', 'Hello?'))
    assert not any(p.kind == 'prefill' for p in build_prompt(c, **{**kw, 'preset': None}).parts)


# --- in the chat ----------------------------------------------------------------------------------------------------

@pytest.fixture
async def setup(tmp_path, fake_model):
    character, persona = save_cast(tmp_path, '*{{char}} kneels beside {{user}}.*')
    store = ConversationStore(tmp_path)
    conversation = store.start(character, persona)
    presets = preset_store(tmp_path)
    preset = presets.load(SettingsStore(tmp_path).load().chat.preset.id)
    async with user_simulation(build_root(tmp_path)) as user:
        yield user, store, conversation, presets, preset, tmp_path


def set_prefill(presets, preset, text: str, *, keep: bool = False) -> None:
    preset.prefill, preset.keep_prefill = text, keep
    presets.save(preset)


async def send(user, text: str) -> None:
    user.find(marker='chat-input').type(text)
    user.find(marker='send').click()
    await settled(user)


async def test_a_reply(setup, fake_model):
    user, store, conversation, presets, preset, _ = setup
    set_prefill(presets, preset, '*{{char}} smiles')
    fake_model.replies = [Reply(text=' softly.* "Rest now."')]
    await user.open(f'/conversations/{conversation.id}')
    await send(user, 'Where am I?')
    assert fake_model.calls[-1][-1] == Message(role='assistant', content='*Seraphina smiles')
    assert fake_model.continued[-1] == 'prefill'  # (asked to go on from it: connections.py)
    assert store.load(conversation.id).messages[-1].content == 'softly.* "Rest now."'  # only what it wrote
    question = store.load(conversation.id).messages[-2]
    assert store.prompts.get(conversation.id, question.id).report.prefill == '*Seraphina smiles'

    # Kept: the reply starts with it, and the model's words go on from it as written
    set_prefill(presets, preset, '*{{char}} smiles', keep=True)
    fake_model.replies = [Reply(text=' softly.* "Rest now."')]
    await send(user, 'Thank you.')
    assert store.load(conversation.id).messages[-1].content == '*Seraphina smiles softly.* "Rest now."'

    # Another version of it: the same
    fake_model.replies = [Reply(text='.* "Sleep."')]
    user.find(marker='reply-next').click()  # (past the last one: a new one)
    await settled(user)
    assert store.load(conversation.id).messages[-1].content == '*Seraphina smiles.* "Sleep."'
    assert fake_model.continued[-1] == 'prefill'

    # Emptied: none, as before
    set_prefill(presets, preset, '   ', keep=True)
    await send(user, 'Goodnight.')
    assert fake_model.calls[-1][-1].role == 'system' and fake_model.continued[-1] is False  # (the day: nothing after)
    assert store.load(conversation.id).messages[-1].content == FIRST


async def test_a_model_that_thinks_first(setup, fake_model):
    """A connection whose model thinks first (a local model's "Let it think"): the prefill is the start of its
    thinking (the connection sends it so: local_models.py), so the reply is only its answer, kept or not; the
    thinking in the reply's details starts with it (once, if the server sent it back)."""
    user, store, conversation, presets, preset, tmp_path = setup
    connections = connection_store(tmp_path)
    [conn] = connections.list()
    conn.thinks = True
    connections.save(conn)
    set_prefill(presets, preset, 'Who is {{user}} to {{char}}?', keep=True)
    fake_model.replies = [Reply(text='"Rest now."', reasoning=' A friend, hurt.')]
    await user.open(f'/conversations/{conversation.id}')
    await send(user, 'Where am I?')
    assert fake_model.calls[-1][-1] == Message(role='assistant', content='Who is Mira to Seraphina?')
    assert fake_model.continued[-1] == 'prefill'
    reply = store.load(conversation.id).messages[-1]
    assert reply.content == '"Rest now."'
    [details] = store.replies.get(conversation.id, reply.id).versions
    assert details.reasoning == 'Who is Mira to Seraphina? A friend, hurt.'

    fake_model.replies = [Reply(text='"Sleep."', reasoning='Who is Mira to Seraphina? Someone to protect.')]
    await send(user, 'Thank you.')
    reply = store.load(conversation.id).messages[-1]
    [details] = store.replies.get(conversation.id, reply.id).versions
    assert (reply.content, details.reasoning) == ('"Sleep."', 'Who is Mira to Seraphina? Someone to protect.')


async def test_nothing_written_after_it(setup, fake_model):
    """The model added nothing: no reply, even with the prefill kept (it alone isn't one)."""
    user, store, conversation, presets, preset, _ = setup
    set_prefill(presets, preset, 'Seraphina says:', keep=True)
    fake_model.replies = [Reply(text='  ')]
    await user.open(f'/conversations/{conversation.id}')
    await send(user, 'Where am I?')
    assert store.load(conversation.id).messages[-1].role == 'user'
    await user.should_see(marker='reply-status')


async def test_extending_and_continuing(setup, fake_model):
    user, store, conversation, presets, preset, tmp_path = setup
    await user.open(f'/conversations/{conversation.id}')
    await send(user, 'Where am I?')
    set_prefill(presets, preset, 'And then')

    # By hidden instruction: after it; what the model wrote is joined to the reply
    fake_model.replies = [Reply(text=' she hums, softly.')]
    user.find(marker='chat-input').type('')
    user.find(marker='send').click()
    user.find(marker='extend-reply').click()
    await settled(user)
    assert fake_model.calls[-1][-2:] == [Message(role='user', content=EXTEND_INSTRUCTION),
                                         Message(role='assistant', content='And then')]
    assert fake_model.continued[-1] == 'prefill'
    assert store.load(conversation.id).messages[-1].content == f'{FIRST} she hums, softly.'

    # By prefill: the reply alone goes last, no prompt prefill
    connections = connection_store(tmp_path)
    [conn] = connections.list()
    conn.extend_method = 'prefill'
    connections.save(conn)
    fake_model.replies = [Reply(text=' Then she sleeps.')]
    user.find(marker='send').click()
    user.find(marker='extend-reply').click()
    await settled(user)
    reply = store.load(conversation.id).messages[-1]
    assert fake_model.calls[-1][-1] == Message(role='assistant', content=f'{FIRST} she hums, softly.')
    assert reply.content == f'{FIRST} she hums, softly. Then she sleeps.'
    record = store.replies.get(conversation.id, reply.id)
    assert record.versions[-1].prompt.report.prefill == ''

    # Continuing the scene: after the hidden instruction
    fake_model.replies = [Reply(text=' the fire crackles.')]
    user.find(marker='send').click()
    user.find(marker='continue-scene').click()
    await settled(user)
    assert fake_model.calls[-1][-1] == Message(role='assistant', content='And then')
    assert fake_model.calls[-1][-2].role == 'user'  # (the hidden instruction)
    assert store.load(conversation.id).messages[-1].content == 'the fire crackles.'


async def test_the_prompt_says_so(setup, fake_model):
    user, store, conversation, presets, preset, _ = setup
    set_prefill(presets, preset, '*She smiles', keep=True)
    await user.open(f'/conversations/{conversation.id}')
    await send(user, 'Where am I?')
    question = store.load(conversation.id).messages[-2]
    with user.scope(marker=f'message-{question.id}'):
        choose(user, 'menu-prompt')
    with user.scope(marker='prompt-dialog'):
        await user.should_see(marker='prompt-prefill')
        await user.should_see('it starts the reply in the chat too')
        user.find(marker='legend-prefill').click()
        await user.should_see('Prefill (Test) · assistant')


# --- the prompt page ------------------------------------------------------------------------------------------------

async def test_on_the_prompt_page(tmp_path):
    store = preset_store(tmp_path)
    preset = new_preset('Slow burn')
    store.save(preset)
    async with user_simulation(build_root(tmp_path)) as user:
        await user.open(f'/prompts/{preset.id}')
        await user.should_see('Prefill')
        assert the(user, 'part-prefill').value is False  # (folded, like the hidden instructions)
        the(user, 'part-prefill').set_value(True)
        await user.should_see(marker='prefill')
        assert the(user, 'prefill').value == '' and the(user, 'keep-prefill').value is False
        assert not the(user, 'prefill').props.get('placeholder')  # (empty means none: no default shown greyed)
        the(user, 'prefill').set_value('*{{char}} ')
        the(user, 'keep-prefill').set_value(True)
        store.flush()
        saved = store.load(preset.id)
        assert (saved.prefill, saved.keep_prefill) == ('*{{char}} ', True)
