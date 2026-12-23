"""Comments in the texts written for the AI (comments.py): // and /* */, nested; never sent, green in their fields."""
import json
import random
import shutil
import subprocess
from pathlib import Path

import pytest
from conftest import FakeConnection
from nicegui.testing import user_simulation

from rpapp.characters import new_character
from rpapp.comments import comment_spans, has_comments, uncomment
from rpapp.compaction import DEFAULT_INSTRUCTIONS as SUMMARY_INSTRUCTIONS
from rpapp.compaction import summarize, summary_messages
from rpapp.conversations import Conversation, ProfileRef
from rpapp.lorebooks import new_lore_book
from rpapp.memory import memory_prompt
from rpapp.personas import new_persona
from rpapp.presets import EXTEND_INSTRUCTION, new_preset, preset_store
from rpapp.prompts import build_prompt
from rpapp.reformat import DEFAULT_RULES, rules_of
from rpapp.settings import Settings, SettingsStore
from rpapp.ui.app import build_root
from rpapp.ui.prompt_fields import prompt_stats

SCRIPT = Path(__file__).parent.parent / 'rpapp' / 'ui' / 'comments.js'

TAKEN_OUT = [  # (text, as it's sent)
    ('Be brief.', 'Be brief.'),
    ('Be brief. // for now', 'Be brief.'),
    ('Be brief.\t// for now', 'Be brief.'),
    ('// A note for me.\nBe brief.', 'Be brief.'),
    ('// A note for me.\n\nBe brief.', 'Be brief.'),
    ('One.\n\n// between the two\n\nTwo.', 'One.\n\nTwo.'),  # (one blank line stays, as around it)
    ('One.\n// under the first\n\nTwo.', 'One.\n\nTwo.'),
    ('One.\n\n\n// left as they were\nTwo.', 'One.\n\n\nTwo.'),
    ('a /* note */ b', 'a b'),
    ('a/* note */ b', 'a b'),
    ('said /* softly */ "hi"', 'said "hi"'),
    ('a/* note */b', 'ab'),
    ('a /* x */ b /* y */ c // z', 'a b c'),
    ('  /* indent stays */ text', '  text'),
    ('/* at the start */ text', 'text'),
    ('/* over\ntwo lines */\nText', 'Text'),
    ('Text /* from here\nto there */ goes on', 'Text goes on'),
    ('Keep /* out /* nested */ still out */ this', 'Keep this'),  # (nested, as in Rust)
    ('Keep /* out /* nested */ */ this /* again */.', 'Keep this.'),
    ('Text\n/* never closed\nall gone', 'Text\n'),
    ('a */ b', 'a */ b'),  # (no block open: text)
    ('// in a line comment, /* is just text\nText', 'Text'),
    ('/* in a block, // is just text */Text', 'Text'),
    ('/*/ still open */ after', 'after'),  # (the / of /* doesn't close it)
    ('See https://example.com/page', 'See https://example.com/page'),  # (a link stays)
    ('Open file:///home/me/notes.txt // mine', 'Open file:///home/me/notes.txt'),
    ('/* only */ // comments', ''),
    ('<think>\n// opens its thinking', '<think>\n'),  # (a prefill's line break stays)
    ('<think>\n/* opens its thinking */', '<think>\n'),
    ('In short, {{user}} // the summary starts so', 'In short, {{user}}'),
    ('a/b and a / b', 'a/b and a / b'),
    ('', ''),
]


@pytest.mark.parametrize(('text', 'sent'), TAKEN_OUT)
def test_comments_taken_out(text, sent):
    assert uncomment(text) == sent
    assert has_comments(text) == (text != sent)


def test_where_they_are():
    assert comment_spans('a // b\nc /* d /* e */ */ f') == [(2, 6), (9, 24)]
    assert comment_spans('x /* never closed') == [(2, 17)]
    assert comment_spans('https://a.b/c') == []


