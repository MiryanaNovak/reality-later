"""Conditions in prompt texts (conditions.py): @if, @elif, @else, @endif, for the request's model."""
import json
import shutil
import subprocess

import pytest
from conftest import FakeConnection
from nicegui.testing import user_simulation
from test_comments import SCRIPT
from test_prefill import send, set_prefill, setup  # noqa: F401  (setup: a fixture)

from rpapp.characters import new_character
from rpapp.comments import lines_of
from rpapp.compaction import summarize, summary_messages
from rpapp.conditions import (
    DIRECTIVE,
    ConditionError,
    Facts,
    check,
    family_of,
    has_conditions,
    lines_not_sent,
    parse,
    prepare,
)
from rpapp.connections import (
    ModelError,
    OpenAICompatibleConnection,
    OpenRouterConnection,
    connection_store,
)
from rpapp.conversations import Conversation, ProfileRef
from rpapp.local_models import LocalConnection
from rpapp.memory import MemoryState, memory_request
from rpapp.personas import new_persona
from rpapp.presets import new_preset, preset_store
from rpapp.prompts import build_prompt
from rpapp.reformat import DEFAULT_RULES, rules_of
from rpapp.settings import ConnectionRef, Settings, SettingsStore
from rpapp.ui.app import build_root
from rpapp.ui.prompt_fields import Preview, prompt_stats

GLM = Facts('z-ai/glm-5.4', reasoning=True, connection_kind='openrouter')
KIMI = Facts('moonshotai/kimi-k2', reasoning=False, connection_kind='openrouter')
QWEN = Facts('qwen3.5-4b-q6_k', reasoning=True, connection_kind='local')

EXAMPLE = '''Intro.

@if model.family == "glm"
GLM-specific instructions.
@elif model.family == "kimi"
Kimi-specific instructions.
@else
Generic instructions.
@endif

Outro.'''


def test_the_branch_taken():
    assert prepare(EXAMPLE, GLM) == 'Intro.\n\nGLM-specific instructions.\n\nOutro.'
    assert prepare(EXAMPLE, KIMI) == 'Intro.\n\nKimi-specific instructions.\n\nOutro.'
    assert prepare(EXAMPLE, QWEN) == 'Intro.\n\nGeneric instructions.\n\nOutro.'
    assert prepare(EXAMPLE, Facts()) == 'Intro.\n\nGeneric instructions.\n\nOutro.'  # (no connection)
    assert has_conditions(EXAMPLE) and not has_conditions('@Mira says hi.\n@iffy') and check(EXAMPLE) is None


def test_lines_around():
    no_else = 'One.\n\n@if model.reasoning\nThink it through.\n@endif\n\nTwo.'
    assert prepare(no_else, GLM) == 'One.\n\nThink it through.\n\nTwo.'
    assert prepare(no_else, KIMI) == 'One.\n\nTwo.'  # (one blank line, not two)
    assert prepare('@Mira: hi.\n@iffy', GLM) == '@Mira: hi.\n@iffy'  # (not conditions: text)
    prefill = '<think>\n@if not model.reasoning\nFirst, who is where?\n@endif'
    assert prepare(prefill, KIMI) == '<think>\nFirst, who is where?\n'  # (the line break of the last line kept)
    assert prepare(prefill, GLM) == '<think>\n'
    indented = 'a\n  @IF Model.Reasoning\n  b\n  @EndIf\nc'  # (spaces before; case ignored)
    assert prepare(indented, GLM) == 'a\n  b\nc' and prepare(indented, KIMI) == 'a\nc'


def test_nested():
    text = ('@if connection.kind == "openrouter"\nCloud.\n@if model.reasoning\nThinks.\n@else\nDoesn\'t.\n@endif\n'
            '@else\nHere.\n@if model.reasoning\nHere, thinks.\n@endif\n@endif')
    assert prepare(text, GLM) == 'Cloud.\nThinks.\n'
    assert prepare(text, KIMI) == 'Cloud.\nDoesn\'t.\n'
    assert prepare(text, QWEN) == 'Here.\nHere, thinks.\n'


