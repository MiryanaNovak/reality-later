"""Conditions in prompt texts: lines for some models only.

    @if model.family == "glm"
    For GLM.
    @elif model.family in ["kimi", "deepseek"] and not model.reasoning
    For Kimi and DeepSeek, when they don't think.
    @elif model.id == "z-ai/glm-5*" or connection.kind == "local"
    ...
    @else
    For the others.
    @endif

In the same texts as comments (comments.py: what you write for the AI), and taken out with them: prepare() is what's
sent, for the request's connection (Facts.of). Comments go first, so a condition can have one (`@if ... // why`), and
a commented-out `@if` is no condition.

The lines:
- `@if`, `@elif`, `@else` and `@endif` at the start of a line (spaces before are fine), and nothing else: a line
  starting with `@Mira` is text. They nest. Those lines go, with the lines of the branches not taken, and their line
  breaks (as comment lines do: comments.joined()).
- A branch is taken if its condition is true and no branch before it in its @if was; `@else`, if none was.

The conditions, as in Python:
- What's known (Facts), about the request's model:
    model.id         the model, as its connection spells it ("z-ai/glm-5.4", "qwen3.5-4b-q6_k")
    model.family     the first word of its name (family_of(): "glm", "qwen"), "" if it has none
    model.reasoning  true when it's thinking for this request (Connection.reasoning_on(): its connection turns it on)
    connection.kind  "openrouter", "local" or "openai_compatible"
- `==`, `!=`; `in [...]` and `not in [...]`, with a list of texts; `and`, `or`, `not`; parentheses; true, false.
- Texts in quotes, "..." or '...'. `*` in one stands for anything: model.id == "z-ai/glm-5*".
- Case is ignored: in the texts compared ("GLM" is "glm"), the names and the words (True, AND, @IF).
- model.reasoning is true or false: alone (`@if model.reasoning`), or with not. The others are compared.

A mistake (a name unknown, a quote or an @if not closed, an @elif after the @else...) is never taken as false:
ConditionError says what and on which line, in the field as you write it (check()), and a request with it isn't
sent (the error is its error).
"""
from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

from .comments import Line, joined, lines_of, uncomment
from .connections import ModelError

if TYPE_CHECKING:
    from .connections import Connection

KINDS = ('openrouter', 'local', 'openai_compatible')  # connection.kind (connections.py)
NAMES = {'model.id': str, 'model.family': str, 'model.reasoning': bool, 'connection.kind': str}
EXAMPLES = {'model.id': '"z-ai/glm-5*"', 'model.family': '"glm"', 'connection.kind': '"local"'}
KNOWN = 'model.id, model.family, model.reasoning or connection.kind'

DIRECTIVE = re.compile(r'[ \t]*@(if|elif|else|endif)\b[ \t]*(.*?)[ \t]*', re.IGNORECASE | re.ASCII)  # (as comments.js)

# Names whose first word isn't their family (family_of)
FAMILIES = [
    (re.compile(r'meta-llama|l\d'), 'llama'),  # meta-llama/Meta-Llama-3.1-8B (Hugging Face); Sao10K's l3.3-euryale
    (re.compile(r'mixtral|ministral|magistral|devstral|codestral|pixtral|voxtral'), 'mistral'),
    (re.compile(r'qwq'), 'qwen'),
    (re.compile(r'o\d|chatgpt'), 'gpt'),  # OpenAI's o3, o4-mini...
]


def family_of(model_id: str) -> str:
    """The model's family: the first word of its name, after its author and before a variant ("z-ai/glm-5.4": glm,
    "qwen3.5-4b-q6_k": qwen, "moonshotai/kimi-k2:free": kimi), with a few exceptions (FAMILIES). "" if none."""
    name = model_id.strip().lower().rsplit('/', 1)[-1].split(':', 1)[0]
    for pattern, family in FAMILIES:
        if pattern.match(name):
            return family
    found = re.match(r'[a-z]+', name)
    return found.group(0) if found else ''


