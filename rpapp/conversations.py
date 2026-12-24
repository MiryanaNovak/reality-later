"""Conversations: a chat between one of your personas and a character.

    data/conversations/chat-of-30-oct-2026-22-50-3f9a2c.json
    {
      "id": "chat-of-30-oct-2026-22-50-3f9a2c",
      "title": "Chat of 30 Oct 2026, 22:50",
      "character": {"id": "seraphina-bd14eb", "title": "Seraphina (forest guardian)"},
      "persona": {"id": "mira-abc51b", "title": "Mira, wandering healer"},
      "created_at": "2026-10-30T21:50:12.345678Z",
      "updated_at": "2026-10-30T21:50:12.345678Z",
      "connection": null,                        <- its own (⋮ › Settings), instead of its character's or
      "prompt": null,                               Settings' (see chat_setup.py; as on characters.py)
      "modules": {"a1b2c3d4": false},            <- its prompt's modules it turned on or off (presets.py)
      "messages": [
        {"id": "a1b2c3d4e5f6", "role": "assistant", "greeting": true,
         "content": "*Seraphina kneels beside you...*",
         "alternatives": ["*Seraphina kneels...*", "*The door creaks...*"], "alternative": 0, ...},
        {"id": "0f1e2d3c4b5a", "role": "user", "content": "Where am I?", ...}
      ]
    }

The title is the date and time the chat started, until you rename it (ConversationStore.rename).

The character and persona are referenced by id, with their title remembered,
like lore books: if one is deleted, the conversation can still say which.

The persona can be changed while the chat goes on (the chat's ⋮ › Change persona: change_persona): what's
written stays as it is. While the greeting is the only message, it's written again for the new persona.

The first message is the character's greeting. While it's the only message,
you can switch between the character's first messages (its "alternatives");
after that it's fixed. It can't be deleted.

The AI's last reply can have alternatives too: other replies to the same
message, asked for with > under it. They're kept until you reply, then the one
shown stays; the others are kept in the file but no longer offered. Placeholders like {{user}} are
filled in when the conversation starts, so messages are stored as shown.

What goes with a message but is too big for the conversation file is stored
apart, one file per message, so the conversation file stays small however
long the chat gets:

    data/conversations/prompts/<conversation id>/<message id>.json   the prompt sent after one of
                                                                    your messages (prompts.py)
    data/conversations/replies/<conversation id>/<message id>.json   the details of an AI reply, one per
                                                                    version: model, tokens, cost, thinking
                                                                    (replies.py)

and a chat's memory, step by step (memory.py), and the summaries of its older messages (compaction.py):

    data/conversations/memory/<conversation id>.json
    data/conversations/memory-requests/<conversation id>/<request id>.json   its last requests, as they were
                                                                            sent and answered
    data/conversations/summaries/<conversation id>.json

(data/conversations/memories/ held the memory before it: no longer read, deleted with its chat.)

A chat can be forked at one of the AI's replies (ConversationStore.fork): copied up to and including that
reply, as a chat of its own titled "<title> (fork)", with the files of its messages, its own connection, prompt
and modules (a copy: changing either chat's leaves the other's as it is), and its memory as far as it had read
those messages (memory.py), with the requests that memory came from. The messages keep their ids.
"""
from __future__ import annotations

import re
import secrets
import shutil
from collections import Counter
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar, Generic, Literal, TypeVar

from pydantic import BaseModel, Field

from .macros import fill
from .profiles import Profile
from .settings import ConnectionRef, PromptChoice
from .storage import JsonStore, StoredModel, new_id

if TYPE_CHECKING:
    from .characters import Character
    from .memory import MemoryRequest


def now() -> datetime:
    return datetime.now(timezone.utc)


class ProfileRef(BaseModel):
    """A link to a character or persona: its id, plus its title as it was last seen."""
    id: str
    title: str

    @classmethod
    def to(cls, profile: Profile) -> ProfileRef:
        return cls(id=profile.id, title=profile.title)


TITLE_MAX = 200  # characters
_FORK = re.compile(r' \(fork(?: \d+)?\)$')  # the end of a fork's title: " (fork)", " (fork 2)"...


def new_message_id() -> str:
    return secrets.token_hex(6)


