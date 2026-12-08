"""Story so far: the summaries of a chat's older exchanges (compaction.py), each with where it stands in the
prompt the next reply gets, to read, correct (Edit: kept, marked as yours) or write again. And the same for one
exchange, in a dialog, from a message's ⋯ menu (See summary).

    /conversations/<conversation id>/story

A summary covers an exchange: one of your messages and what the AI wrote after it (the greeting: one of its own).
The page redraws itself when summaries are written in the background, unless you're editing one.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from nicegui import ui

from ..compaction import StoryItem, exchange_of, messages_text
from ..connections import ModelError
from ..conversations import Conversation, ConversationStore
from ..replies import Replies, ReplyError
from .list_view import plural
from .widgets import Dialog, confirm, page_header

STATUS = {
    'sent': 'In the prompt, in place of its messages.',
    'batch': 'Written. Its messages still go in full until a batch of {batch} exchanges is complete.',
    'waiting': 'Written. It goes into the prompt once the summaries after it are written too.',
    'to_write': 'Not written yet: it\'s written in the background, after the next reply.',
    'left_out': 'Left out of the prompt: the chat starts later in it. Memories remember what\'s left out.',
    'off': 'Compaction is off (Settings › Compaction): its messages go in full.',
}
EXCERPT = 160  # characters of the first message, on the page


@dataclass
class _Story:
    """What the cards need."""
    conversation_id: str
    store: ConversationStore
    replies: Replies
    names: dict[str, str]          # by role
    refresh: Callable[[], None]
    editing: set[str]              # exchanges being edited (by fingerprint): the page waits before redrawing


def _status(item: StoryItem, story: _Story) -> tuple[str, bool]:
    """What to say of where it stands, and whether it's a problem."""
    settings = story.replies.current_settings().compaction
    if item.status == 'recent':
        return (f'Among the last {settings.keep_full} messages, which always go in full'
                + (': this summary isn\'t used.' if item.summary else '.'), False)
    if item.status == 'to_write':
        if story.replies.compacting(story.conversation_id):
            return 'Not written yet: summaries are being written…', False
        problem = story.store.summaries.get(story.conversation_id).problem
        if problem:
            return f'Not written yet. The last try failed: {problem}', True
    return STATUS[item.status].format(batch=settings.batch), False


def _card(item: StoryItem, story: _Story, *, whole: bool = False) -> None:
    """One exchange's summary: where it stands, its text (or the editor), Edit and Write again. `whole`: with its
    messages in full (the dialog); else the start of the first one."""
    exchange, summary = item.exchange, item.summary
    key = exchange.fingerprint
    enabled = item.status != 'off'
    with ui.column().classes('panel gap-2 w-full').mark('summary-card', f'summary-{exchange.start + 1}'):
        with ui.row().classes('w-full items-center no-wrap gap-2'):
            ui.label(messages_text(exchange).capitalize()).classes('panel-title whitespace-nowrap')
            if summary is not None and summary.edited:
                ui.badge('Edited by you').props('color=primary rounded').mark('summary-edited')
            ui.space()
            if summary is not None and key not in story.editing:
                ui.button(icon='edit', on_click=lambda: edit()) \
                    .props('flat round dense aria-label="Edit"').tooltip('Edit').mark('summary-edit')
            if enabled and key not in story.editing:
                write_button = ui.button(icon='refresh' if summary else 'edit_note', on_click=lambda: write()) \
                    .props(f'flat round dense aria-label="{"Write again" if summary else "Write now"}"') \
                    .tooltip('Write again' if summary else 'Write now').mark('summary-write')
        said, bad = _status(item, story)
        ui.label(said).classes('text-sm ' + ('text-negative' if bad else 'muted')).mark('summary-status')
        if key in story.editing:
            editor = ui.textarea(value=summary.text if summary else '') \
                .props('autogrow outlined autofocus').classes('w-full').mark('summary-editor')
            with ui.row().classes('w-full justify-end gap-2'):
                ui.button('Cancel', on_click=lambda: done()).props('flat no-caps').mark('summary-cancel')
                ui.button('Save', icon='check', on_click=lambda: save()).props('unelevated no-caps') \
                    .mark('summary-save')
        elif summary is not None:
            ui.label(summary.text).classes('summary-text').mark('summary-text')
        elif item.outdated is not None:
            ui.label('Written before its messages changed (it\'s written again):').classes('text-sm muted')
            ui.label(item.outdated.text).classes('summary-text muted').mark('summary-outdated')
        _messages(item, story, whole)

    def edit() -> None:
        story.editing.add(key)
        story.refresh()

    def done() -> None:
        story.editing.discard(key)
        story.refresh()

    def save() -> None:
        story.replies.edit_summary(story.conversation_id, exchange, editor.value or '')
        done()

    async def write() -> None:
        if summary is not None and summary.edited and not await confirm(
                'Write it again?', 'The model writes it again, in place of your version.', 'Write again'):
            return
        write_button.props('loading')
        try:
            await story.replies.rewrite_summary(story.conversation_id, exchange)
        except (ReplyError, ModelError, ValueError) as e:
            ui.notify(f'Not written: {e}', type='negative')
        story.refresh()


def _messages(item: StoryItem, story: _Story, whole: bool) -> None:
    conversation = story.store.get(story.conversation_id)
    if conversation is None:
        return
    messages = conversation.messages[item.exchange.start:item.exchange.end]
    lines = [(story.names.get(m.role, 'System'), m.content) for m in messages]
    if whole:
        with ui.expansion(f'Its {plural(len(lines), "message")}').classes('w-full summary-messages') \
                .props('dense').mark('summary-messages'):
            for name, text in lines:
                ui.label(f'{name}: {text}').classes('text-sm summary-message')
    elif lines:
        name, text = lines[0]
        cut = f'{name}: {" ".join(text.split())}'
        more = f' (and {plural(len(lines) - 1, "more message")})' if len(lines) > 1 else ''
        ui.label((cut[:EXCERPT] + '…' if len(cut) > EXCERPT else cut) + more) \
            .classes('text-xs muted summary-excerpt')


