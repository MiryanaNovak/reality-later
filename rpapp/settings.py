"""App settings, in one file: data/settings.json.

    {
      "id": "settings",
      "format_version": 1,
      "chat": {
        "connection": {"id": "deepseek-for-adventures-b447ec", "name": "DeepSeek for adventures"},
        "preset": {"id": "default-9c41d2", "name": "Default"},
        "example_dialogues": "make_room",
        "return_key_desktop": "send",
        "return_key_mobile": "new_line"
      },
      "lore": {"scan_depth": 2, "budget_percent": 25, "recursive": true, ...},
      "memory": {"enabled": true, "connection": null, "max_tokens": null, ...},
      "compaction": {"enabled": false, "connection": null, "keep_full": 12, "batch": 4, ...},
      "format": {"connection": null, "rules": ""},
      "appearance": {"accent": "jade"},
      "privacy": {"blur_away": true}
    }

Settings are grouped by topic, one sub-object per section of the Settings
page. The chat connection is referenced by id with its name
remembered, like lorebooks: if it's deleted, the page can say which one.
"""
from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Literal

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, field_validator

from .connections import Connection
from .storage import JsonStore, StoredModel

SETTINGS_ID = 'settings'


class ConnectionRef(BaseModel):
    """A link to a connection: its id, plus its name as it was last seen."""
    id: str
    name: str


class PresetRef(BaseModel):
    """A link to a saved prompt (presets.py): its id, plus its name as it was last seen."""
    id: str
    name: str


class PromptChoice(BaseModel):
    """A prompt chosen for a character or a chat, instead of the one it would use otherwise (chat_setup.py):
    a saved one, or none at all."""
    preset: PresetRef | None = None  # None: no instructions


class ChatSettings(BaseModel):
    model_config = ConfigDict(extra='ignore', validate_assignment=True)

    connection: ConnectionRef | None = None  # the connection chats use; None = not chosen yet
    preset: PresetRef | None = None          # the prompt chats use (see presets.py); None = no instructions
    # Before prompts had their own page, the instructions were here. Still read, so that presets.py can
    # turn them into a prompt on the first start, but no longer written. ("prompt" in the very first version.)
    instructions: str = Field('', validation_alias=AliasChoices('instructions', 'prompt'), exclude=True)
    final_instructions: str = Field('', exclude=True)
    # Characters' example dialogues: 'make_room' sends them while the whole chat fits, then leaves them out,
    # the last ones first, to make room for it; 'always' sends them all, always.
    example_dialogues: Literal['make_room', 'always'] = 'make_room'
    # What Return does in the chat's writing field: on computers, and on phones and tablets (devices used by
    # touch). Shift+Return always makes a new line, Ctrl+Return always sends (see ui/chat_page.py).
    return_key_desktop: Literal['send', 'new_line'] = 'send'
    return_key_mobile: Literal['send', 'new_line'] = 'new_line'


class LoreSettings(BaseModel):
    """How lorebook entries are picked; entries can override the first three."""
    model_config = ConfigDict(extra='ignore', validate_assignment=True)

    scan_depth: int = Field(2, ge=0, le=1000)      # how many of the last messages are scanned for keywords
    case_sensitive: bool = False
    whole_words: bool = True                       # (plurals included, see lore.key_matches)
    recursive: bool = True                         # entries can bring in others (chaining, see lore.py)
    recursion_levels: int = Field(1, ge=1, le=9)   # how many times over: 1, only those named in entries found
    chained_close: bool = True                     # those brought in: only if close in meaning to the chat (vectors)
    priority: Literal['relevance', 'order'] = 'relevance'  # who goes first when they don't all fit (lore.rank)
    # Where the lore entries and memories that come and go are placed (prompts.py): with the background, before the
    # chat; or just before its last message, so that the chat stays cached from one reply to the next.
    placement: Literal['background', 'end'] = 'background'
    budget_percent: int = Field(25, ge=1, le=100)  # share of the prompt's space lore may take


class MemorySettings(BaseModel):
    """How each chat's memory is kept (see memory.py)."""
    model_config = ConfigDict(extra='ignore', validate_assignment=True)

    enabled: bool = True
    connection: ConnectionRef | None = None             # None = the chat connection
    budget_percent: int = Field(15, ge=1, le=100)       # share of the prompt's space kept for the memory
    temperature: float | None = Field(None, ge=0, le=2)  # None = memory.DEFAULT_TEMPERATURE
    max_tokens: int | None = Field(None, ge=1)          # None = memory.DEFAULT_MAX_TOKENS, thinking included
    # '' = memory.DEFAULT_INSTRUCTIONS. (Not "instructions": that held the instructions of the memory before this one.)
    update_instructions: str = ''
    prefill: str = ''                                   # the start of each answer, for the model to go on from
    enforce_shape: bool = True      # ask the server to hold the answer to its shape (a JSON schema); else only checked


class CompactionSettings(BaseModel):
    """Older messages sent as short summaries instead of in full (see compaction.py)."""
    model_config = ConfigDict(extra='ignore', validate_assignment=True)

    enabled: bool = False
    connection: ConnectionRef | None = None    # the model that summarizes (None = the chat connection)
    keep_full: int = Field(12, ge=2, le=200)   # the last messages, always sent in full
    batch: int = Field(4, ge=1, le=50)         # exchanges swapped for their summaries at a time
    instructions: str = ''                     # '' = compaction.DEFAULT_INSTRUCTIONS
    prefill: str = ''                          # the start of each summary, for the model to go on from ('': none)
    keep_prefill: bool = False                 # it stays in the summary (else, only what the model added)