def test_with_comments():
    text = ('// For GLM 5: it overthinks.\n@if model.id == "z-ai/glm-5*" // every GLM 5\nBe brief. /* tried: '
            '"short" */\n@endif\n/* @if model.reasoning\nnever a condition: in a comment\n@endif */\nEnd.')
    assert prepare(text, GLM) == 'Be brief.\nEnd.'
    assert prepare(text, KIMI) == 'End.'


@pytest.mark.parametrize(('condition', 'glm', 'kimi'), [
    ('model.family == "glm"', True, False),
    ('model.family == "GLM"', True, False),  # (case ignored)
    ('MODEL.FAMILY == "glm"', True, False),
    ('model.family != "glm"', False, True),
    ('model.id == "z-ai/glm-5*"', True, False),  # (* for anything)
    ('model.id == "*/glm-*"', True, False),
    ('model.id == "z-ai/glm-5"', False, False),  # (all of it, without *)
    ('"z-ai/*" == model.id', True, False),
    ('model.family in ["kimi", "glm"]', True, True),
    ('model.family in ["gl*"]', True, False),
    ('model.family not in ["glm", "deepseek"]', False, True),
    ('model.reasoning', True, False),
    ('not model.reasoning', False, True),
    ('model.reasoning == true', True, False),
    ('model.reasoning != True', False, True),
    ('connection.kind == "openrouter" and not model.reasoning', False, True),
    ('model.family == "glm" or model.family == "kimi"', True, True),
    ('not (model.family == "glm" or model.reasoning)', False, True),
    ('model.family == "kimi" or model.family == "glm" and not model.reasoning', False, True),  # (and first)
    ("model.family == 'glm'", True, False),
    ('true', True, True),
    ('false or model.reasoning', True, False),
])
def test_conditions(condition, glm, kimi):
    assert (parse(condition)(GLM), parse(condition)(KIMI)) == (glm, kimi)


@pytest.mark.parametrize(('condition', 'says'), [
    ('model.familly == "glm"', ('"model.familly" isn\'t something conditions know: model.id, model.family, '
                                'model.reasoning or connection.kind')),
    ('model.local', '"model.local" isn\'t something conditions know'),
    ('model.family', 'model.family alone isn\'t a condition: compare it, as in model.family == "glm"'),
    ('"glm"', '"glm" alone isn\'t a condition'),
    ('model.reasoning == "true"', 'model.reasoning is true or false: compare it with true or false'),
    ('model.family == true', 'model.family is a text: compare it with one, in quotes'),
    ('model.family = "glm"', 'compare with == (two of them)'),
    ('model.family == "glm', 'a quote (") isn\'t closed'),
    ('model.family == "glm" && model.reasoning', 'write and, or, not'),
    ('model.family == "glm" model.reasoning', '"model.reasoning" isn\'t expected after the condition'),
    ('(model.reasoning', 'a "(" isn\'t closed'),
    ('model.reasoning)', 'a ")" has no "(" before it'),
    ('model.family in "glm"', '"in" takes a list in brackets'),
    ('model.family in ["glm" "kimi"]', 'a "," is missing between the texts of the list'),
    ('model.family in ["glm", model.id]', 'a list holds texts in quotes'),
    ('model.family in ["glm"', 'a "[" isn\'t closed'),
    ('model.reasoning in ["x"]', '"in [...]" is for a name compared with texts'),
    ('model.family ==', 'the condition stops short'),
    ('', 'a condition is missing'),
])
def test_mistakes(condition, says):
    with pytest.raises(ValueError, match=None) as caught:
        parse(condition)
    assert says in str(caught.value)