@dataclass(frozen=True)
class Facts:
    """What conditions know about a request (the top). Facts(): no connection: every text "", reasoning false."""
    model_id: str = ''
    reasoning: bool = False
    connection_kind: str = ''

    @classmethod
    def of(cls, connection: Connection | None, *, background: bool = False) -> Facts:
        """For a request on this connection. `background`: for background work (summaries, reformatting), where
        thinking is turned off if it can be (connections.generate_plainly())."""
        if connection is None:
            return cls()
        return cls(model_id=connection.model, reasoning=connection.reasoning_on(background=background),
                   connection_kind=connection.kind)

    @property
    def family(self) -> str:
        return family_of(self.model_id)

    def value(self, name: str) -> str | bool:
        return {'model.id': self.model_id, 'model.family': self.family, 'model.reasoning': self.reasoning,
                'connection.kind': self.connection_kind}[name]


class ConditionError(ModelError):
    """A mistake in a text's conditions: what, and where. As a ModelError, a request with it says so and stops."""

    def __init__(self, problem: str, line: int = 0, where: str = '') -> None:
        self.problem, self.line, self.where = problem, line, where
        place = f'line {line}' if line else ''
        if where:
            place = f'{where}, {place}' if place else where
        super().__init__(f'{place[:1].upper()}{place[1:]}: {problem}' if place else problem)

    def at(self, where: str) -> ConditionError:
        """The same, saying which text it's in ("Instructions (Noted)")."""
        return ConditionError(self.problem, self.line, where)


# -- the conditions ------------------------------------------------------------------------------------------------

TOKEN = re.compile(r'''[ \t]*(?:(?P<text>"[^"]*"|'[^']*')|(?P<sign>==|!=|[()\[\],])|(?P<word>[A-Za-z_][\w.]*)'''
                   r'''|(?P<other>\S))''')
WORDS = ('and', 'or', 'not', 'in', 'true', 'false')


@dataclass(frozen=True)
class _Token:
    kind: str   # 'text', 'sign', 'word', 'name', 'end'
    value: str  # (a text without its quotes; a word or name in lowercase)
    shown: str  # as written


@dataclass(frozen=True)
class _Node:
    type: type           # bool or str
    get: Callable[[Facts], str | bool]
    name: str = ''       # a name alone (model.family)
    text: str | None = None  # a text alone, as written in quotes ("glm*")


def _tokens(condition: str) -> list[_Token]:
    tokens, at = [], 0
    while at < len(condition):
        found = TOKEN.match(condition, at)
        if found is None:  # (only spaces left)
            break
        at = found.end()
        if (text := found.group('text')) is not None:
            tokens.append(_Token('text', text[1:-1], text))
        elif sign := found.group('sign'):
            tokens.append(_Token('sign', sign, sign))
        elif word := found.group('word'):
            lower = word.lower()
            if lower in WORDS:
                tokens.append(_Token('word', lower, word))
            elif lower in NAMES:
                tokens.append(_Token('name', lower, word))
            else:
                raise ValueError(f'"{word}" isn\'t something conditions know: {KNOWN}')
        else:
            other = found.group('other')
            if other in '"\'':
                raise ValueError(f'a quote ({other}) isn\'t closed')
            if other == '=':
                raise ValueError('compare with == (two of them)')
            if other in '&|!':
                raise ValueError('write and, or, not')
            raise ValueError(f'"{other}" isn\'t understood here')
    return [*tokens, _Token('end', '', '')]


def _matcher(pattern: str) -> Callable[[str], bool]:
    """A text compared with this one: case ignored, * for anything."""
    if '*' not in pattern:
        wanted = pattern.casefold()
        return lambda value: value.casefold() == wanted
    expression = re.compile('.*'.join(re.escape(piece) for piece in pattern.split('*')), re.IGNORECASE | re.DOTALL)
    return lambda value: expression.fullmatch(value) is not None