class ChatMessage(BaseModel):
    id: str = Field(default_factory=new_message_id)
    role: Literal['user', 'assistant', 'system']
    content: str
    created_at: datetime = Field(default_factory=now)
    edited_at: datetime | None = None
    greeting: bool = False  # the character's first message: can't be deleted
    # Versions to choose from: the character's first messages for the greeting, the replies written so far
    # for an AI reply. Empty when there's only one (the content).
    alternatives: list[str] = Field(default_factory=list)
    alternative: int = 0    # which of them is shown

    @property
    def versions(self) -> int:
        """How many versions there are to choose from (1 without alternatives)."""
        return len(self.alternatives) or 1


class Conversation(StoredModel):
    label_field: ClassVar[str] = 'title'

    title: str = 'New chat'
    name: str = Field('', exclude=True)  # from StoredModel; a conversation has no name of its own
    character: ProfileRef
    persona: ProfileRef
    created_at: datetime = Field(default_factory=now)
    updated_at: datetime = Field(default_factory=now)
    # Its own connection and prompt, instead of its character's or Settings' (None: those). See chat_setup.py.
    connection: ConnectionRef | None = None
    prompt: PromptChoice | None = None
    # The prompt's modules it turned on (True) or off, by id; the others are as their prompt sets them (presets.py)
    modules: dict[str, bool] = Field(default_factory=dict)
    messages: list[ChatMessage] = Field(default_factory=list)

    def touch(self) -> None:
        """Mark the conversation as just updated (moves it to the top of the list)."""
        self.updated_at = now()

    # -- messages ------------------------------------------------------------------

    def message(self, message_id: str) -> ChatMessage | None:
        return next((m for m in self.messages if m.id == message_id), None)

    def add(self, role: Literal['user', 'assistant'], content: str) -> ChatMessage:
        message = ChatMessage(role=role, content=content)
        self.messages = [*self.messages, message]
        self.touch()
        return message

    def edit(self, message_id: str, content: str) -> ChatMessage:
        message = self._find(message_id)
        message.content = content
        message.edited_at = now()
        if message.alternatives:  # keep the edit if you switch away and back
            message.alternatives[message.alternative] = content
        self.touch()
        return message

    def delete_from(self, message_id: str) -> list[ChatMessage]:
        """Delete this message and every message after it. Returns what was deleted."""
        message = self._find(message_id)
        if message.greeting:
            raise ValueError("The character's first message can't be deleted")
        index = self.messages.index(message)
        deleted = self.messages[index:]
        self.messages = self.messages[:index]
        self.touch()
        return deleted

    @property
    def can_choose_greeting(self) -> bool:
        """True while the greeting is the only message and there's more than one to choose from."""
        return len(self.messages) == 1 and self.messages[0].greeting and len(self.messages[0].alternatives) > 1

    def choose_greeting(self, step: int) -> ChatMessage:
        """Show the next (step=1) or previous (step=-1) first message."""
        if not self.can_choose_greeting:
            raise ValueError('The first message can only be changed before the chat goes on')
        greeting = self.messages[0]
        greeting.alternative = (greeting.alternative + step) % len(greeting.alternatives)
        greeting.content = greeting.alternatives[greeting.alternative]
        return greeting

    @property
    def can_change_reply(self) -> bool:
        """True when the last message is a reply of the AI: you can ask for another, or go back to one."""
        return bool(self.messages) and self.messages[-1].role == 'assistant' and not self.messages[-1].greeting

    def choose_reply(self, index: int) -> ChatMessage:
        """Show the last reply's version `index` (counted from 0)."""
        if not self.can_change_reply:
            raise ValueError('Only the last reply of the AI can be changed')
        reply = self.messages[-1]
        if not 0 <= index < reply.versions:
            raise IndexError(f'There are {reply.versions} versions of this reply')
        if reply.alternatives:
            reply.alternative = index
            reply.content = reply.alternatives[index]
        return reply

    def add_version(self, message_id: str, content: str) -> ChatMessage:
        """Add another version of a reply, and show it."""
        message = self._find(message_id)
        if not message.alternatives:
            message.alternatives = [message.content]
        message.alternatives.append(content)
        message.alternative = len(message.alternatives) - 1
        message.content = content
        message.edited_at = None  # the edit, if any, was of another version
        self.touch()
        return message

    def _find(self, message_id: str) -> ChatMessage:
        message = self.message(message_id)
        if message is None:
            raise KeyError(f'No message {message_id!r} in this conversation')
        return message