@pytest.mark.parametrize(('text', 'says'), [
    ('a\n@if model.reasoning\nb', 'Line 2: this @if has no @endif'),
    ('@endif', 'Line 1: @endif without an @if before it'),
    ('@else', 'Line 1: @else without an @if before it'),
    ('@if model.reasoning\n@else\n@elif model.reasoning\n@endif', 'Line 3: @elif after the @else of its @if'),
    ('@if model.reasoning\n@else\n@else\n@endif', 'Line 3: a second @else'),
    ('@if model.reasoning\n@else model.reasoning\n@endif', 'Line 2: @else takes no condition: for one, write @elif'),
    ('@if model.reasoning\n@endif model.reasoning', 'Line 2: @endif takes no condition'),
    ('/* a note\nover two lines */\n// and one\n\n@if model.familly == "x"\n@endif', 'Line 5: "model.familly"'),
    ('@if model.reasoning\n@if model.familly\n@endif\n@endif', 'Line 2:'),  # (in a branch not taken too)
])
def test_mistakes_in_a_text(text, says):
    assert says in str(check(text))
    with pytest.raises(ConditionError) as caught:
        prepare(text, KIMI, where='Instructions (Noted)')
    assert str(caught.value).startswith('Instructions (Noted), line ')
    assert isinstance(caught.value, ModelError)  # (a request with it says so, and stops)


@pytest.mark.parametrize(('model', 'family'), [
    ('z-ai/glm-5.4', 'glm'), ('moonshotai/kimi-k2:free', 'kimi'), ('qwen3.5-4b-q6_k', 'qwen'),
    ('gemma-4-e4b-q8_0', 'gemma'), ('anthropic/claude-sonnet-4.5', 'claude'), ('openai/gpt-5', 'gpt'),
    ('openai/o3-mini', 'gpt'), ('google/gemini-3-pro', 'gemini'), ('deepseek/deepseek-v3.2', 'deepseek'),
    ('x-ai/grok-4', 'grok'), ('sao10k/l3.3-euryale-70b', 'llama'), ('meta-llama/Meta-Llama-3.1-8B-Instruct', 'llama'),
    ('mistralai/ministral-8b', 'mistral'), ('qwen/qwq-32b', 'qwen'), ('llama3.1:8b', 'llama'), ('', ''),
    ('7b-model', ''),
])
def test_families(model, family):
    assert family_of(model) == family


def test_what_a_connection_says():
    cloud = OpenRouterConnection(name='GLM', model='z-ai/glm-5.4')
    assert Facts.of(cloud) == Facts('z-ai/glm-5.4', reasoning=False, connection_kind='openrouter')  # (its default)
    assert Facts.of(cloud).family == 'glm'
    cloud.reasoning_effort = 'none'
    assert not Facts.of(cloud).reasoning
    cloud.reasoning_effort = 'high'
    assert Facts.of(cloud).reasoning and not Facts.of(cloud, background=True).reasoning  # (summaries: off)
    local = LocalConnection(name='Local', thinking=True)
    assert Facts.of(local).connection_kind == 'local' and Facts.of(local, background=True).reasoning
    assert not Facts.of(LocalConnection(name='Local')).reasoning
    server = OpenAICompatibleConnection(name='LM Studio', model='qwen/qwen3-8b')
    assert Facts.of(server) == Facts('qwen/qwen3-8b', reasoning=False, connection_kind='openai_compatible')
    assert Facts.of(None) == Facts()


def test_the_lines_not_sent():
    assert lines_not_sent(EXAMPLE, GLM) == [(6, 6), (8, 8)]
    assert lines_not_sent(EXAMPLE, QWEN) == [(4, 4), (6, 6)]
    assert lines_not_sent('a\n@if model.reasoning\nb\n/* c\nd */ e\nf\n@endif', KIMI) == [(3, 6)]
    assert lines_not_sent('@if model.familly\nb\n@endif', KIMI) == []  # (a mistake: check() says it)


def test_the_fields_find_the_same_lines():
    """comments.js colors the lines conditions.py takes as conditions."""
    if not shutil.which('node'):
        pytest.skip('node runs ui/comments.js')
    texts = [EXAMPLE, '  @IF x // c\n@elif\n@else// c\n@endif\t\n@iffy\n@Mira\n/* @if */\n/* x */ @if y\n// @if',
             'a @if b\n@if(model.reasoning)\n@ifé\n@endif/* c */']
    runner = ('globalThis.window = globalThis; require(process.argv[1]); '
              'const texts = JSON.parse(require("fs").readFileSync(0, "utf8")); '
              'process.stdout.write(JSON.stringify(texts.map((t) => window.rpDrawn(t, [])[0].split("\\n")'
              '.map((line, i) => line.includes("rp-directive") ? i + 1 : 0).filter(Boolean))));')
    out = subprocess.run(['node', '-e', runner, str(SCRIPT)], input=json.dumps(texts), capture_output=True,
                         text=True, check=True, timeout=60).stdout
    expected = [[line.number for line in lines_of(text) if not line.comments_only and DIRECTIVE.fullmatch(line.text)]
                for text in texts]
    assert json.loads(out) == expected