class _Parser:
    def __init__(self, condition: str) -> None:
        self.tokens = _tokens(condition)
        self.at = 0

    @property
    def next(self) -> _Token:
        return self.tokens[self.at]

    def take(self) -> _Token:
        token = self.tokens[self.at]
        self.at += 1
        return token

    def is_(self, kind: str, value: str) -> bool:
        return self.next.kind == kind and self.next.value == value

    def condition(self) -> Callable[[Facts], bool]:
        if self.next.kind == 'end':
            raise ValueError('a condition is missing, as in model.family == "glm"')
        node = self.either()
        if (token := self.next).kind != 'end':
            if token.kind == 'sign' and token.value == ')':
                raise ValueError('a ")" has no "(" before it')
            raise ValueError(f'"{token.shown}" isn\'t expected after the condition (an "and" or "or" missing?)')
        return self.boolean(node).get  # type: ignore[return-value]

    def boolean(self, node: _Node) -> _Node:
        """A node that must be true or false."""
        if node.type is bool:
            return node
        if node.name:
            raise ValueError(f'{node.name} alone isn\'t a condition: compare it, as in '
                             f'{node.name} == {EXAMPLES[node.name]}')
        raise ValueError(f'"{node.text}" alone isn\'t a condition: compare a name with it, as in '
                         f'model.family == "{node.text}"')

    def either(self) -> _Node:
        node = self.both()
        while self.is_('word', 'or'):
            self.take()
            left, right = self.boolean(node), self.boolean(self.both())
            node = _Node(bool, lambda facts, a=left.get, b=right.get: bool(a(facts) or b(facts)))
        return node

    def both(self) -> _Node:
        node = self.negated()
        while self.is_('word', 'and'):
            self.take()
            left, right = self.boolean(node), self.boolean(self.negated())
            node = _Node(bool, lambda facts, a=left.get, b=right.get: bool(a(facts) and b(facts)))
        return node

    def negated(self) -> _Node:
        if self.is_('word', 'not'):
            self.take()
            inner = self.boolean(self.negated())
            return _Node(bool, lambda facts, a=inner.get: not a(facts))
        return self.comparison()

    def comparison(self) -> _Node:
        left = self.operand()
        if self.next.kind == 'sign' and self.next.value in ('==', '!='):
            sign = self.take().value
            right = self.operand()
            if left.type is not right.type:
                named = left.name or right.name
                if named and NAMES[named] is bool:
                    raise ValueError(f'{named} is true or false: compare it with true or false, without quotes, or '
                                     'write it alone')
                if named:
                    raise ValueError(f'{named} is a text: compare it with one, in quotes, as in '
                                     f'{named} == {EXAMPLES[named]}')
                raise ValueError('true or false can\'t be compared with a text')
            same = self.same(left, right)
            return _Node(bool, same if sign == '==' else (lambda facts, s=same: not s(facts)))
        negate = False
        if self.is_('word', 'not') and self.tokens[self.at + 1].kind == 'word' and self.tokens[self.at + 1].value == 'in':
            self.take()
            negate = True
        if self.is_('word', 'in'):
            self.take()
            if left.type is not str:
                raise ValueError('"in [...]" is for a name compared with texts, as in '
                                 'model.family in ["glm", "kimi"]')
            matchers = [_matcher(text) for text in self.texts()]
            get = left.get
            found: Callable[[Facts], bool] = lambda facts: any(m(str(get(facts))) for m in matchers)
            return _Node(bool, (lambda facts: not found(facts)) if negate else found)
        return left

    def same(self, left: _Node, right: _Node) -> Callable[[Facts], bool]:
        if left.type is bool:
            return lambda facts: left.get(facts) == right.get(facts)
        if right.text is not None and '*' in right.text:
            match, value = _matcher(right.text), left.get
        elif left.text is not None and '*' in left.text:
            match, value = _matcher(left.text), right.get
        else:
            return lambda facts: str(left.get(facts)).casefold() == str(right.get(facts)).casefold()
        return lambda facts: match(str(value(facts)))

    def texts(self) -> list[str]:
        if not self.is_('sign', '['):
            raise ValueError('"in" takes a list in brackets, as in ["glm", "kimi"]')
        self.take()
        texts: list[str] = []
        while not self.is_('sign', ']'):
            token = self.take()
            if token.kind == 'end':
                raise ValueError('a "[" isn\'t closed')
            if token.kind != 'text':
                raise ValueError(f'a list holds texts in quotes, not "{token.shown}"')
            texts.append(token.value)
            if self.is_('sign', ','):
                self.take()
            elif not self.is_('sign', ']'):
                raise ValueError('a "," is missing between the texts of the list' if self.next.kind == 'text'
                                 else 'a "[" isn\'t closed')
        self.take()
        return texts

    def operand(self) -> _Node:
        token = self.take()
        if token.kind == 'sign' and token.value == '(':
            node = self.either()
            if not self.is_('sign', ')'):
                raise ValueError('a "(" isn\'t closed')
            self.take()
            return node
        if token.kind == 'text':
            return _Node(str, lambda facts, v=token.value: v, text=token.value)
        if token.kind == 'name':
            return _Node(NAMES[token.value], lambda facts, n=token.value: facts.value(n), name=token.value)
        if token.kind == 'word' and token.value in ('true', 'false'):
            return _Node(bool, lambda facts, v=token.value == 'true': v)
        if token.kind == 'end':
            raise ValueError('the condition stops short: something is missing at its end')
        raise ValueError(f'"{token.shown}" isn\'t expected there')