class FormatSettings(BaseModel):
    """Your message format, and reformatting characters' texts to follow it (see reformat.py)."""
    model_config = ConfigDict(extra='ignore', validate_assignment=True)

    connection: ConnectionRef | None = None  # the model that reformats (None = the chat connection)
    rules: str = ''                          # '' = reformat.DEFAULT_RULES


class VectorSettings(BaseModel):
    """Vector search (see vectors.py): lore entries picked by meaning too, not only by keywords."""
    model_config = ConfigDict(extra='ignore', validate_assignment=True)

    memories: bool = False                              # (for the memory before it was redone: kept for its own)
    lore: bool = False
    memory: bool = True                                 # for the memory: its people and past events (used only
    #                                                     where vector search can run: its model downloaded)
    model: str = 'all-minilm-l6-v2'                      # a key of embedding_models.json
    source: str = 'huggingface'                         # where it's downloaded from (embeddings.SOURCES)
    thresholds: dict[str, float] = Field(default_factory=dict)  # closeness needed, per model (else its default)
    max_entries: int = Field(3, ge=1, le=20)            # brought in by meaning alone, at most, per reply

    def threshold(self, model_key: str, default: float) -> float:
        return self.thresholds.get(model_key, default)


class AppearanceSettings(BaseModel):
    """How the app looks on every device. (Light or dark, and the text size, are per device: ui/appearance.py.)"""
    model_config = ConfigDict(extra='ignore', validate_assignment=True)

    accent: str = 'jade'  # one of ui/theme.py's ACCENTS (an unknown one shows as the default)


MAX_HIDDEN = 200  # tags to hide, words to hide


class SharingSettings(BaseModel):
    """Which shared characters to show (the sharing pages' filters), and how they're shared (see rpapp/publishing/
    and ui/sharing_page.py). The relays are in the sharing database."""
    model_config = ConfigDict(extra='ignore', validate_assignment=True)

    show_nsfw: bool = False                                  # characters their creator rated NSFW
    languages: list[str] = Field(default_factory=list)       # Shown languages: characters in others aren't shown (those
    #                                                          of no language are); empty: all of them
    hidden_tags: list[str] = Field(default_factory=list)     # blocked tags: characters with any aren't shown
    hidden_words: list[str] = Field(default_factory=list)    # blocked terms: nor those whose name or summary has one
    publisher_name: str = ''                                 # your creator name (the last one)
    share_downloads: bool = True                             # the characters downloaded: shared in turn while the app runs
    port: int | None = Field(None, ge=1024, le=65535)        # BitTorrent's (None: 6881, or the next free one)
    port_mapping: bool = True                                # the router asked to open it (UPnP, NAT-PMP)
    publishing_accepted: int = 0     # the version of the notice before publishing agreed to (ui/sharing_page.py)
    following_view: Literal['characters', 'creators'] = 'characters'  # Following shows, the last chosen

    @field_validator('hidden_tags')
    @classmethod
    def _tags_written_one_way(cls, tags: list[str]) -> list[str]:
        from .publishing.catalog_format import normalize_tags
        return list(normalize_tags(tags, limit=MAX_HIDDEN))

    @field_validator('hidden_words')
    @classmethod
    def _words_tidied(cls, words: list[str]) -> list[str]:
        out: dict[str, str] = {}
        for text in words:
            text = ' '.join(text.split())
            if text and text.casefold() not in out:
                out[text.casefold()] = text
        return list(out.values())[:MAX_HIDDEN]


class UpdateSettings(BaseModel):
    """Whether the app tells you when a newer version is out (updates.py: GitHub asked once a day)."""
    model_config = ConfigDict(extra='ignore', validate_assignment=True)

    notify: bool = True


class PrivacySettings(BaseModel):
    """Pictures blurred on the pages of browsers away from home (privacy.py: the internet, Tailscale...)."""
    model_config = ConfigDict(extra='ignore', validate_assignment=True)

    blur_away: bool = True


class Settings(StoredModel):
    id: str = SETTINGS_ID
    name: str = Field('', exclude=True)  # from StoredModel; settings have no name
    chat: ChatSettings = Field(default_factory=ChatSettings)
    lore: LoreSettings = Field(default_factory=LoreSettings)
    memory: MemorySettings = Field(default_factory=MemorySettings)
    compaction: CompactionSettings = Field(default_factory=CompactionSettings)
    format: FormatSettings = Field(default_factory=FormatSettings)
    vectors: VectorSettings = Field(default_factory=VectorSettings)
    sharing: SharingSettings = Field(default_factory=SharingSettings)
    appearance: AppearanceSettings = Field(default_factory=AppearanceSettings)
    updates: UpdateSettings = Field(default_factory=UpdateSettings)
    privacy: PrivacySettings = Field(default_factory=PrivacySettings)


class SettingsStore:
    """Reads and writes data/settings.json (atomically, like every other file of the app)."""

    def __init__(self, data_dir: str | Path) -> None:
        self._store = JsonStore(Path(data_dir), Settings.model_validate)
        self.path = self._store.path_for(SETTINGS_ID)

    def load(self) -> Settings:
        """The saved settings, or the defaults if there's no file yet.

        Raises ValueError if the file exists but can't be read: the caller should
        say so rather than save over it, so hand edits are never lost.
        """
        return self._store.get(SETTINGS_ID) or Settings()

    def save(self, settings: Settings) -> None:
        self._store.save(settings)

    def save_soon(self, settings: Settings) -> None:
        self._store.save_soon(settings)

    def flush(self) -> None:
        self._store.flush()


def chat_connection(settings: Settings, find: Callable[[str], Connection | None]) -> Connection | None:
    """The connection chats should use, or None if none is chosen or it was deleted.

    `find` looks a connection up by id (e.g. a connection store's get()).
    """
    ref = settings.chat.connection
    return find(ref.id) if ref else None
