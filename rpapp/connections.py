"""Connections to AI models.

A connection holds everything needed to reach one model (where, which key,
which model, default generation settings) plus the code that calls it.
Each provider is a subclass with its own `kind`, which is written into the
JSON file so the right class is rebuilt when the file is loaded:

    Connection                         the interface the rest of the app uses
    └── OpenAIStyleConnection          shared code for /chat/completions APIs
        ├── OpenAICompatibleConnection kind="openai_compatible"  (LM Studio, Ollama, llama.cpp...)
        ├── OpenRouterConnection       kind="openrouter"
        └── LocalConnection            kind="local"  (a model run here by llama.cpp: local_models.py)

Adding a provider later:
  - if it speaks the OpenAI chat API, the existing OpenAICompatibleConnection
    probably works as is; otherwise subclass OpenAIStyleConnection and
    override _headers() / _body() for its extras,
  - for a different API (Anthropic or Gemini native, say), subclass Connection
    and implement stream() and list_models(),
  - decorate the class with @register.

Usage:

    store = connection_store('data')
    conn = OpenRouterConnection(name='DeepSeek', api_key='sk-or-...', model='deepseek/deepseek-chat')
    store.save(conn)

    conn = store.load(conn.id)
    reply = await conn.generate([Message(role='user', content='Hi!')])
    print(reply.text, reply.usage.cost)

    async for text in conn.stream([Message(role='user', content='Hi!')]):  # or piece by piece
        print(text, end='')

Which chat a call is for (SESSION): replies.py sets it for each reply and memory call, and OpenRouter
gets it as `session_id`, so it keeps sending that chat to the provider that has its start cached
("sticky routing", see https://openrouter.ai/docs/guides/best-practices/prompt-caching). Unless
"Try these providers first" is set: then OpenRouter doesn't.
"""
from __future__ import annotations

import copy
import hashlib
import json
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any, ClassVar, Literal
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, ConfigDict, Field

from . import APP_NAME
from .storage import JsonStore, StoredModel


# ---------------------------------------------------------------------------
# Small shared types
# ---------------------------------------------------------------------------

# The chat the calls being made are for, as session_for() gives it ('' = none: a test of the connection, say).
SESSION: ContextVar[str] = ContextVar('session', default='')


def session_for(conversation_id: str, kind: str = 'reply') -> str:
    """An id for a chat's calls of one kind ('reply', 'memory': their prompts start differently), that says
    nothing of the chat: a hash of its id."""
    return hashlib.sha256(f'{kind}:{conversation_id}'.encode()).hexdigest()[:32]


class Message(BaseModel):
    """One message of a conversation, in the provider-neutral form the app uses."""
    role: Literal['system', 'user', 'assistant']
    content: str


Effort = Literal['none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max']
EFFORTS: tuple[str, ...] = ('none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max')  # (the least first)


class ModelReasoning(BaseModel):
    """How a model thinks, as OpenRouter's model list says (its "reasoning": supported_efforts, default_effort,
    default_enabled, mandatory): which reasoning efforts its connection offers (ui/connection_editors.py)."""
    model: str = ''                    # the model it's about (the connection's may have changed since)
    thinks: bool = True                # False: it doesn't think (no effort to set)
    efforts: list[str] | None = None   # those it takes, the least first ('none' not among them); None: any; []: none
    default: str | None = None         # its effort unless told (None: not said)
    default_on: bool | None = None     # whether it thinks unless told (None: not said)
    mandatory: bool = False            # it always thinks: "none" is refused

    def takes(self, effort: str | None) -> bool:
        """Whether it takes this effort as it is (None, the model's default: always). Another, OpenRouter changes
        to the nearest it takes; "none", for a model that must think, fails."""
        if effort is None:
            return True
        if not self.thinks:
            return False
        if effort == 'none':
            return not self.mandatory
        return self.efforts is None or effort in self.efforts


class ModelInfo(BaseModel):
    """One entry of a provider's model list (for a model picker in the UI)."""
    id: str
    name: str = ''
    context_length: int | None = None
    reasoning: ModelReasoning | None = None  # how it thinks, where the list says (OpenRouter's); None: not known