def parse(condition: str) -> Callable[[Facts], bool]:
    """A condition (what follows @if or @elif): true or false for a request's facts. ValueError if it's wrong."""
    return _Parser(condition).condition()


# -- the texts ----------------------------------------------------------------------------------------------------

@dataclass
class _Open:
    """An @if being read."""
    line: int        # its line, for messages
    outer: bool      # whether the text around it is sent
    taken: bool      # a branch of it is (or, outside, would be)
    has_else: bool = False


def _chosen(lines: Sequence[Line], facts: Facts) -> list[bool]:
    """Which lines are sent: neither a condition's line nor in a branch not taken (ConditionError: a mistake)."""
    sent: list[bool] = []
    opened: list[_Open] = []
    on = True  # the lines here are sent
    for line in lines:
        directive = None if line.comments_only else DIRECTIVE.fullmatch(line.text)
        if directive is None:
            sent.append(on and not line.comments_only)
            continue
        sent.append(False)
        word, rest = directive.group(1).lower(), directive.group(2)
        try:
            if word in ('if', 'elif'):
                test = parse(rest)  # (read even in a branch not taken: a mistake shows wherever it is)
            elif rest:
                raise ValueError(f'@{word} takes no condition' + (': for one, write @elif' if word == 'else' else ''))
            if word == 'if':
                taken = on and test(facts)
                opened.append(_Open(line.number, outer=on, taken=taken))
                on = taken
                continue
            if not opened:
                raise ValueError(f'@{word} without an @if before it')
            current = opened[-1]
            if word == 'endif':
                opened.pop()
                on = current.outer
            elif current.has_else:
                raise ValueError(f'@{word} after the @else of its @if' if word == 'elif' else 'a second @else')
            elif word == 'elif':
                on = current.outer and not current.taken and test(facts)
                current.taken = current.taken or on
            else:
                current.has_else = True
                on = current.outer and not current.taken
                current.taken = True
        except ValueError as e:
            raise ConditionError(str(e), line.number) from None
    if opened:
        raise ConditionError('this @if has no @endif', opened[-1].line)
    return sent


def has_conditions(text: str) -> bool:
    return '@' in text and any(not line.comments_only and DIRECTIVE.fullmatch(line.text) for line in lines_of(text))


def prepare(text: str, facts: Facts, *, where: str = '') -> str:
    """The text as it's sent for these facts: without its comments, and with only the branches of its conditions
    taken. ConditionError (saying `where`, as "Instructions (Noted)") if a condition is wrong."""
    if '@' not in text:
        return uncomment(text)
    lines = lines_of(text)
    try:
        sent = _chosen(lines, facts)
    except ConditionError as e:
        raise e.at(where) if where else e from None
    return joined(lines, lambda index, _: sent[index])


def check(text: str) -> ConditionError | None:
    """The text's first mistake, if it has one (for its field: they're the same for every request)."""
    if '@' not in text:
        return None
    try:
        _chosen(lines_of(text), Facts())
    except ConditionError as e:
        return e
    return None


def lines_not_sent(text: str, facts: Facts) -> list[tuple[int, int]]:
    """The lines (first, last: as you wrote them, from 1) of the branches these facts don't take, for their field to
    show them so; none if a condition is wrong (check() says what)."""
    if '@' not in text:
        return []
    lines = lines_of(text)
    try:
        sent = _chosen(lines, facts)
    except ConditionError:
        return []
    ranges: list[tuple[int, int]] = []
    ends = [line.number for line in lines[1:]] + [text.count('\n') + 2]
    for line, is_sent, end in zip(lines, sent, ends):
        if is_sent or line.comments_only or DIRECTIVE.fullmatch(line.text):
            continue
        if ranges and ranges[-1][1] == line.number - 1:
            ranges[-1] = (ranges[-1][0], end - 1)
        else:
            ranges.append((line.number, end - 1))
    return ranges