def fuzz() -> list[str]:
    pieces = ['/', '*', '//', '/*', '*/', 'a', ' ', '\n', ':', 'https://x', '\t']
    rng = random.Random(7)
    return [''.join(rng.choice(pieces) for _ in range(rng.randint(0, 24))) for _ in range(600)]


@pytest.mark.skipif(not shutil.which('node'), reason='node runs ui/comments.js')
def test_the_fields_find_them_as_the_requests_do():
    """ui/comments.js (the green in the fields) finds the comments where comments.py does, the ones taken out."""
    texts = [text for text, _ in TAKEN_OUT] + fuzz()
    runner = ('globalThis.window = globalThis; require(process.argv[1]); '
              'const texts = JSON.parse(require("fs").readFileSync(0, "utf8")); '
              'process.stdout.write(JSON.stringify(texts.map(window.rpCommentSpans)));')
    out = subprocess.run(['node', '-e', runner, str(SCRIPT)], input=json.dumps(texts), capture_output=True,
                         text=True, check=True, timeout=60).stdout
    assert [[tuple(s) for s in spans] for spans in json.loads(out)] == [comment_spans(t) for t in texts]


def chat() -> tuple:
    character, persona = new_character('Seraphina'), new_persona('Mira')
    conversation = Conversation(title='t', character=ProfileRef.to(character), persona=ProfileRef.to(persona))
    conversation.add('user', 'Hi.')
    return conversation, character, persona


def test_never_in_a_reply_prompt():
    conversation, character, persona = chat()
    preset = new_preset('Noted')
    preset.instructions = '// Tried "be terse": too dry.\nYou are {{char}}. /* {{user}} is new here */\n\nBe kind.'
    preset.final_instructions = 'Write the next reply. // short ones work best'
    preset.prefill = '// none for now'
    module = preset.add_module('Combat')
    module.instructions = 'Fights are short. /* was: long */'
    module.final_instructions = '/* off for now: End on a blow. */'
    prompt = build_prompt(conversation, character=character, persona=persona, settings=Settings(), preset=preset)
    sent = '\n'.join(p.content for p in prompt.parts)
    assert [p.content for p in prompt.parts if p.kind in ('instructions', 'final') and p.source != 'Day count'] == \
        ['You are Seraphina.\n\nBe kind.', 'Fights are short.', 'Write the next reply.']  # (the module's final: out)
    assert '//' not in sent and '/*' not in sent and 'too dry' not in sent
    assert not any(p.kind == 'prefill' for p in prompt.parts) and prompt.report.prefill == ''  # (only a comment)

    preset.prefill = 'In short, /* not "Briefly" */ {{char}} // nods'
    prompt = build_prompt(conversation, character=character, persona=persona, settings=Settings(), preset=preset)
    assert prompt.report.prefill == 'In short, Seraphina'

    preset.extend_instruction = '// my own, later'  # (only comments: the default one)
    prompt = build_prompt(conversation, character=character, persona=persona, settings=Settings(), preset=preset,
                          extend='instruction')
    assert [p.content for p in prompt.parts if p.kind == 'extend'] == [EXTEND_INSTRUCTION.strip()]
    preset.extend_instruction = 'Go on. // more detail?'
    prompt = build_prompt(conversation, character=character, persona=persona, settings=Settings(), preset=preset,
                          extend='instruction')
    assert [p.content for p in prompt.parts if p.kind == 'extend'] == ['Go on.']


def test_never_in_the_message_format():
    settings = Settings()
    settings.format.rules = '- narration in _underscores_ // like the books\n/* - thoughts in ~tildes~ */'
    assert rules_of(settings) == '- narration in _underscores_'
    settings.format.rules = '// all of it, later'
    assert rules_of(settings) == DEFAULT_RULES.strip()
    settings.format.rules = '- narration in _underscores_ // like the books'
    conversation, character, persona = chat()
    preset = new_preset('Formatted')
    preset.instructions = 'Follow these rules:\n{{format}}'
    prompt = build_prompt(conversation, character=character, persona=persona, settings=settings, preset=preset)
    assert prompt.parts[0].content == 'Follow these rules:\n- narration in _underscores_'