class ModelError(Exception):
    """Calling the model failed. The message is meant to be shown to the user. `sent` and `upstream`: as a Reply's,
    when the connection keeps them (OpenRouterConnection.echo_upstream), as far as the request went."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.sent: dict[str, Any] | None = None
        self.upstream: list[UpstreamBody] = []


class Usage(BaseModel):
    """Token counts and cost of one request, as the server reports them (None: not reported)."""
    prompt_tokens: int | None = None
    completion_tokens: int | None = None   # the reply, thinking included
    cached_tokens: int | None = None       # prompt tokens read from the provider's cache (cheaper)
    reasoning_tokens: int | None = None    # of the completion tokens, those spent thinking
    cost: float | None = None              # OpenRouter: what was charged, in credits (US dollars)

    @classmethod
    def from_openai(cls, usage: dict) -> Usage:
        return cls(
            prompt_tokens=usage.get('prompt_tokens'),
            completion_tokens=usage.get('completion_tokens'),
            cached_tokens=(usage.get('prompt_tokens_details') or {}).get('cached_tokens'),
            reasoning_tokens=(usage.get('completion_tokens_details') or {}).get('reasoning_tokens'),
            cost=usage.get('cost'),
        )


class UpstreamBody(BaseModel):
    """What OpenRouter sent one of the providers it tried, as it says (its debug option, echo_upstream_body): the
    request as it passed it on, settings renamed or dropped, messages combined... Not what the provider did with it."""
    provider: str = ''
    body: Any = None


class Reply(BaseModel):
    """A whole reply, with what the server said about it."""
    text: str = ''
    reasoning: str = ''       # the model's thinking, for models that show it
    model: str = ''           # the model that actually answered (OpenRouter can route to another one)
    provider: str = ''        # OpenRouter: the company that ran it
    finish_reason: str = ''   # 'stop': finished; 'length': cut off at the max reply length; ...
    request_id: str = ''      # the server's id for the request (OpenRouter: see it in your activity)
    usage: Usage = Field(default_factory=Usage)
    # With OpenRouterConnection.echo_upstream: what the app sent OpenRouter, and what OpenRouter sent each provider
    # it tried, in turn (a fallback: more than one). Else None and none.
    sent: dict[str, Any] | None = None
    upstream: list[UpstreamBody] = Field(default_factory=list)


class GenerationParams(BaseModel):
    """Generation settings.

    None (or an empty list) means "don't send it, use the server's default".
    Only what you set is sent, so servers that don't know a parameter aren't
    bothered by it.
    """
    model_config = ConfigDict(extra='ignore', validate_assignment=True)

    max_tokens: int | None = Field(None, ge=1)
    temperature: float | None = Field(None, ge=0, le=2)
    top_p: float | None = Field(None, gt=0, le=1)
    top_k: int | None = Field(None, ge=0)
    min_p: float | None = Field(None, ge=0, le=1)
    top_a: float | None = Field(None, ge=0, le=1)
    frequency_penalty: float | None = Field(None, ge=-2, le=2)
    presence_penalty: float | None = Field(None, ge=-2, le=2)
    repetition_penalty: float | None = Field(None, gt=0, le=2)
    seed: int | None = None
    stop: list[str] = Field(default_factory=list)
    # The answer's shape, for background work (the memory: memory.py), as OpenAI-style servers take it: never a
    # connection's own setting (not saved with it)
    response_format: dict[str, Any] | None = Field(None, exclude=True)

    def values_set(self) -> dict[str, Any]:
        """Only the settings that have a value, ready to put in a request."""
        values = {k: v for k, v in self.model_dump().items() if v is not None and v != []}
        if self.response_format:
            values['response_format'] = self.response_format
        return values

    def merged(self, overrides: GenerationParams | None) -> GenerationParams:
        """A copy where every value set in `overrides` wins.

        Lets a character or a chat tweak, say, the temperature while keeping
        the connection's other defaults.
        """
        if overrides is None:
            return self
        return self.model_copy(update=overrides.values_set(), deep=True)


# ---------------------------------------------------------------------------
# Base class and registry
# ---------------------------------------------------------------------------

ContinueLast = bool | Literal['prefill']  # (Connection.generate())


class Connection(StoredModel, ABC):
    """What the rest of the app relies on, whatever the provider."""

    display_name: ClassVar[str] = 'Connection'   # shown in an "add connection" menu

    model: str = ''                   # model id, spelled the way the provider spells it
    context_window: int | None = None # in tokens; long chats are trimmed to fit. None = unknown
    # How instructions placed inside the chat (lore at a depth, final instructions) are sent.
    # Some models ignore system messages after the first one, or move them to the top: 'user' helps there.
    system_in_chat: Literal['system', 'user'] = 'system'
    # How "Extend the last reply" asks the model to go on: with a hidden instruction after the reply
    # (works with every model), or by prefill: the reply is sent as the start of the model's own message,
    # and it writes the rest (seamless, but not every model or server allows it).
    extend_method: Literal['instruction', 'prefill'] = 'instruction'
    params: GenerationParams = Field(default_factory=GenerationParams)  # this connection's defaults
    timeout: float = 300              # seconds to wait for data; local models can be slow on long prompts

    @abstractmethod
    def stream(self, messages: Sequence[Message], params: GenerationParams | None = None, *,
               client: httpx.AsyncClient | None = None) -> AsyncIterator[str]:
        """Yield the reply piece by piece as it's generated.

        `params` overrides this connection's defaults for this call only.
        Raises ModelError on failure. Stopping the iteration (or cancelling the
        task) closes the connection, which stops generation where the provider supports it.
        """

    @abstractmethod
    async def list_models(self, *, client: httpx.AsyncClient | None = None) -> list[ModelInfo]:
        """The models this connection can use. Also a handy "test connection" call."""

    async def complete(self, messages: Sequence[Message], params: GenerationParams | None = None, *,
                       client: httpx.AsyncClient | None = None) -> str:
        """The whole reply at once, text only (for summaries and other background jobs)."""
        return ''.join([piece async for piece in self.stream(messages, params, client=client)])

    async def generate(self, messages: Sequence[Message], params: GenerationParams | None = None, *,
                       client: httpx.AsyncClient | None = None, continue_last: ContinueLast = False) -> Reply:
        """The whole reply with its details (model, tokens, cost...) where the provider gives them.

        Streamed underneath, so cancelling the task closes the connection, which stops the
        generation (and its cost) at providers that support it. Subclasses can do better than this.

        `continue_last`: the last message is the model's own, unfinished: it writes the rest of it. True, its
        answer (a reply extended); 'prefill', the start of what it writes next (a prefill): of its thinking, for one
        that thinks first (thinks_first()), else of its answer. The reply is only what it adds.
        """
        return Reply(text=await self.complete(messages, params, client=client))

    def reasoning_on(self, *, background: bool = False) -> bool:
        """Whether the model thinks for its requests, as far as the app knows: it turned it on (model.reasoning in a
        prompt's conditions: conditions.py). `background`: for background work (generate_plainly())."""
        return False

    def thinks_first(self) -> bool:
        """Whether its answers start with thinking the app turned on (a local model's "Let it think"): a prefill
        then starts its thinking, not its answer (no <think> needed), and the answer has room for both."""
        return False


CONNECTION_TYPES: dict[str, type[Connection]] = {}


def register(cls: type[Connection]) -> type[Connection]:
    """Class decorator: makes a connection class loadable from its `kind`."""
    kind = cls.model_fields['kind'].default
    if kind in CONNECTION_TYPES:
        raise ValueError(f'Connection kind {kind!r} is already registered')
    CONNECTION_TYPES[kind] = cls
    return cls


def connection_from_dict(data: dict) -> Connection:
    """Rebuild a connection of the right class from its saved dict."""
    kind = data.get('kind')
    cls = CONNECTION_TYPES.get(kind)  # type: ignore[arg-type]
    if cls is None:
        raise ValueError(f'Unknown connection kind {kind!r} (known: {", ".join(CONNECTION_TYPES)})')
    return cls.model_validate(data)


def connection_store(data_dir: str | Path) -> JsonStore[Connection]:
    """The store for <data_dir>/connections/."""
    return JsonStore(Path(data_dir) / 'connections', connection_from_dict)


# ---------------------------------------------------------------------------
# OpenAI-style chat API (shared by OpenRouter and most local servers)
# ---------------------------------------------------------------------------

_STATUS_HINTS = {
    401: 'check the API key',
    402: 'the account is out of credits',
    403: 'access denied',
    404: 'check the base URL and the model name',
    408: 'the request timed out',
    429: 'rate limited, wait a bit and retry',
    502: 'the model provider is down or returned an invalid response',
    503: 'no provider is available for this model right now',
}


class OpenAIStyleConnection(Connection):
    """Shared code for servers that speak the OpenAI /chat/completions API.

    Not registered itself: use one of the subclasses below.
    """

    base_url: str = 'http://localhost:1234/v1'
    api_key: str = Field('', repr=False)  # hidden from print() and logs, still saved to the file

    # -- hooks subclasses can extend ---------------------------------------

    def _headers(self) -> dict[str, str]:
        headers = {'Content-Type': 'application/json'}
        if self.api_key:
            headers['Authorization'] = f'Bearer {self.api_key}'
        return headers

    def _keeps_bodies(self) -> bool:
        """Whether its replies keep what was sent and passed on (Reply.sent, Reply.upstream)."""
        return False

    def _body(self, messages: Sequence[Message], params: GenerationParams | None, *,
              continue_last: ContinueLast = False) -> dict[str, Any]:
        body: dict[str, Any] = {
            'messages': [m.model_dump() for m in messages],
            'stream': True,
            **self.params.merged(params).values_set(),
        }
        if self.model:  # some local servers ignore it; OpenRouter falls back to your account default
            body['model'] = self.model
        return body

    # -- the interface -----------------------------------------------------

    async def stream(self, messages: Sequence[Message], params: GenerationParams | None = None, *,
                     client: httpx.AsyncClient | None = None) -> AsyncIterator[str]:
        async for chunk in self._chunks(messages, params, client):
            for choice in chunk.get('choices') or []:
                text = (choice.get('delta') or {}).get('content')
                if text:
                    yield text

    async def generate(self, messages: Sequence[Message], params: GenerationParams | None = None, *,
                       client: httpx.AsyncClient | None = None, continue_last: ContinueLast = False) -> Reply:
        reply = Reply()
        text: list[str] = []
        thinking: list[str] = []
        body = self._body(messages, params, continue_last=continue_last)
        if self._keeps_bodies():
            reply.sent = copy.deepcopy(body)
        try:
            async for chunk in self._chunks(messages, params, client, body=body):
                debug = chunk.get('debug')
                if isinstance(debug, dict) and 'echo_upstream_body' in debug:  # (first, for each provider tried)
                    reply.upstream.append(UpstreamBody(provider=str(chunk.get('provider') or ''),
                                                       body=debug['echo_upstream_body']))
                    continue
                reply.request_id = reply.request_id or str(chunk.get('id') or '')
                reply.model = str(chunk.get('model') or reply.model)
                reply.provider = str(chunk.get('provider') or reply.provider)
                for choice in chunk.get('choices') or []:
                    delta = choice.get('delta') or {}
                    if delta.get('content'):
                        text.append(delta['content'])
                    # OpenRouter says "reasoning"; DeepSeek's own API and llama.cpp say "reasoning_content"
                    if piece := delta.get('reasoning') or delta.get('reasoning_content'):
                        thinking.append(piece)
                    if choice.get('finish_reason'):
                        reply.finish_reason = str(choice['finish_reason'])
                if isinstance(chunk.get('usage'), dict):  # usually in the last chunk
                    reply.usage = Usage.from_openai(chunk['usage'])
        except ModelError as e:  # (what was sent and passed on, as far as it went)
            e.sent, e.upstream = reply.sent, reply.upstream
            raise
        reply.text, reply.reasoning = ''.join(text), ''.join(thinking)
        return reply

    async def list_models(self, *, client: httpx.AsyncClient | None = None) -> list[ModelInfo]:
        models: list[ModelInfo] = []
        path: str | None = '/models'
        for _ in range(50):  # follow pagination links, with a safety limit
            if path is None:
                break
            async with self._request('GET', path, client) as response:
                await response.aread()
                try:
                    page = response.json()
                except ValueError as e:
                    raise ModelError(f'{response.url} did not return a model list') from e
            for m in page.get('data') or []:
                models.append(self._model_info(m))
            next_link = (page.get('links') or {}).get('next')
            path = str(response.url.join(next_link)) if next_link else None
        return sorted(models, key=lambda m: m.name.lower())

    def _model_info(self, m: dict[str, Any]) -> ModelInfo:
        """An entry of the model list, as it comes."""
        context = m.get('context_length') or (m.get('top_provider') or {}).get('context_length')
        return ModelInfo(id=m['id'], name=m.get('name') or m['id'], context_length=context)

    # -- plumbing ----------------------------------------------------------

    async def _chunks(self, messages: Sequence[Message], params: GenerationParams | None,
                      client: httpx.AsyncClient | None, *, continue_last: ContinueLast = False,
                      body: dict[str, Any] | None = None) -> AsyncIterator[dict]:
        """The decoded events of a streamed /chat/completions reply (to `body`, if given: else made here)."""
        if body is None:
            body = self._body(messages, params, continue_last=continue_last)
        async with self._request('POST', '/chat/completions', client, json=body) as response:
            async for line in response.aiter_lines():
                chunk = _parse_sse_line(line)
                if chunk is None:
                    continue
                if chunk == 'DONE':
                    return
                if 'error' in chunk:  # error after the reply had started (HTTP status is still 200)
                    raise ModelError(_error_message(chunk['error']))
                yield chunk

    @asynccontextmanager
    async def _request(self, method: str, path: str, client: httpx.AsyncClient | None,
                       **kwargs: Any) -> AsyncIterator[httpx.Response]:
        """Open a streaming request, turning every failure into a readable ModelError.

        `path` is relative to base_url ('/models'), or a full URL.
        """
        if path.startswith(('http://', 'https://')):
            url = httpx.URL(path)
        else:
            url = httpx.URL(self.base_url.rstrip('/') + '/' + path.lstrip('/'))
        timeout = httpx.Timeout(self.timeout, connect=15)
        async with _http_client(client) as http:
            try:
                async with http.stream(method, url, headers=self._headers(), timeout=timeout,
                                       **kwargs) as response:
                    if response.status_code >= 400:
                        await response.aread()
                        raise _error_from_response(response)
                    yield response
            except httpx.ConnectError as e:
                raise ModelError(f"Can't reach {self.base_url}. Is the server running and the URL right? ({e})") from e
            except httpx.TimeoutException as e:
                raise ModelError(f'No answer from {self.base_url} after {self.timeout:g} s') from e
            except httpx.HTTPError as e:
                raise ModelError(f'Connection problem with {self.base_url}: {e}') from e


@register
class OpenAICompatibleConnection(OpenAIStyleConnection):
    """Any server with an OpenAI-style chat API: LM Studio, Ollama, llama.cpp server,
    KoboldCpp, vLLM, text-generation-webui, or another cloud provider.

    Usual local base URLs: LM Studio http://localhost:1234/v1,
    Ollama http://localhost:11434/v1, llama.cpp http://localhost:8080/v1,
    KoboldCpp http://localhost:5001/v1.
    """
    kind: Literal['openai_compatible'] = 'openai_compatible'
    display_name: ClassVar[str] = 'OpenAI-compatible server'

    def _body(self, messages: Sequence[Message], params: GenerationParams | None, *,
              continue_last: ContinueLast = False) -> dict[str, Any]:
        # Ask for token counts at the end of the reply (OpenRouter always sends them).
        body = {**super()._body(messages, params), 'stream_options': {'include_usage': True}}
        if continue_last:  # vLLM's flags, also understood by llama.cpp: go on with the last message
            body.update(continue_final_message=True, add_generation_prompt=False)
        return body


# ---------------------------------------------------------------------------
# OpenRouter
# ---------------------------------------------------------------------------

class ProviderPreferences(BaseModel):
    """Which of the companies hosting a model OpenRouter may route to.

    Only values you change from the defaults are sent.
    See https://openrouter.ai/docs/features/provider-routing
    """
    model_config = ConfigDict(extra='ignore', validate_assignment=True)

    order: list[str] = Field(default_factory=list)          # provider slugs to try first, in order
    allow_fallbacks: bool = True                            # may use others when those are unavailable
    only: list[str] = Field(default_factory=list)           # use only these providers
    ignore: list[str] = Field(default_factory=list)         # never use these
    quantizations: list[str] = Field(default_factory=list)  # e.g. ["fp8", "bf16"] to avoid heavily quantized hosts
    data_collection: Literal['allow', 'deny'] = 'allow'     # "deny" skips providers that may store your prompts
    sort: Literal['price', 'throughput', 'latency'] | None = None

    def values_set(self) -> dict[str, Any]:
        defaults = type(self)().model_dump()
        return {k: v for k, v in self.model_dump().items() if v != defaults[k]}


@register
class OpenRouterConnection(OpenAIStyleConnection):
    kind: Literal['openrouter'] = 'openrouter'
    display_name: ClassVar[str] = 'OpenRouter'

    base_url: str = 'https://openrouter.ai/api/v1'
    provider: ProviderPreferences = Field(default_factory=ProviderPreferences)
    # For models that think before answering. None = the model's default.
    # The thinking text itself isn't passed on by stream(), only the answer.
    reasoning_effort: Effort | None = None
    # How its model thinks, from the model list (when picked from it, and checked again as its settings open): the
    # efforts its settings offer. For another model (typed since): not known (reasoning_info()).
    model_reasoning: ModelReasoning | None = None
    # How the app appears in your OpenRouter activity and its public rankings ('' = APP_NAME).
    app_name: str = ''
    app_url: str = ''
    # Keep what OpenRouter sends the provider (its debug option, echo_upstream_body), with what the app sent it: in
    # each reply's Details, each memory request (Reply.upstream). For a while: it's the whole prompt, twice.
    echo_upstream: bool = False

    @property
    def reasoning_info(self) -> ModelReasoning | None:
        """How its model thinks, if known (model_reasoning, if it's about this model)."""
        info = self.model_reasoning
        return info if info is not None and info.model == self.model else None

    def reasoning_on(self, *, background: bool = False) -> bool:
        # (its reasoning effort set; left to the model's default: on if the model list says so, else not known:
        # false. Background work asks for none first, which only models that must think refuse: generate_plainly())
        info = self.reasoning_info
        if info is not None and not info.thinks:
            return False
        if background:
            return info is not None and info.mandatory
        if self.reasoning_effort is None:
            return bool(info is not None and (info.mandatory or info.default_on))
        return self.reasoning_effort != 'none' or bool(info is not None and info.mandatory)

    def plain_efforts(self) -> list[str | None]:
        """The efforts background work tries, in turn, until one isn't refused (generate_plainly()): none, else as
        little as can be, else the model's default. Known: only those it takes."""
        info = self.reasoning_info
        if info is None:
            return ['none', 'minimal', None]
        if not info.thinks:
            return [None]
        if info.mandatory:
            return [info.efforts[0], None] if info.efforts else [None]
        return ['none', None]

    def _model_info(self, m: dict[str, Any]) -> ModelInfo:
        """With how it thinks: its "reasoning" (OpenRouter's docs, Reasoning Tokens); without one, it doesn't think
        (or, with "reasoning" among its supported parameters, it does, in ways not said)."""
        info = super()._model_info(m)
        said = m.get('reasoning')
        if isinstance(said, dict):
            listed = said.get('supported_efforts', [])
            efforts = None if listed is None else [e for e in EFFORTS[1:] if e in listed] \
                if isinstance(listed, list) else []
            default = said.get('default_effort')
            info.reasoning = ModelReasoning(
                model=info.id, efforts=efforts, default=default if default in EFFORTS else None,
                default_on=said['default_enabled'] if isinstance(said.get('default_enabled'), bool) else None,
                mandatory=said.get('mandatory') is True)
        elif 'reasoning' in (m.get('supported_parameters') or []):
            info.reasoning = ModelReasoning(model=info.id)
        elif isinstance(m.get('supported_parameters'), list):
            info.reasoning = ModelReasoning(model=info.id, thinks=False)
        return info

    def _headers(self) -> dict[str, str]:
        headers = super()._headers()
        headers['X-OpenRouter-Title'] = self.app_name.strip() or APP_NAME
        if self.app_url:
            headers['HTTP-Referer'] = self.app_url
        return headers

    def _keeps_bodies(self) -> bool:
        return self.echo_upstream

    def _body(self, messages: Sequence[Message], params: GenerationParams | None, *,
              continue_last: ContinueLast = False) -> dict[str, Any]:
        # (continue_last: OpenRouter needs nothing more than the model's message last, see its "assistant prefill")
        body = super()._body(messages, params)
        if prefs := self.provider.values_set():
            body['provider'] = prefs
        if 'response_format' in body:  # (only the providers that follow it: else it may be ignored)
            body['provider'] = {**body.get('provider', {}), 'require_parameters': True}
        if self.reasoning_effort:
            body['reasoning'] = {'effort': self.reasoning_effort}
        if session := SESSION.get():  # (the same provider for the chat while it has it cached: see the top)
            body['session_id'] = session
        if self.echo_upstream:  # (streamed only: the app's always are)
            body['debug'] = {'echo_upstream_body': True}
        return body


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def on_this_computer(connection: Connection) -> bool:
    """Whether it runs on this computer: a local model (local_models.py), or a server at a local address (LM Studio,
    Ollama, a llama.cpp of yours...). Two of those share its processor and memory."""
    if getattr(connection, 'kind', '') == 'local':
        return True
    host = (urlsplit(getattr(connection, 'base_url', '') or '').hostname or '').lower()
    return host in ('localhost', '::1', '0.0.0.0') or host.startswith('127.')


def wait_on_each_other(first: Connection, second: Connection) -> bool:
    """Whether requests to both, at the same time, would slow each other down: both on this computer (local
    models: one request at a time each, on the same processor), or both to the same server of their own
    (OpenAI-compatible, at one address). Not a service such as OpenRouter: it takes many at once."""
    if on_this_computer(first) and on_this_computer(second):
        return True
    return first.kind == second.kind == 'openai_compatible' and \
        getattr(first, 'base_url', '').rstrip('/') == getattr(second, 'base_url', '').rstrip('/')


async def generate_plainly(connection: Connection, messages: Sequence[Message],
                           params: GenerationParams | None = None, *, continue_last: ContinueLast = False) -> Reply:
    """A reply for background work (reformatting, summaries), with thinking turned off where it can be (OpenRouter):
    it only takes time, and the room of the answer (a reply's maximum length counts both). Models that must think
    refuse that: they're asked to think as little as they can, then as they like (known from the model list:
    straight away, OpenRouterConnection.plain_efforts()). `connection` is changed: give a
    copy. `continue_last`: the last message is the start of the answer to go on from (Connection.generate())."""
    efforts = connection.plain_efforts() if isinstance(connection, OpenRouterConnection) else [None]
    for effort in efforts:
        if isinstance(connection, OpenRouterConnection):
            connection.reasoning_effort = effort
        try:
            if continue_last:
                return await connection.generate(messages, params, continue_last=continue_last)
            return await connection.generate(messages, params)
        except ModelError as e:
            if e.status != 400 or effort == efforts[-1]:
                raise
    raise AssertionError('unreachable')


@asynccontextmanager
async def _http_client(client: httpx.AsyncClient | None) -> AsyncIterator[httpx.AsyncClient]:
    """Use the caller's client (connection reuse, tests) or a short-lived one."""
    if client is not None:
        yield client
    else:
        async with httpx.AsyncClient() as new_client:
            yield new_client


def _parse_sse_line(line: str) -> dict | Literal['DONE'] | None:
    """Decode one line of a Server-Sent Events stream. None means "nothing to do"."""
    if not line.startswith('data:'):  # blank lines, ": keep-alive comments", "event:" lines
        return None
    payload = line[5:].strip()
    if payload == '[DONE]':
        return 'DONE'
    try:
        data = json.loads(payload)
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def _error_message(error: Any) -> str:
    if not isinstance(error, dict):
        return str(error)
    message = str(error.get('message') or 'Unknown error')
    raw = (error.get('metadata') or {}).get('raw')  # OpenRouter: the provider's own message
    if raw and str(raw) not in message:
        message += f' ({str(raw)[:300]})'
    return message


def _error_from_response(response: httpx.Response) -> ModelError:
    try:
        body = response.json()
        error = body.get('error', body) if isinstance(body, dict) else body
        message = _error_message(error)
    except ValueError:
        message = response.text.strip()[:300] or response.reason_phrase
    hint = _STATUS_HINTS.get(response.status_code)
    text = f'{response.status_code}: {message}' + (f' ({hint})' if hint else '')
    return ModelError(text, status=response.status_code)


from . import local_models  # noqa: E402, F401  (registers LocalConnection)