# --- in the requests -----------------------------------------------------------------------------------------------

def chat() -> tuple:
    character, persona = new_character('Seraphina'), new_persona('Mira')
    conversation = Conversation(title='t', character=ProfileRef.to(character), persona=ProfileRef.to(persona))
    conversation.add('user', 'Hi.')
    return conversation, character, persona


def test_in_a_reply_prompt():
    conversation, character, persona = chat()
    preset = new_preset('Per model')
    preset.instructions = EXAMPLE
    preset.prefill = '@if not model.reasoning\n{{char}} thinks first:\n@endif'
    module = preset.add_module('Combat')
    module.final_instructions = '@if connection.kind == "local"\nShort fights.\n@endif'
    settings = Settings()
    settings.format.rules = '@if model.family == "glm"\n- thoughts in ~tildes~\n@else\n- thoughts in *stars*\n@endif'
    preset.final_instructions = 'Format:\n{{format}}'
    glm = OpenRouterConnection(name='GLM', model='z-ai/glm-5.4', reasoning_effort='high')
    prompt = build_prompt(conversation, character=character, persona=persona, settings=settings, preset=preset,
                          connection=glm)
    sent = {p.kind: p.content for p in prompt.parts if p.source != 'Header'}  # (the day count: days.py)
    assert sent['instructions'] == 'Intro.\n\nGLM-specific instructions.\n\nOutro.'
    assert sent['final'] == 'Format:\n- thoughts in ~tildes~'
    assert 'prefill' not in sent and prompt.report.text_problems == []

    kimi = OpenRouterConnection(name='Kimi', model='moonshotai/kimi-k2')
    prompt = build_prompt(conversation, character=character, persona=persona, settings=settings, preset=preset,
                          connection=kimi)
    assert prompt.report.prefill == 'Seraphina thinks first:'
    assert [p.content for p in prompt.parts if p.kind == 'final' and p.source != 'Header'] == \
        ['Format:\n- thoughts in *stars*']

    preset.instructions = 'Hi.\n@if model.familly == "glm"\nGLM.\n@endif'
    prompt = build_prompt(conversation, character=character, persona=persona, settings=settings, preset=preset,
                          connection=kimi)
    assert prompt.report.text_problems == [
        ('Instructions (Per model), line 2: "model.familly" isn\'t something conditions know: model.id, '
         'model.family, model.reasoning or connection.kind')]


async def test_a_reply_with_a_mistake_isnt_sent(setup, fake_model):  # noqa: F811
    user, _, conversation, presets, preset, _ = setup
    set_prefill(presets, preset, '@if model.reasoning\nHmm.\n@endif')
    await user.open(f'/conversations/{conversation.id}')
    await send(user, 'Where am I?')
    assert fake_model.calls[-1][-2].content == 'Where am I?'  # (the fake one doesn't think: no prefill. Then the day)
    calls = len(fake_model.calls)
    set_prefill(presets, preset, '@if model.reasoning\nHmm.')
    await send(user, 'Hello?')
    assert len(fake_model.calls) == calls  # (not sent)
    await user.should_see('line 1: this @if has no @endif')
    assert any(text.startswith('No reply: Prefill (') for text in
               (getattr(e, 'text', '') for e in user.find(content='this @if has no @endif').elements))


def test_in_a_memory_request():
    modules = [('Short', '@if model.family == "qwen"\nKeep it short.\n@else\nNote everything.\n@endif'),
               ('Careful', '@if model.reasoning\nThink.\n@endif')]
    [system, _], _ = memory_request(char='S', user='M', scenario='', persona='', memory=MemoryState(),
                                    lines=['M (day 1): Hi.'], days=[1], modules=modules, facts=QWEN)
    assert '\nKeep it short.\n\nThink.\n' in system.content and 'Note everything' not in system.content
    with pytest.raises(ConditionError, match='Memory instructions of the module "Careful", line 1'):
        memory_request(char='S', user='M', scenario='', persona='', memory=MemoryState(), lines=['M (day 1): Hi.'],
                       days=[1], modules=[('Careful', '@if model.reasoning')])