def test_never_in_a_memory_request():
    book = new_lore_book('Memories')
    messages = memory_prompt(instructions='// mine, from the forum\nNote what {{user}} learns.', char='S',
                             user='Mira', character='', persona='', book=book, lines=['Mira: Hi.'],
                             modules=['/* combat: later */', 'Note the wounds. // the module\'s'])
    system = messages[0].content
    assert system.startswith('Note what Mira learns.\n\nNote the wounds.\n\n') and '//' not in system
    only = memory_prompt(instructions='// nothing yet', char='S', user='M', character='', persona='', book=book,
                         lines=['M: Hi.'])
    assert only[0].content.startswith('You keep the memory of a long roleplay between S and M.')  # (the default)


async def test_never_in_a_summary_request(fake_model):
    [system, _] = summary_messages(['Mira: Hi.'], [], instructions='// try 2\nSum it up. /* short */', char='S',
                                   user='Mira')
    assert system.content == 'Sum it up.'
    [system, _] = summary_messages(['Mira: Hi.'], [], instructions='/* all out */', char='S', user='Mira')
    assert system.content == SUMMARY_INSTRUCTIONS.replace('{{user}}', 'Mira')  # (only comments: the default)

    connection = FakeConnection(name='Fake')
    fake_model.summaries = ['Mira says hi.']
    await summarize(['Mira: Hi.'], [], connection=connection, instructions='', char='S', user='Mira',
                    prefill='// none, for now')
    assert fake_model.summary_calls[-1][-1].role == 'user'  # (only a comment: no prefill)
    fake_model.summaries = [' says hi.']
    assert await summarize(['Mira: Hi.'], [], connection=connection, instructions='', char='S', user='Mira',
                           prefill='{{user}} // the subject first', keep_prefill=True) == 'Mira says hi.'
    assert fake_model.summary_calls[-1][-1].content == 'Mira'


def test_the_tokens_are_those_sent():
    assert prompt_stats('Be brief.') == '9 characters, about 3 tokens'
    assert prompt_stats('Be brief. // a long note that is never sent').endswith('tokens without the comments')
    assert 'about 3 tokens' in prompt_stats('Be brief. // a long note that is never sent')


def the(user, marker):
    return user.find(marker=marker).elements.pop()


async def test_the_fields_that_have_them(tmp_path):
    store, settings = preset_store(tmp_path), SettingsStore(tmp_path)
    preset = new_preset('Noted')
    preset.instructions = 'Be kind. // a long note that is never sent'
    store.save(preset)
    async with user_simulation(build_root(tmp_path)) as user:
        await user.open(f'/prompts/{preset.id}')
        assert 'rp-comments' in the(user, 'preset-instructions').classes
        assert 'rp-comments' in the(user, 'prefill').classes
        await user.should_see('tokens without the comments')
        await user.should_see('are notes for you: never sent')
        assert 'rpCommentSpans' in ''.join(user.client.head_html)  # (the green: comments.js, on every page)

        await user.open('/settings')
        for marker in ('memory-instructions', 'compaction-instructions', 'compaction-prefill', 'format-rules'):
            assert 'rp-comments' in the(user, marker).classes, marker
        the(user, 'compaction-instructions').set_value('// later, my own')
        await user.should_see('Only comments: the default instructions are used.')
        the(user, 'format-rules').set_value('/* mine, later */')
        await user.should_see('Only comments: the default format is used.')
        the(user, 'compaction-instructions').set_value('Sum it up. // mine')
        await user.should_see('Your own instructions.')
        settings.flush()
        assert settings.load().compaction.instructions == 'Sum it up. // mine'  # (kept: only requests lose them)