Field_ = Literal['character', 'persona']


S = TypeVar('S', bound=StoredModel)


class MessageFiles(Generic[S]):
    """Files kept for some messages, one folder per conversation: <folder>/<conversation id>/<message id>.json."""

    def __init__(self, folder: str | Path, load: Callable[[dict], S]) -> None:
        self.folder = Path(folder)
        self._load = load

    def _store(self, conversation_id: str) -> JsonStore[S]:
        return JsonStore(self.folder / conversation_id, self._load)

    def save(self, conversation_id: str, message_id: str, item: S) -> None:
        self._store(conversation_id).save(item.model_copy(update={'id': message_id}))

    def get(self, conversation_id: str, message_id: str) -> S | None:
        if not (self.folder / conversation_id).is_dir():
            return None
        try:
            return self._store(conversation_id).get(message_id)
        except ValueError:
            return None

    def delete(self, conversation_id: str, message_ids: list[str]) -> None:
        if not (self.folder / conversation_id).is_dir():
            return
        store = self._store(conversation_id)
        for message_id in message_ids:
            store.delete(message_id)

    def ids(self, conversation_id: str) -> list[str]:
        """Those there are, for the conversation."""
        folder = self.folder / conversation_id
        return sorted(p.stem for p in folder.glob('*.json')) if folder.is_dir() else []

    def copy(self, from_id: str, to_id: str, message_ids: list[str]) -> None:
        """Copy some messages' files to another conversation."""
        for message_id in message_ids:
            item = self.get(from_id, message_id)
            if item is not None:
                self.save(to_id, message_id, item)

    def delete_conversation(self, conversation_id: str) -> None:
        folder = self.folder / conversation_id
        if folder.is_dir() and folder.resolve().parent == self.folder.resolve():
            shutil.rmtree(folder)


def _names(character: Character, persona: Profile | None, title: str = '') -> dict:
    """What a greeting's placeholders stand for (macros.fill): the character's name, and the persona's (`title`
    when there's no persona: deleted), with its pronouns."""
    user = (persona.name or persona.title) if persona is not None else title
    return {'char': character.name or character.title, 'user': user,
            'pronouns': getattr(persona, 'pronoun_forms', None)}  # (a persona's: macros.py)


def _greetings(character: Character, names: dict) -> list[str]:
    """The character's first messages, as a chat with these names starts with them."""
    return [fill(text, **names) for text in getattr(character, 'first_messages', []) if text.strip()]


def _greet_again(greeting: ChatMessage, again: dict[str, str]) -> None:
    """The greeting's versions written again: each one that's in `again` (as it was written: {old: new})."""
    if greeting.alternatives:
        shown = greeting.content == greeting.alternatives[greeting.alternative]
        greeting.alternatives = [again.get(text, text) for text in greeting.alternatives]
        greeting.content = greeting.alternatives[greeting.alternative] if shown else \
            again.get(greeting.content, greeting.content)
    else:
        greeting.content = again.get(greeting.content, greeting.content)