async def test_in_a_summary_request(fake_model):
    [system, _] = summary_messages(['Mira: Hi.'], [], char='S', user='Mira', facts=QWEN,
                                   instructions='@if connection.kind == "local"\nOne sentence.\n@else\nA paragraph.\n@endif')
    assert system.content == 'One sentence.'
    thinker = FakeConnection(name='Fake', thinks=True)
    fake_model.summaries = ['Mira says hi.']
    await summarize(['Mira: Hi.'], [], connection=thinker, instructions='', char='S', user='Mira',
                    prefill='@if model.reasoning\nWho speaks?\n@endif')
    assert fake_model.summary_calls[-1][-1].content == 'Who speaks?'
    with pytest.raises(ModelError, match='Summary prefill .*line 1: this @if has no @endif'):
        await summarize(['Mira: Hi.'], [], connection=thinker, instructions='', char='S', user='Mira',
                        prefill='@if model.reasoning')


def test_in_the_message_format():
    settings = Settings()
    settings.format.rules = '@if connection.kind == "local"\n- plain text only\n@endif'
    assert rules_of(settings, QWEN) == '- plain text only'
    assert rules_of(settings, GLM) == DEFAULT_RULES.strip()  # (nothing left: the default ones)
    settings.format.rules = '@if model.reasoning'
    with pytest.raises(ConditionError, match='Settings › Message format, line 1'):
        rules_of(settings, GLM)


def test_the_tokens_for_a_connection():
    glm = OpenRouterConnection(name='GLM', model='z-ai/glm-5.4')
    preview = Preview(lambda: glm)
    assert prompt_stats(EXAMPLE, preview).endswith('tokens for GLM')
    assert prompt_stats(EXAMPLE, Preview(lambda: None)).endswith('tokens for no connection')
    assert prompt_stats('Plain.', preview) == '6 characters, about 2 tokens'


async def test_the_fields(tmp_path):
    connections = connection_store(tmp_path)
    glm, kimi = OpenRouterConnection(name='GLM', model='z-ai/glm-5.4'), OpenRouterConnection(name='Kimi',
                                                                                             model='moonshotai/kimi-k2')
    connections.save(glm)
    connections.save(kimi)
    store, settings = preset_store(tmp_path), SettingsStore(tmp_path)
    current = settings.load()
    current.chat.connection = ConnectionRef(id=kimi.id, name=kimi.name)
    settings.save(current)
    preset = new_preset('Per model')
    preset.instructions = EXAMPLE
    store.save(preset)
    async with user_simulation(build_root(tmp_path)) as user:
        await user.open(f'/prompts/{preset.id}')
        chooser = user.find(marker='conditions-for').elements.pop()
        assert chooser.value == kimi.id  # (the chat connection first)
        field = user.find(marker='preset-instructions').elements.pop()
        assert field.props['data-off'] == '4-4,8-8'  # (GLM's and the others' lines, greyed)
        await user.should_see('tokens for Kimi')
        chooser.set_value(glm.id)
        await user.should_see('tokens for GLM')
        field.set_value('@if model.familly == "glm"\nx\n@endif')
        await user.should_see('Line 1: "model.familly" isn\'t something conditions know')
        user.find(marker='cheat-sheet-instructions').click()  # (what goes after @if: in each field's cheat sheet)
        await user.should_see('the first word of its name: "glm", "kimi", "qwen", "claude"... ("" if it has none)')

        await user.open('/settings')
        summary = user.find(marker='compaction-instructions').elements.pop()
        summary.set_value('@if model.reasoning\nThink.\n')
        await user.should_see('Line 1: this @if has no @endif')
        user.find(marker='cheat-sheet-summary_instructions').click()
        await user.should_see('Here, conditions are about the summaries connection (Settings › Compaction), not the '
                              'chat\'s.')