# --- the page -------------------------------------------------------------------------------------------------

class StoryPage:
    def __init__(self, conversation: Conversation, *, store: ConversationStore, replies: Replies,
                 names: dict[str, str]) -> None:
        self.conversation = conversation
        self.store = store
        self.replies = replies
        self.names = names
        self.chat_path = f'/conversations/{conversation.id}'
        self.editing: set[str] = set()

    def build(self) -> None:
        c = self.conversation
        page_header('Story so far', subtitle=f'The summaries of "{c.title}"', back=self.chat_path)
        ui.label('The older messages are sent to the AI as these summaries, one per exchange (a message of yours and '
                 'what the AI wrote after it). Correct one with Edit: yours is kept.').classes('muted -mt-2')

        @ui.refreshable
        def body() -> None:
            self._body(redraw)

        def redraw() -> None:  # (what's drawn is what the timer has seen: not drawn again for the same change)
            seen['state'] = self._state()
            body.refresh()

        seen = {'state': self._state()}
        body()

        def look() -> None:  # (summaries written in the background: redrawn, unless one is being edited)
            if self._state() != seen['state'] and not self.editing:
                redraw()

        ui.timer(3, look)

    def _state(self) -> tuple:
        summaries = self.store.summaries.get(self.conversation.id)
        conversation = self.store.get(self.conversation.id)
        return (tuple(sorted((k, v.text) for k, v in summaries.items.items())), summaries.problem,
                self.replies.compacting(self.conversation.id),
                len(conversation.messages) if conversation else 0)

    def _body(self, refresh: Callable[[], None]) -> None:
        conversation = self.store.get(self.conversation.id)
        if conversation is None:
            ui.label('This chat was deleted.').classes('muted')
            return
        items, settings, summaries = self.replies.story(conversation)
        story = _Story(conversation.id, self.store, self.replies, self.names, refresh, self.editing)
        compaction = settings.compaction
        if not compaction.enabled:
            with ui.row().classes('items-center gap-1').mark('story-off'):
                ui.label('Compaction is off: the messages go in full.').classes('text-sm')
                ui.link('Settings', '/settings').classes('text-sm')
        elif self.replies.compacting(conversation.id):
            with ui.row().classes('items-center gap-2').mark('story-writing'):
                ui.spinner(size='1.2em')
                ui.label('Summaries are being written in the background…').classes('text-sm muted')
        if compaction.enabled and summaries.problem:
            ui.label(f'The last summary couldn\'t be written: {summaries.problem}') \
                .classes('text-sm text-negative').mark('story-problem')

        shown = [i for i in items if i.status in ('sent', 'batch', 'waiting', 'to_write')
                 or i.summary is not None or i.outdated is not None]
        left = [i for i in items if i.status == 'left_out' and i not in shown]
        if left:
            first, last = left[0].exchange.start + 1, left[-1].exchange.end
            ui.label(f'Messages {first}–{last} are left out of the prompt: the chat starts later in it. Memories '
                     f'remember what\'s left out.' if last > first else
                     f'Message {first} is left out of the prompt.').classes('text-sm muted').mark('story-left-out')
        for item in shown:
            _card(item, story)
        recent = sum(i.exchange.size for i in items if i.status == 'recent')
        if not shown:
            ui.label('No summaries yet: the chat is short enough to go in full.' if compaction.enabled else
                     'No summaries in this chat.').classes('muted').mark('story-empty')
        if compaction.enabled and recent:
            ui.label(f'Then the last {plural(recent, "message")}, in full (Settings › Compaction).') \
                .classes('text-sm muted').mark('story-recent')


# --- the dialog -----------------------------------------------------------------------------------------------

def show_summary(conversation_id: str, message_id: str, *, store: ConversationStore, replies: Replies,
                 names: dict[str, str]) -> None:
    """The summary of the exchange the message is in, from its ⋯ menu."""
    editing: set[str] = set()
    with ui.context.client.layout, Dialog() as dialog, \
            ui.card().classes('dialog-card summary-dialog').mark('summary-dialog'):
        with ui.row().classes('w-full items-center no-wrap'):
            ui.label('Summary').classes('panel-title')
            ui.space()
            ui.button(icon='close', on_click=dialog.close).props('flat round dense aria-label="Close"') \
                .mark('summary-close')

        @ui.refreshable
        def content() -> None:
            conversation = store.get(conversation_id)
            exchange = exchange_of(conversation.messages, message_id) if conversation else None
            if conversation is None or exchange is None:
                ui.label('This message is gone.').classes('muted')
                return
            items, _, _ = replies.story(conversation)
            item = next(i for i in items if i.exchange == exchange)
            _card(item, _Story(conversation_id, store, replies, names, content.refresh, editing), whole=True)

        content()
        with ui.row().classes('w-full justify-end'):
            ui.button('Story so far', icon='auto_stories',
                      on_click=lambda: (ui.navigate.to(f'/conversations/{conversation_id}/story'), dialog.close())) \
                .props('flat no-caps').mark('summary-story')
    dialog.on_value_change(lambda e: _delete(dialog) if not e.value else None)
    dialog.open()


def _delete(dialog: ui.dialog) -> None:
    try:
        dialog.delete()
    except ValueError:  # (the page is already gone)
        pass