class ConversationStore(JsonStore[Conversation]):
    """Conversations in <data_dir>/conversations/."""

    def __init__(self, data_dir: str | Path) -> None:
        super().__init__(Path(data_dir) / 'conversations', Conversation.model_validate)
        from .prompts import Prompt  # here to avoid circular imports
        from .replies import ReplyRecord
        from .memory import FOLDER, OLD_FOLDER, REQUESTS_FOLDER, MemoryRequest, MemoryStore
        from .compaction import SummaryRequest, SummaryStore
        self.prompts: MessageFiles[Prompt] = MessageFiles(self.folder / 'prompts', Prompt.model_validate)
        self.replies: MessageFiles[ReplyRecord] = MessageFiles(self.folder / 'replies', ReplyRecord.model_validate)
        self.memories = MemoryStore(self.folder / FOLDER)
        self._old_memories = self.folder / OLD_FOLDER  # (the memory before it: only deleted with its chat)
        # the memory's last requests (memory.MemoryRequest), by when they were made
        self.memory_requests: MessageFiles[MemoryRequest] = MessageFiles(self.folder / REQUESTS_FOLDER,
                                                                         MemoryRequest.model_validate)
        self.summaries = SummaryStore(self.folder / 'summaries')
        # how each summary was last asked for (compaction.SummaryRequest), by its exchange's fingerprint
        self.summary_requests: MessageFiles[SummaryRequest] = MessageFiles(self.folder / 'summary-requests',
                                                                           SummaryRequest.model_validate)

    def delete_message_files(self, conversation_id: str, message_ids: list[str]) -> None:
        """After deleting messages: delete their prompts and reply details, undo what the memory learnt from them,
        and delete the memory's requests that read them."""
        self.prompts.delete(conversation_id, message_ids)
        self.replies.delete(conversation_id, message_ids)
        self.memories.forget(conversation_id, message_ids)
        deleted = set(message_ids)
        self.memory_requests.delete(conversation_id, [r.id for r in self.memory_requests_of(conversation_id)
                                                      if deleted.intersection(r.reading)])

    def keep_memory_request(self, conversation_id: str, request: MemoryRequest) -> None:
        """Save one of the memory's requests; only the last memory.KEEP_REQUESTS are kept."""
        from .memory import KEEP_REQUESTS
        self.memory_requests.save(conversation_id, request.id, request)
        self.memory_requests.delete(conversation_id, self.memory_requests.ids(conversation_id)[:-KEEP_REQUESTS])

    def memory_requests_of(self, conversation_id: str) -> list[MemoryRequest]:
        """The memory's requests kept for the conversation, the newest first (those whose files can be read)."""
        ids = reversed(self.memory_requests.ids(conversation_id))
        return [r for i in ids if (r := self.memory_requests.get(conversation_id, i)) is not None]

    def start(self, character: Character, persona: Profile) -> Conversation:
        """Create and save a new conversation, opening with the character's first message(s)."""
        conversation = self.new(character, persona)
        self.save(conversation)
        return conversation

    def new(self, character: Character, persona: Profile) -> Conversation:
        """A new conversation, opening with the character's first message(s), not saved yet (start() saves it)."""
        started = now().astimezone()  # this computer's time zone, for the title
        conversation = Conversation(
            title=f'Chat of {started.day} {started:%b %Y, %H:%M}',
            character=ProfileRef.to(character),
            persona=ProfileRef.to(persona),
        )
        greetings = _greetings(character, _names(character, persona))
        if greetings:
            conversation.messages = [ChatMessage(role='assistant', content=greetings[0], greeting=True,
                                                 alternatives=greetings if len(greetings) > 1 else [])]
        return conversation

    def delete(self, item_id: str) -> None:
        from .vector_files import delete_vectors
        super().delete(item_id)
        self.prompts.delete_conversation(item_id)
        self.replies.delete_conversation(item_id)
        self.memories.delete(item_id)
        (self._old_memories / f'{item_id}.json').unlink(missing_ok=True)
        self.memory_requests.delete_conversation(item_id)
        self.summaries.delete(item_id)
        self.summary_requests.delete_conversation(item_id)
        delete_vectors(self.folder.parent, 'memories', item_id)  # (vector search's, from before: vector_files.py)

    def pictures_used(self, names: set[str]) -> set[str]:
        """Of these picture files (a character's), those a conversation shows: its greeting's, from the
        character's when it started. They're kept for it, even once the greeting is edited or the character
        deleted (profiles.py). A conversation's file that can't be read: all of them kept."""
        self.flush()
        found: set[str] = set()
        for path in self.folder.glob('*.json'):
            try:
                text = path.read_text(encoding='utf-8')
            except (OSError, UnicodeDecodeError):
                return set(names)
            found |= {name for name in names - found if f'picture:{name}' in text}
            if found == names:
                break
        return found

    def fork(self, conversation_id: str, message_id: str) -> Conversation:
        """Copy the conversation up to and including one of the AI's replies (not the greeting) as a new one, saved
        and returned: with its messages' files, and its memory as far as it had read them (memory.py).
        KeyError if the conversation or the message is gone; ValueError if the message isn't one of the AI's
        replies."""
        self.flush()
        original = self.get(conversation_id)
        message = original.message(message_id) if original is not None else None
        if original is None or message is None:
            raise KeyError(f'No message {message_id!r} in the conversation {conversation_id!r}')
        if message.role != 'assistant' or message.greeting:
            raise ValueError('A chat can only be forked at one of the AI\'s replies')
        messages = original.messages[:original.messages.index(message) + 1]
        title = self.fork_title(original.title)
        started = now()
        fork = original.model_copy(update={'id': new_id(title), 'title': title, 'created_at': started,
                                           'updated_at': started, 'messages': []}, deep=True)
        fork.messages = [m.model_copy(deep=True) for m in messages]
        ids = [m.id for m in messages]
        self.prompts.copy(original.id, fork.id, ids)
        self.replies.copy(original.id, fork.id, ids)
        self.summaries.copy(original.id, fork.id)  # (by their exchanges' text: those it has are good)
        self.summary_requests.copy(original.id, fork.id, self.summary_requests.ids(original.id))
        if self.memories.exists(original.id):
            self.memories.flush()
            memory = self.memories.get(original.id).until(ids, new_id=fork.id)
            self.memories.save(memory)
            self.memory_requests.copy(original.id, fork.id, [step.request for step in memory.steps if step.request])
        self.save(fork)  # (last: until then, it isn't listed)
        return fork

    def fork_title(self, title: str) -> str:
        """A fork's title: "<title> (fork)", or (fork 2), (fork 3)... when that's taken."""
        base = _FORK.sub('', title)
        taken = {c.title for c in self.list()}
        number = 1
        while True:
            end = ' (fork)' if number == 1 else f' (fork {number})'
            fork = base[:TITLE_MAX - len(end)].rstrip() + end
            if fork not in taken:
                return fork
            number += 1

    def change_persona(self, conversation_id: str, persona: Profile, *, character: Character | None,
                       was: Profile | None) -> Conversation:
        """You, as another persona in this chat from now on: saved right away. While the chat is only its greeting,
        the greeting is written again for the new persona (its {{user}} and pronouns), each version that's still as
        the character's first message made it for the one it `was` (None: deleted, its title stands for its name);
        not one you edited. Messages after it stay as they're written. KeyError if the chat is gone."""
        conversation = self.get(conversation_id)
        if conversation is None:
            raise KeyError(f'No conversation {conversation_id!r}')
        messages = conversation.messages
        if character is not None and len(messages) == 1 and messages[0].greeting:
            old = _greetings(character, _names(character, was, conversation.persona.title))
            new = _greetings(character, _names(character, persona))
            _greet_again(messages[0], dict(zip(old, new)))
        conversation.persona = ProfileRef.to(persona)
        self.save(conversation)
        return conversation

    def rename(self, conversation_id: str, title: str) -> Conversation:
        """Give the conversation another title, saved right away. It doesn't count as an update: the chat
        keeps its place among the recent ones. Raises ValueError for an empty title, KeyError if it's gone."""
        title = ' '.join(title.split())[:TITLE_MAX].strip()
        if not title:
            raise ValueError('The conversation needs a name')
        conversation = self.get(conversation_id)
        if conversation is None:
            raise KeyError(f'No conversation {conversation_id!r}')
        conversation.title = title
        self.save(conversation)
        return conversation

    def choose(self, conversation_id: str, *, connection: ConnectionRef | None,
               prompt: PromptChoice | None, modules: dict[str, bool] | None = None) -> Conversation:
        """Give the conversation its own connection and prompt (None: its character's, or Settings'), and the
        modules it turned on or off (None: as they were), saved right away. Like a new title, it doesn't count as
        an update. KeyError if it's gone."""
        conversation = self.get(conversation_id)
        if conversation is None:
            raise KeyError(f'No conversation {conversation_id!r}')
        conversation.connection, conversation.prompt = connection, prompt
        if modules is not None:
            conversation.modules = dict(modules)
        self.save(conversation)
        return conversation

    def using(self, field: Field_, profile_id: str) -> list[Conversation]:
        """The conversations with this character (or persona), most recently updated first."""
        found = [c for c in self.list() if getattr(c, field).id == profile_id]
        return sorted(found, key=lambda c: c.updated_at, reverse=True)

    def count_by(self, field: Field_) -> Counter[str]:
        """How many conversations each character (or persona) has: {id: count}."""
        return Counter(getattr(c, field).id for c in self.list())
