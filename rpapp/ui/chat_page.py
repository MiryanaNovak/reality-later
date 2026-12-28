"""The chat page: the conversation's messages as chat bubbles, and a writing bar at the bottom.

    /conversations/<conversation id>

- The character's messages are on the left, yours on the right, each with its picture.
- Messages are shown with Markdown: *text in asterisks* is in italics (actions, in roleplay),
  and what's "in quotation marks" is in the accent's color (dialogue, see dialogue.py).
- Each message has a ⋯ menu: Copy, Edit (in place), Delete (with every message after it;
  not the first message); for your messages, See prompt; for the AI's, Details, and Fork from
  here (not the first message): a new chat, a copy of this one up to and including that reply,
  with its memory as far as it had read (see conversations.py), opened right away.
- While the character's first message is the only one, < and > under it switch between
  the character's first messages.
- Under the AI's last reply (until you answer it), < and > switch between the versions of
  that reply; > on the last version asks the AI for another one. "2 / 3" says where you are.
- In the writing field, Return sends the message or makes a new line: Settings › Chat says which, for
  computers (sends, by default) and for phones and tablets (a new line). Phones and tablets are the
  devices used by touch: (pointer: coarse), in the browser. Either way, Shift+Return makes a new line,
  Ctrl+Return (Cmd+Return on Macs) sends, and so does the Send button.
- Send with nothing written (or only spaces) sends nothing: a menu asks what the AI should do instead.
  "Extend the last reply" (when the AI's reply is the last message: say, it stopped mid-sentence)
  makes a new version of it: the version shown, plus what the AI adds (see replies.py). "Extending…"
  shows under it meanwhile; < goes back to the version before. "Continue the scene": the AI writes its
  next message without one from you, as a message of its own (a hidden instruction stands in for yours,
  see prompts.py). It can then be extended, or get other versions, like any reply. If your message is
  the last one, it's simply the reply to it.

Sending saves your message and asks for the AI's reply (see replies.py). Until it
arrives, the writing field is locked, "Replying…" shows under the messages and
the Send button becomes Stop. On phones, the on-screen keyboard closes: once the
button is pressed, not as it's touched (SEND_PRESS_JS). The button answers the
press at once, in the browser: a spinner, until the app has the message (or, after
a few seconds without an answer, a note that it may not have gone: the text stays
in the field). A press right after a message is sent doesn't count (SEND_GUARD):
not a Stop by mistake. If the reply fails or is stopped, the reason shows instead,
with a Retry button.

The memory (see memory.py) is written in the background, a batch of messages at a
time as they leave the prompt: the chat goes on meanwhile. A bubble at the bottom
says it's being updated (Show, Stop), then what's new, with a See button (the
Memory page), or why it failed, with Details and Retry. An update that fails, or
that you stop, pauses the memory: the bubble stays (even as the chat goes on, and
after a restart), and no update starts by itself until you press Retry (memory.py).
Opening a chat starts it if it has catching up to do (not while it's paused). The ⋮ menu at the top opens the Memory page. A reply that
waits for it says "Finishing the memory…".

The ⋮ menu in the top bar can also rename the conversation, or delete it, and open the character's page
(Character description: their picture, summary and description, nothing to edit) or your persona's (Your
persona: its editor). Their back arrow comes back to the chat. So does a tap on the character's picture, beside
their messages, or on yours, beside your messages. Change persona makes you another of your personas in the chat
from now on, chosen as a new chat's is (the one it has is marked Current). What's written stays as it is, but a
greeting that's still the only message is written again for the new persona (conversations.py).

A dashed line among the messages shows how far the memory has read:
everything above it, nothing below. While the bubble is there, a line on the
left links it to that point (gently pulsing while it's being updated), and
its Show button scrolls up to it.

The reply is written in the background: leave the page and come back, and it's
there (or still on its way).

Messages are drawn one by one into their own box, so sending or editing redraws
only what changed, even in a long chat.

A long chat opens with its last messages only (FIRST_MESSAGES); earlier ones are drawn as you scroll
up, MORE_MESSAGES at a time, starting while they're still two screens away (OLDER_JS). What you're
reading stays in place as they go in above it. What's drawn is always the end of the chat, from
`shown_from` on: new messages are added at the bottom, and deleting removes the end. Each message's
⋯ menu is made when it's opened: made ahead for every message, those menus would be most of a long
chat's page (Copy carries the whole message).
"""
from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable
from datetime import datetime
from functools import lru_cache
from typing import TYPE_CHECKING, Any

from nicegui import ui
from nicegui.events import GenericEventArguments

from .. import APP_NAME
from ..descriptions import PICTURE_SPAN, with_picture_urls
from ..conversations import TITLE_MAX, ChatMessage, Conversation, ConversationStore, now
from ..days import dividers, split_at_days
from ..dialogue import mark_dialogue
from ..replies import Job, Replies
from ..safe_html import chat_html
from .list_view import plural, thumbnail
from .memory_request_view import show_memory_request
from .prompt_view import show_prompt
from .story_page import show_summary
from .reply_view import show_reply_details
from .chat_settings import ChatChoices, chat_settings_dialog
from .folders_page import choose_persona
from .widgets import MarkdownView, ask_name, confirm, copy_js, page_header

MEMORY_ICON = 'psychology'

if TYPE_CHECKING:
    from ..characters import Character
    from ..personas import Persona
    from .profile_page import ProfileSection

log = logging.getLogger(__name__)

MARKDOWN = ['break-on-newline']  # a line break in a message is a line break on screen
BUSY_TEXT = 'Wait for the reply, or stop it first.'

# Return in the writing field: send, unless it makes a new line on this kind of device (see the notes at
# the top). Not while an input method is composing a word: there, Return picks it. What's sent is the
# field's text as the key was pressed, in case its latest change hasn't reached the server yet.
RETURN_KEY_JS = '''(e) => {
  if (e.key !== "Enter" || e.isComposing || e.keyCode === 229 || e.shiftKey) return;
  const touch = window.matchMedia("(pointer: coarse)").matches;
  if (!(e.ctrlKey || e.metaKey || (touch ? MOBILE : DESKTOP))) return;
  e.preventDefault();
  emit(e.target.value);
}'''

# Close the on-screen keyboard (phones), and give the focus back on computers only (it would reopen it).
BLUR_JS = 'document.activeElement && document.activeElement.blur()'
# The Send button doesn't take the focus when it's pressed: the writing field keeps it, and the on-screen keyboard
# stays open until the press is a click. Otherwise, on phones, the keyboard started closing as the finger left the
# button, the page moved under it, and the press was lost (most of the time, on a Pixel). Quasar's buttons move
# the focus to themselves at the end of a press (QBtn's cleanup(): its "blur target"): by mouse, a mousedown
# prevented skips that (SEND_PRESS_JS); by touch, the end of the touch is stopped before it reaches the button's
# own listener (SEND_TOUCH_END_JS, in the capture phase: the click still comes). The click then closes the keyboard
# (which also ends the word it was typing: it's in the field) before it goes to the server.
SEND_PRESS_JS = '(e) => e.preventDefault()'
SEND_TOUCH_END_JS = '(e) => e.stopPropagation()'
# A press on Send, in the browser: the field's text goes with it (as with Return: in case its latest change
# hasn't reached the app yet), and the button shows at once that it was pressed (a spinner: [data-sending], theme.py),
# before the keyboard has closed and the app has answered (SENT_JS). A second press right after doesn't count (a
# Stop by mistake: the app checks too, SEND_GUARD). No answer in SEND_LOST seconds: the button is back, and a note
# says the message may not have gone (the text stays in the field until the app has it).
SEND_GUARD = 2.0  # seconds
SEND_LOST = 6.0   # seconds
LOST_TEXT = 'No answer from the app: your message may not have gone. If it doesn\'t appear, press Send again.'
SEND_CLICK_JS = '''(e) => {
  const s = window.rlSend = window.rlSend || {at: 0, timer: 0};
  if (Date.now() - s.at < GUARD) return;
  const button = getHtmlElement(BUTTON), area = getHtmlElement(INPUT);  // (the textarea itself: its id)
  const field = area && (area.tagName === "TEXTAREA" ? area : area.querySelector("textarea"));
  const text = field ? field.value : null;
  document.activeElement && document.activeElement.blur();
  if (text && text.trim() && button && !button.hasAttribute("data-busy")) {
    s.at = Date.now();
    button.setAttribute("data-sending", "");
    clearTimeout(s.timer);
    s.timer = setTimeout(() => {
      if (!button.hasAttribute("data-sending")) return;
      button.removeAttribute("data-sending");
      s.at = 0;
      Quasar.Notify.create({message: LOST, type: "warning", position: "top", timeout: 8000});  // (not under
      // NiceGUI's own "Connection lost", at the bottom)
    }, LOST_MS);
  }
  emit(text);
}'''
# The app has the press (or a Return): the spinner goes (the button shows Stop, if a reply is on its way).
SENT_JS = '''(() => {
  const button = getHtmlElement(BUTTON);
  button && button.removeAttribute("data-sending");
  window.rlSend && clearTimeout(window.rlSend.timer);
})()'''
FOCUS_JS = 'if (window.matchMedia("(pointer: fine)").matches) runMethod({id}, "focus", [])'

# Following the chat: what comes in by itself (a reply, the memories' notices) moves the page only while you're at
# its end, as you left it. Scrolled up to read, you stay there. (A scroll, yours or the page's, notes whether it's
# at the end; what's added below doesn't scroll: you're still "at the end" until you scroll.) Opening the chat,
# sending, asking for a version: to the end, whatever.
FOLLOW_JS = '''window.rpFollowing = true;
if (!window.rpFollowWatch) {
  window.rpFollowWatch = true;
  addEventListener("scroll", () => {
    window.rpFollowing = document.documentElement.scrollHeight - innerHeight - window.scrollY < 120;
  }, {passive: true});
}'''
# A reply in: shown from its start, down to the end of the page at most (a long one: its start under the top bar,
# to read from there). Without a reply (`box` null): to the end. Only while following.
FOLLOW_REPLY_JS = '''setTimeout(() => {
  if (window.rpFollowing === false) return;
  const box = %(box)s === null ? null : getHtmlElement(%(box)s);
  const end = document.documentElement.scrollHeight - innerHeight;
  let top = end;
  if (box) {
    const bar = document.querySelector(".q-header");
    top = Math.min(end, box.getBoundingClientRect().top + window.scrollY - (bar ? bar.offsetHeight : 0) - 8);
  }
  window.scrollTo({top: Math.max(window.scrollY, top)});
}, 150)'''

FIRST_MESSAGES = 30  # drawn when the chat opens: the last ones
MORE_MESSAGES = 30   # drawn each time you scroll up near the first one drawn

# The earlier messages, as you scroll up. The "Earlier messages" control above the first message drawn
# is clicked by itself once it's within two screens of view (the server then draws MORE_MESSAGES above
# it, and calls OLDER_DONE_JS, which looks again: still near?).
#
# What you're reading stays in place as they go in above it: the first message drawn is noted with its
# place in the page (not on the screen: scrolling doesn't change that, only what's added above it). When
# the list's size changes, the page is scrolled by as much as that place moved, before it's shown (a
# ResizeObserver runs after the browser's layout, before it paints): whatever the change, the messages
# going in, or their text appearing a moment later. Changes below it (a reply, an edit) don't move it.
# The browser's own way, overflow-anchor, isn't in every browser: it's off on this page (theme.py), for
# the two not to add up.
OLDER_JS = '''setTimeout(() => {
  const control = getHtmlElement(%(control)s), list = getHtmlElement(%(list)s);  // (NiceGUI's: its ids vary)
  if (!control || !list || control.rpWatch) return;
  const place = el => el.getBoundingClientRect().top + window.scrollY;
  const anchor = {};
  const note = () => { anchor.box = list.querySelector(".chat-box") || control; anchor.at = place(anchor.box); };
  note();
  new ResizeObserver(() => {
    if (!anchor.box.isConnected) return note();  // (deleted: from the next change on, the next one)
    const moved = place(anchor.box) - anchor.at;
    if (moved) window.scrollBy(0, moved);
    anchor.at = place(anchor.box);
  }).observe(list);
  control.addEventListener("click", () => { control.rpLoading = true; note(); }, true);  // (also by hand)
  control.rpWatch = new IntersectionObserver(entries => {
    const button = control.querySelector("button");
    if (!entries.some(e => e.isIntersecting) || control.rpLoading || !button || !button.offsetParent) return;
    button.click();
  }, {rootMargin: "200%% 0px 0px 0px"});
  control.rpWatch.observe(control);
}, 400)'''  # (once the chat is scrolled to its end, as it opens: not from the top, where it starts)
# Drawn (once the browser has made the changes): ready for more, and look again
OLDER_DONE_JS = '''requestAnimationFrame(() => requestAnimationFrame(() => {
  const control = getHtmlElement(%(control)s);
  if (!control || !control.rpWatch) return;
  control.rpLoading = false;
  control.rpWatch.unobserve(control);
  control.rpWatch.observe(control);
}))'''


@lru_cache(maxsize=1000)
def message_html(html: str) -> str:
    """A message's HTML (its Markdown, rendered), cleaned (see safe_html.py), with its dialogue marked."""
    return mark_dialogue(chat_html(html))


def waiting(word: str) -> str:
    """'Replying…', with its dots animated (as HTML)."""
    return f'{word}<span class="chat-dots" aria-hidden="true"><span>.</span><span>.</span><span>.</span></span>'


def _menu_choice(icon: str, title: str, caption: str, on_click: Callable[[], Any], *,
                 enabled: bool = True) -> ui.menu_item:
    """A menu item with an icon, a title, and a line under it saying what it does (or why it can't)."""
    with ui.menu_item(on_click=on_click) as item:
        with ui.item_section().props('avatar'):
            ui.icon(icon)
        with ui.item_section():
            ui.item_label(title)
            ui.item_label(caption).props('caption')
    item.set_enabled(enabled)
    return item


def short_time(when: datetime) -> str:
    local = when.astimezone()
    today = now().astimezone().date()
    return f'{local:%H:%M}' if local.date() == today else f'{local.day} {local:%b}, {local:%H:%M}'


class ChatPage:
    def __init__(self, conversation: Conversation, *, store: ConversationStore,
                 characters: ProfileSection[Character], personas: ProfileSection[Persona],
                 replies: Replies, back: str) -> None:
        self.conversation = conversation
        self.store = store
        self.characters = characters
        self.personas = personas
        self.replies = replies
        self.back = back
        self.editing: str | None = None              # id of the message being edited
        self.boxes: dict[str, ui.element] = {}       # message id -> the box it's drawn in
        # The day count's dividers (days.py), by message id: the day above it (None: none), those inside it. As
        # the chat is now, and as each box was drawn (to redraw those that changed: an edit moves later days too)
        self.days: dict[str, tuple] = dividers(conversation.messages)
        self.drawn_days: dict[str, tuple] = {}
        self.shown_from = 0                          # the first message drawn: those after it are too
        self.marker_after: str | None = None         # the message the dashed line follows (drawn or not)
        self.link_wanted = (False, False)            # the line joining it to the memory bubble (see _link)
        self.busy = False                            # a reply is on its way
        self.busy_since = 0.0                        # since when (time.monotonic())
        self.rewriting: str | None = None            # id of the reply getting another version
        self.extending = False                       # that version: the one shown, extended
        self.waiting_word = ''                       # what the reply's job does first: "Vectorizing" (vectors.py),
        #                                              "Finishing the memory" (replies.py)
        self.reply_label: ui.html | None = None      # "Replying…", "Vectorizing…"
        self.reply_word = 'Replying'
        self.notes_shown: set[str] = set()           # why vector search couldn't be used: said once a page
        self.memory_job: Job | None = None           # the memory being updated, shown at the bottom
        self.client = ui.context.client

        character = characters.store.get(conversation.character.id)
        persona = personas.store.get(conversation.persona.id)
        self.char_name = (character.name or character.title) if character else conversation.character.title
        self.user_name = (persona.name or persona.title) if persona else conversation.persona.title
        self.char_image = characters.image_url(character.image) if character else ''
        self.character_found = character is not None
        self.persona_found = persona is not None
        self.user_image = personas.image_url(persona.image) if persona else ''

    # -- the page --------------------------------------------------------------------

    def build(self) -> None:
        c = self.conversation

        async def delete_conversation() -> None:
            if await confirm(f'Delete "{c.title}"?', 'The whole chat is lost. This can\'t be undone.', 'Delete'):
                self.replies.stop(c.id)
                self.store.delete(c.id)
                ui.notify(f'Deleted "{c.title}"')
                ui.navigate.to(self.back)

        menu = [('Character description', self._view_character, False), ('Your persona', self._view_persona, False),
                ('Change persona', self._change_persona, False), ('Rename', self._rename, False),
                ('Settings', self._settings, False), ('Delete conversation', delete_conversation, True)]
        settings = self.replies.current_settings()
        self.memory_on = settings.memory.enabled
        self.return_sends = settings.chat.return_key_desktop == 'send'  # on computers: for the tooltip
        if self.memory_on:
            menu = [*menu[:5], ('Memory', lambda: ui.navigate.to(f'{self.path}/memories'), False), *menu[5:]]
        # Its summaries (compaction.py): with compaction on, or when it has some
        self.summaries_on = settings.compaction.enabled or bool(self.store.summaries.get(c.id).items)
        if self.summaries_on:
            at = len(menu) - 1
            menu = [*menu[:at], ('Story so far', lambda: ui.navigate.to(f'{self.path}/story'), False), *menu[at:]]
        with ui.column().classes('chat-page') as self.page_column:
            self.title_label = page_header(c.title, subtitle=f'{c.character.title}, with you as {c.persona.title}',
                                           back=self.back, menu=menu)

            self.empty_hint = ui.label(f'{self.char_name} has no first message. Write the first one below.') \
                .classes('muted chat-empty')
            self.list = ui.element('div').classes('chat-messages')
            self.shown_from = max(0, len(c.messages) - FIRST_MESSAGES)
            self.had_older = self.shown_from > 0  # (then, once all are drawn: "The start of the chat")
            with self.list:
                with ui.element('div').classes('chat-older').mark('chat-older') as self.older:
                    self.older_button = ui.button('Earlier messages', icon='expand_less',
                                                  on_click=lambda: self._load_older()) \
                        .props('flat dense no-caps').classes('muted').mark('load-older')
                    self.older_start = ui.label('The start of the chat').classes('text-sm muted')
                for message in c.messages[self.shown_from:]:
                    self._add_box(message)
                # How far the memory has read: moved after that message's box (see _place_marker).
                with ui.element('div').classes('memory-marker').mark('memory-marker') as self.marker:
                    ui.element('div').classes('memory-dash')
                    ui.icon(MEMORY_ICON, size='xs')
                    self.marker_label = ui.label().classes('memory-marker-label')
                    ui.element('div').classes('memory-dash')
                self.marker.set_visibility(False)
            self.status = ui.element('div').classes('w-full chat-reply-status')  # "Replying…", or why not
            self.memory_box = ui.element('div').classes('w-full')  # "Updating the memory…", or what's new
            self._update_empty_hint()
            self._update_older()

            with ui.element('div').classes('chat-compose'):
                with ui.row().classes('w-full items-end no-wrap gap-2'):
                    phone_sends = settings.chat.return_key_mobile == 'send'
                    self.input = ui.textarea(placeholder=f'Write as {self.user_name}…') \
                        .props('autogrow outlined dense rounded input-style="max-height: 35vh"') \
                        .classes('grow chat-input').mark('chat-input')
                    # On-screen keyboards label their Return key "Send" (computers' keyboards ignore this)
                    self.input.props(f'enterkeyhint={"send" if phone_sends else "enter"}')
                    self.input.on('keydown', self._return_key, js_handler=RETURN_KEY_JS
                                  .replace('MOBILE', json.dumps(phone_sends))
                                  .replace('DESKTOP', json.dumps(self.return_sends)))
                    with ui.button(icon='send') \
                            .on('mousedown', js_handler=SEND_PRESS_JS) \
                            .on('touchend.capture', js_handler=SEND_TOUCH_END_JS) \
                            .props('round unelevated aria-label="Send"').mark('send') as self.button:
                        self.button.on('click', self._send_or_stop, js_handler=SEND_CLICK_JS
                                       .replace('BUTTON', str(self.button.id))
                                       .replace('INPUT', str(self.input.id))
                                       .replace('LOST_MS', str(int(SEND_LOST * 1000)))
                                       .replace('LOST', json.dumps(LOST_TEXT))
                                       .replace('GUARD', str(int(SEND_GUARD * 1000))))
                        self.tooltip = ui.tooltip(self._send_tooltip)
                        # Opened by _send_or_stop, with nothing written, not by every click on the button
                        self.send_menu = ui.menu() \
                            .props('no-parent-event anchor="top right" self="bottom right" :offset="[0, 8]"') \
                            .classes('send-menu').mark('send-menu')

        if job := self.replies.running(c.id):
            self._wait_for(job)  # it was started before this page was opened
        else:
            self._show_status()
        if self.memory_on and not self.replies.remembering(c.id):  # catching up, if it has to (memory.py)
            try:
                self.replies.start_memory(c.id)
            except Exception:
                log.exception('Starting the memory failed')
        if job := self.replies.remembering(c.id):
            self._wait_for_memories(job, scroll=False)
        else:
            self._show_memory_box()
        self._js(FOLLOW_JS)
        self._scroll_to_bottom()
        self._js(OLDER_JS % {'control': self.older.id, 'list': self.list.id})
        if self.replies.vectors is not None:  # what isn't vectorized yet, in the background (vectors.py)
            books, _ = self.replies.books_for(c)
            self.replies.vectors.chat_opened(c.id, [b.id for b in books])
        self.replies.compact_soon(c.id)  # summaries not written yet (compaction.py), in the background too

    def _view_character(self) -> None:
        """The character's page (nothing to edit there), its back arrow coming back to this chat."""
        if not self.character_found:
            ui.notify(f'{self.char_name} was deleted: there\'s no description to show.', type='warning')
            return
        ui.navigate.to(f'/characters/{self.conversation.character.id}?chat={self.conversation.id}')

    def _view_persona(self) -> None:
        """Your persona's page (its editor), its back arrow coming back to this chat."""
        if not self.persona_found:
            ui.notify(f'Your persona {self.user_name} was deleted: there\'s no page to show.', type='warning')
            return
        ui.navigate.to(f'/personas/{self.conversation.persona.id}?chat={self.conversation.id}')

    async def _change_persona(self) -> None:
        """⋮ › Change persona: you, as another persona in this chat from now on, chosen as a new chat's is. What's
        written stays as it is; while the greeting is the only message, it's written again for the new persona
        (ConversationStore.change_persona). The page is then opened again, all of it as the new persona's."""
        c = self.conversation
        if self.busy or self.replies.running(c.id) or self.replies.remembering(c.id):  # (written with the persona)
            ui.notify(BUSY_TEXT)
            return
        going = len(c.messages) > 1 or (bool(c.messages) and not c.messages[0].greeting)
        note = f'What\'s already written stays as it is, with {self.user_name} in it.' if going else ''
        choice = await choose_persona(self.personas, title='Change persona', current=c.persona.id, note=note)
        if choice == 'create':
            ui.navigate.to('/personas')
            return
        if choice is None or isinstance(choice, str) or choice.id == c.persona.id:
            return
        if self.busy or self.replies.running(c.id):  # one started while the dialog was open (from another tab)
            ui.notify(BUSY_TEXT)
            return
        try:
            self.store.change_persona(c.id, choice, character=self.characters.store.get(c.character.id),
                                      was=self.personas.store.get(c.persona.id))
        except KeyError:
            ui.notify('This conversation was deleted.', type='warning')
            return
        ui.notify(f'You\'re {choice.title} in this chat now')
        ui.navigate.reload()

    async def _rename(self) -> None:
        name = await ask_name('Rename the conversation', self.conversation.title, max_length=TITLE_MAX)
        if not name:
            return
        try:
            self.store.rename(self.conversation.id, name)
        except KeyError:
            ui.notify('This conversation was deleted.', type='warning')
            return
        self.conversation.title = self.title_label.text = name
        ui.page_title(f'{name} · {APP_NAME}')

    def _save(self) -> None:
        """Save the chat as this page has it, but with the title, persona, connection and prompt in the file: they may
        have been changed elsewhere (the list, another device) since this page was opened."""
        try:
            stored = self.store.get(self.conversation.id)
        except ValueError:
            stored = None
        if stored is not None:
            self.conversation.title, self.conversation.persona = stored.title, stored.persona
            self.conversation.connection, self.conversation.prompt = stored.connection, stored.prompt
        self.store.save(self.conversation)
        self._update_days()

    def _update_days(self) -> None:
        """The day count's dividers, again: the boxes drawn whose days changed are drawn again (not the one being
        edited, or getting another version: it is once that's over)."""
        self.days = dividers(self.conversation.messages)
        for message_id in list(self.boxes):
            if message_id in (self.editing, self.rewriting) or \
                    self.drawn_days.get(message_id) == self.days.get(message_id):
                continue
            if (message := self.conversation.message(message_id)) is not None:
                self._draw(message)

    def _settings(self) -> None:
        """⋮ › Settings: the chat's own connection and prompt (chat_settings.py)."""
        try:
            stored = self.store.get(self.conversation.id)
        except ValueError:
            stored = None
        if stored is None:
            ui.notify('This conversation was deleted.', type='warning')
            return
        self.conversation.connection, self.conversation.prompt = stored.connection, stored.prompt
        choices = ChatChoices(self.replies.connections, self.replies.presets, self.replies.settings)
        chat_settings_dialog(self.conversation, store=self.store, choices=choices,
                             character=self.characters.store.get(self.conversation.character.id))

    @property
    def path(self) -> str:
        return f'/conversations/{self.conversation.id}'

    def _js(self, code: str) -> None:
        """Run JavaScript in this page's tab (whatever element the current event came from)."""
        self.client.run_javascript(code)

    def _scroll_to_bottom(self) -> None:
        self._js('setTimeout(() => window.scrollTo({top: document.body.scrollHeight}), 150)')

    def _follow(self, box: ui.element | None = None) -> None:
        """What came in by itself: shown, if you're at the end of the chat (FOLLOW_JS): `box`, a reply, from its
        start; else the end."""
        self._js(FOLLOW_REPLY_JS % {'box': 'null' if box is None else box.id})

    def _update_empty_hint(self) -> None:
        self.empty_hint.set_visibility(not self.conversation.messages)

    # -- earlier messages --------------------------------------------------------------

    def _update_older(self) -> None:
        """Above the first message drawn: "Earlier messages" while there are some, then "The start of the
        chat" (as high: what's below doesn't move). Nothing for a chat that was drawn whole from the start."""
        more = self.shown_from > 0
        self.older.set_visibility(more or self.had_older)
        self.older_button.set_visibility(more)
        self.older_start.set_visibility(not more)
        self.had_older = self.had_older or more

    def _load_older(self, down_to: int | None = None) -> None:
        """Draw the messages before those drawn: MORE_MESSAGES of them, or all of them from `down_to` on."""
        start = max(0, self.shown_from - MORE_MESSAGES) if down_to is None else max(0, min(down_to, self.shown_from))
        older = self.conversation.messages[start:self.shown_from]
        for i, message in enumerate(older):
            self._add_box(message)
            self.boxes[message.id].move(self.list, target_index=1 + i)  # (right after the control)
        self.shown_from = start
        self._update_older()
        if older and self.marker_after and self.marker_after in {m.id for m in older}:
            self._show_marker()  # its message is here now
            on, pulsing = self.link_wanted
            self._link(on, pulsing=pulsing)
        self._js(OLDER_DONE_JS % {'control': self.older.id})

    # -- messages ----------------------------------------------------------------------

    def _add_box(self, message: ChatMessage) -> None:
        with self.list:
            box = ui.element('div').classes('w-full chat-box').mark(f'message-{message.id}')
        self.boxes[message.id] = box
        self._draw(message)

    def _redraw(self, message_id: str) -> None:
        message = self.conversation.message(message_id)
        if message and message_id in self.boxes:
            self._draw(message)

    def _draw(self, message: ChatMessage) -> None:
        box = self.boxes[message.id]
        box.clear()
        mine = message.role == 'user'
        name, image = (self.user_name, self.user_image) if mine else (self.char_name, self.char_image)
        editing = self.editing == message.id
        above, inside = self.drawn_days[message.id] = self.days.get(message.id, (None, ()))
        if above is not None:
            with box:
                self._day_divider(above)
        with box, ui.element('div').classes('chat-row ' + ('mine' if mine else 'theirs')):
            avatar = thumbnail(name, image).classes('chat-avatar')
            # A tap: their page, as ⋮ › Character description (or yours, as ⋮ › Your persona)
            view, found, label = (self._view_persona, self.persona_found, 'Your persona') if mine else \
                (self._view_character, self.character_found, 'Character description')
            if found:
                avatar.classes('chat-avatar-link').props(f'role=button tabindex=0 aria-label="{label}"') \
                    .on('click', view).on('keydown.enter', view) \
                    .mark('persona-picture' if mine else 'character-picture')
            with ui.element('div').classes('chat-bubble' + (' editing' if editing else '')):
                with ui.row().classes('w-full items-center no-wrap gap-2 chat-head'):
                    ui.label(name).classes('chat-name')
                    ui.label(short_time(message.created_at) + (', edited' if message.edited_at else '')) \
                        .classes('chat-time')
                    if not editing:
                        self._menu(message)
                if editing:
                    self._editor(message)
                elif self.rewriting == message.id and not self.extending:
                    self._replying_text()
                else:
                    # Cleaned here (message_html), and again in the browser (DOMPurify). Cut where a new day starts
                    for day, piece in split_at_days(message.content, inside):
                        if day is not None:
                            self._day_divider(day, inside=True)
                        MarkdownView(self._shown(message, piece), extras=MARKDOWN, clean=message_html) \
                            .classes('chat-text')
                    if self.rewriting == message.id:  # extending it
                        self._replying_text('Extending').classes('mt-1').mark('extending')
                if editing or self.rewriting == message.id:
                    pass
                elif message.greeting and self.conversation.can_choose_greeting:
                    self._greeting_picker(message)
                elif self.conversation.can_change_reply and message is self.conversation.messages[-1]:
                    self._reply_picker(message)

    @staticmethod
    def _day_divider(day: int, *, inside: bool = False) -> None:
        """A line with the day on it: where a new day of the story starts (days.py), between messages or `inside`
        one."""
        with ui.element('div').classes('day-divider' + (' inside' if inside else '')) \
                .props(f'role=separator aria-label="Day {day}"').mark('day-divider'):
            ui.element('div').classes('day-rule')
            ui.label(f'Day {day}').classes('day-label')
            ui.element('div').classes('day-rule')

    def _replying_text(self, word: str = 'Replying') -> ui.html:
        """"Replying…" (or `word`), animated; first "Vectorizing…" while vector search prepares (vectors.py), or
        "Finishing the memory…" while the reply waits for it (replies.py)."""
        self.reply_word = word
        self.reply_label = ui.html(waiting(self.waiting_word or word), sanitize=False).classes('chat-replying')
        return self.reply_label

    @staticmethod
    def _first_of(job: Job) -> str:
        return 'Vectorizing' if job.vectorizing else 'Finishing the memory' if job.finishing_memory else ''

    def _job_progress(self, job: Job) -> None:
        """The reply's job started or stopped doing something first: say so, in place of "Replying…"."""
        if self.client.is_deleted or self._first_of(job) == self.waiting_word:
            return
        self.waiting_word = self._first_of(job)
        if self.reply_label is not None and not self.reply_label.is_deleted:
            self.reply_label.set_content(waiting(self.waiting_word or self.reply_word))

    def _menu(self, message: ChatMessage) -> None:
        """The ⋯ button. Its menu is filled when it's opened (see the notes at the top)."""
        if self.rewriting == message.id:
            return
        with ui.button(icon='more_horiz', on_click=lambda: self._open_menu(menu, message.id)) \
                .props('flat round dense size=sm aria-label="Message actions"').classes('chat-actions') \
                .mark('actions'):
            menu = ui.menu().props('no-parent-event')

    def _open_menu(self, menu: ui.menu, message_id: str) -> None:
        message = self.conversation.message(message_id)
        if message is None:
            return
        menu.clear()
        with menu:
            ui.menu_item('Copy', lambda: ui.notify('Copied')) \
                .on('click', js_handler=copy_js(message.content)).mark('menu-copy')
            ui.menu_item('Edit', lambda: self._start_edit(message.id)).mark('menu-edit')
            if message.role == 'user':
                ui.menu_item('See prompt', lambda: self._show_prompt(message.id)).mark('menu-prompt')
            elif message.role == 'assistant' and not message.greeting:
                ui.menu_item('Details', lambda: self._show_details(message)).mark('menu-details')
            if self.summaries_on:
                ui.menu_item('See summary', lambda: self._show_summary(message.id)).mark('menu-summary')
            if message.role == 'assistant' and not message.greeting:
                ui.menu_item('Fork from here', lambda: self._fork(message.id)).mark('menu-fork')
            if not message.greeting:
                ui.menu_item('Delete', lambda: self._delete(message.id)) \
                    .classes('text-negative').mark('menu-delete')
        menu.open()

    def _fork(self, message_id: str) -> None:
        """A new chat: this one up to and including this reply, with its memory as far as it had read. Opened."""
        c = self.conversation
        if self.busy or self.replies.running(c.id):
            ui.notify(BUSY_TEXT)
            return
        try:
            fork = self.store.fork(c.id, message_id)
        except (KeyError, ValueError, OSError) as e:
            ui.notify(f'The chat couldn\'t be forked: {e}', type='negative')
            return
        ui.notify(f'Forked as "{fork.title}"')
        ui.navigate.to(f'/conversations/{fork.id}')

    def _greeting_picker(self, message: ChatMessage) -> None:
        def step(direction: int) -> None:
            self.conversation.choose_greeting(direction)
            self._save()
            self._redraw(message.id)

        with ui.row().classes('w-full items-center justify-between no-wrap mt-2 chat-pick'):
            ui.button(icon='chevron_left', on_click=lambda: step(-1)) \
                .props('flat round dense aria-label="Previous first message"').mark('greeting-previous')
            ui.label(f'{message.alternative + 1} / {len(message.alternatives)}').classes('text-sm muted')
            ui.button(icon='chevron_right', on_click=lambda: step(1)) \
                .props('flat round dense aria-label="Next first message"').mark('greeting-next')

    def _reply_picker(self, message: ChatMessage) -> None:
        index, count = (message.alternative if message.alternatives else 0), message.versions

        def show(i: int) -> None:
            if self.busy:
                ui.notify(BUSY_TEXT)
                return
            self.conversation.choose_reply(i)
            self._save()
            self.status.clear()
            self._redraw(message.id)

        def forward() -> None:
            if index + 1 < count:
                show(index + 1)
            elif self.busy:
                ui.notify(BUSY_TEXT)
            else:
                self._ask_for_version(message.id)

        with ui.row().classes('w-full items-center justify-between no-wrap mt-2 chat-pick'):
            ui.button(icon='chevron_left', on_click=lambda: show(index - 1)) \
                .props('flat round dense aria-label="Previous reply"').mark('reply-previous') \
                .set_enabled(index > 0)
            ui.label(f'{index + 1} / {count}').classes('text-sm muted').mark('reply-count')
            last = index + 1 == count
            with ui.button(icon='chevron_right', on_click=forward) \
                    .props(f'flat round dense aria-label="{"Another reply" if last else "Next reply"}"') \
                    .mark('reply-next'):
                ui.tooltip('Ask for another reply' if last else 'Next reply')

    # -- editing -----------------------------------------------------------------------

    def _start_edit(self, message_id: str) -> None:
        if self.busy:
            ui.notify(BUSY_TEXT)
            return
        previous, self.editing = self.editing, message_id
        if previous:
            self._redraw(previous)
        self._redraw(message_id)

    def _editor(self, message: ChatMessage) -> None:
        def save() -> None:
            text = (editor.value or '').strip()
            if not text:
                ui.notify('A message can\'t be empty. Delete it instead.', type='warning')
                return
            if self.busy:
                ui.notify(BUSY_TEXT)
                return
            if text != message.content:
                self.conversation.edit(message.id, text)
                self._save()
            stop()

        def stop() -> None:
            self.editing = None
            self._redraw(message.id)

        editor = ui.textarea(value=message.content) \
            .props('autogrow outlined dense autofocus input-style="max-height: 60vh"').classes('w-full mt-1') \
            .mark('edit-input')
        editor.on('keydown.ctrl.enter', save).on('keydown.meta.enter', save).on('keydown.esc', stop)
        with ui.row().classes('w-full justify-end gap-2 mt-2'):
            ui.button('Cancel', on_click=stop).props('flat dense').mark('edit-cancel')
            ui.button('Save', on_click=save).props('dense').classes('px-3').mark('edit-save')

    # -- deleting ----------------------------------------------------------------------

    async def _delete(self, message_id: str) -> None:
        if self.busy:
            ui.notify(BUSY_TEXT)
            return
        c = self.conversation
        message = c.message(message_id)
        if message is None:
            return
        after = len(c.messages) - c.messages.index(message) - 1
        text = 'This message will be deleted.' if not after else \
            f'This message and the {plural(after, "message")} after it will be deleted.'
        if not await confirm('Delete this message?', f'{text} This can\'t be undone.', 'Delete'):
            return
        if self.busy:  # a reply started while the dialog was open (from another tab)
            ui.notify(BUSY_TEXT)
            return
        deleted = c.delete_from(message_id)
        self.store.delete_message_files(c.id, [m.id for m in deleted])
        self._save()
        for m in deleted:
            box = self.boxes.pop(m.id, None)
            if box is not None:
                box.delete()
        self.shown_from = min(self.shown_from, len(c.messages))  # (the first drawn may be gone: earlier ones
        self._update_older()                                       # come as the control is in view again)
        if self.editing in {m.id for m in deleted}:
            self.editing = None
        if c.messages:
            self._redraw(c.messages[-1].id)  # now the last one: its < and > may be back
        self._update_empty_hint()
        self._show_status()
        if not self.replies.remembering(c.id):
            self._show_memory_box()  # what the memory learnt from the deleted messages is undone

    # -- sending and replies -----------------------------------------------------------

    def _send_or_stop(self, e: GenericEventArguments) -> None:
        """Send (the field's text, as it was pressed: it comes with the press), or, with nothing written, the
        menu; or, while a reply is on its way, Stop: not right after it started (SEND_GUARD: a second press, by
        mistake, as the keyboard closed)."""
        text = e.args[0] if isinstance(e.args, list) and e.args else e.args  # (none from tests: {})
        try:
            if self.busy:
                if time.monotonic() - self.busy_since >= SEND_GUARD:
                    self.replies.stop(self.conversation.id)
                return
            if isinstance(text, str):
                self.input.value = text
            if not (self.input.value or '').strip():
                self._open_send_menu()
            else:
                self.send()
        finally:
            self._sent()

    def _open_send_menu(self) -> None:
        """With nothing written: what the AI can do without a message from you."""
        c = self.conversation
        if c.can_change_reply:
            extend = 'The AI goes on with its last message: say, if it stopped mid-sentence'
        elif c.messages and c.messages[-1].role == 'user':
            extend = 'The last message is yours'
        else:
            extend = 'There\'s no reply from the AI yet'
        if not c.messages:
            go_on = f'{self.char_name} writes the first message'
        elif c.messages[-1].role == 'user':
            go_on = f'{self.char_name} replies to your last message'
        else:
            go_on = f'{self.char_name} goes on, without a message from you'
        self.send_menu.clear()
        with self.send_menu:
            _menu_choice('read_more', 'Extend the last reply', extend, self._extend_reply,
                         enabled=c.can_change_reply).mark('extend-reply')
            _menu_choice('double_arrow', 'Continue the scene', go_on, self._continue_scene).mark('continue-scene')
        self.tooltip.run_method('hide')  # it would cover the menu
        self.send_menu.open()

    def _extend_reply(self) -> None:
        c = self.conversation
        if self.busy:
            ui.notify(BUSY_TEXT)
        elif c.can_change_reply:
            self._js(BLUR_JS)
            self._memory_notice_read()
            self._wait_for(self.replies.start(c.id, version_of=c.messages[-1].id, extend=True))

    def _continue_scene(self) -> None:
        if self.busy:
            ui.notify(BUSY_TEXT)
            return
        self._js(BLUR_JS)
        self._memory_notice_read()
        self._wait_for(self.replies.start(self.conversation.id, continue_scene=True))

    def _memory_notice_read(self) -> None:
        """The chat goes on (a message sent, the scene continued, a reply extended or written again): the memory's
        notice is read by now, and goes. Not while it's being updated, nor while it's paused (waiting for Retry)."""
        c = self.conversation
        if not self.replies.remembering(c.id) and not (self.memory_on and self.replies.paused(c.id)):
            self.memory_box.clear()
            self._link(False)

    @property
    def _send_tooltip(self) -> str:
        return 'Send (Return)' if self.return_sends else 'Send (Ctrl+Return)'

    def _return_key(self, e: GenericEventArguments) -> None:
        text = e.args[0] if isinstance(e.args, list) and e.args else e.args
        if isinstance(text, str) and not self.busy:
            self.input.value = text
        self.send()
        self._sent()

    def _sent(self) -> None:
        """The press reached the app: the button's spinner goes (SENT_JS)."""
        self._js(SENT_JS.replace('BUTTON', str(self.button.id)))

    def send(self) -> None:
        text = (self.input.value or '').strip()
        if self.busy or not text:
            return
        c = self.conversation
        self.input.value = ''
        self._memory_notice_read()
        message = c.add('user', text)
        self._save()
        if len(c.messages) >= 2:
            self._redraw(c.messages[-2].id)  # no longer the last message: its < and > go
        self._add_box(message)
        self._update_empty_hint()
        self._ask_for_reply()

    def _ask_for_reply(self) -> None:
        self._js(BLUR_JS)  # closes the keyboard on phones
        self._wait_for(self.replies.start(self.conversation.id))

    def _ask_for_version(self, message_id: str) -> None:
        self._js(BLUR_JS)
        self._memory_notice_read()
        self._wait_for(self.replies.start(self.conversation.id, version_of=message_id))

    def _wait_for(self, job: Job) -> None:
        self._set_busy(True)
        self.status.clear()
        self.waiting_word = self._first_of(job)
        job.on_progress(self._job_progress)
        if job.version_of:  # "Replying…" in the reply itself ("Extending…" under it)
            self.rewriting, self.extending = job.version_of, job.extend
            self._redraw(job.version_of)
        else:
            with self.status, ui.element('div').classes('chat-row theirs').mark('replying'):
                thumbnail(self.char_name, self.char_image).classes('chat-avatar')
                with ui.element('div').classes('chat-bubble chat-waiting'):
                    self._replying_text()
        self._scroll_to_bottom()
        job.on_done(self._reply_done)

    def _reply_done(self, job: Job) -> None:
        if self.client.is_deleted or self.list.is_deleted:  # the page was closed or left: nothing to show
            return
        with self.status:
            fresh = self.store.get(self.conversation.id)
            if fresh is not None:
                self.conversation = fresh
            self.rewriting, self.extending, self.waiting_word = None, False, ''
            self._update_days()  # (before the new boxes: they're drawn with them)
            if job.note and job.note not in self.notes_shown:  # vector search was on, but couldn't be used
                self.notes_shown.add(job.note)
                ui.notify(job.note, type='warning', multi_line=True)
            messages = self.conversation.messages
            self.shown_from = min(self.shown_from, len(messages))
            added = [m for m in messages[self.shown_from:] if m.id not in self.boxes]  # (not the earlier ones)
            for message in added:
                self._add_box(message)
            if added:
                if (index := messages.index(added[0])) > 0:
                    self._redraw(messages[index - 1].id)  # no longer the last: its < and > go
                self._update_empty_hint()
            if job.version_of:
                self._redraw(job.version_of)  # the new version, or the one shown before if it failed
            self._set_busy(False)
            self._show_status(job)
            if job.details and job.details.finish_reason == 'length':
                ui.notify('The reply was cut off at the max reply length. See its ⋯ menu, Details.',
                          type='warning')
            # The reply, from its start (the end, for one extended: its new part); if you're at the end
            reply = None if job.extend else job.version_of or (added[-1].id if added else None)
            self._follow(self.boxes.get(reply) if reply else None)
            if (memory := self.replies.remembering(self.conversation.id)) and memory is not self.memory_job:
                self._wait_for_memories(memory, scroll=False)  # there was a batch to read: the memory is updated
            self._js(FOCUS_JS.format(id=self.input.id))

    # -- memories ----------------------------------------------------------------------

    def _memory_bubble(self, marker: str, *, linked: bool = False) -> ui.element:
        """A bubble at the bottom of the chat, with the memory icon; returns its inside.

        `linked`: it's about the point the dashed line marks, so a line on the left joins them.
        """
        self.memory_box.clear()
        with self.memory_box, ui.element('div').classes('chat-row theirs' + (' memory-linked' if linked else '')) \
                .mark(marker):
            with ui.element('div').classes('profile-thumb chat-avatar'):
                ui.icon(MEMORY_ICON, size='sm')
            bubble = ui.element('div').classes('chat-bubble chat-waiting chat-memory')
        self._link(linked)
        return bubble

    # -- the dashed line ---------------------------------------------------------------

    def _place_marker(self, message_id: str, text: str) -> None:
        """Put the dashed line right after this message (or hide it: '' or a message that's not here, or not
        drawn yet: an earlier one, see _load_older)."""
        self.marker_after = message_id or None
        box = self.boxes.get(message_id)
        if not self.memory_on or box is None:
            self.marker.set_visibility(False)
            return
        boxes = [child for child in self.list.default_slot.children if child is not self.marker]
        self.marker.move(self.list, target_index=boxes.index(box) + 1)
        self.marker_label.set_text(text)
        self.marker.set_visibility(True)

    def _show_marker(self) -> None:
        """Place the dashed line for the memory as it is, or as it's being updated."""
        job = self.replies.remembering(self.conversation.id)
        if job and job.groups:  # (the batch being read)
            self._place_marker(job.groups[min(job.at, len(job.groups) - 1)][-1], 'Reading up to here…')
        else:
            self._place_marker(self.store.memories.get(self.conversation.id).read_until, 'Remembered up to here')

    def _link(self, on: bool, *, pulsing: bool = False) -> None:
        """Show (or hide) the line on the left joining the dashed line to the memory bubble. (Asked for while
        the dashed line isn't drawn, it's shown once it is: see _load_older.)"""
        self.link_wanted = (on, pulsing)
        on = on and self.marker.visible
        self.page_column.classes(add='memory-threaded' if on else None, remove=None if on else 'memory-threaded')
        pulse = on and pulsing
        self.page_column.classes(add='memory-pulsing' if pulse else None, remove=None if pulse else 'memory-pulsing')

    def _scroll_to_marker(self) -> None:
        c, after = self.conversation, self.marker_after
        if after and after not in self.boxes and (message := c.message(after)) is not None:
            self._load_older(down_to=max(0, c.messages.index(message) - 1))  # (and the one before it)
        self._js(f'setTimeout(() => getHtmlElement({self.marker.id})'
                 '?.scrollIntoView({behavior: "smooth", block: "center"}), 150)')  # (once drawn)

    def _wait_for_memories(self, job: Job, *, scroll: bool = True) -> None:
        """The memory being updated, in the background: a bubble at the bottom says so. `scroll`: to the end, to see
        it (asked for: Retry). Not right after a reply: the page shows the reply (_reply_done)."""
        self.memory_job = job
        self._show_marker()
        count = f' from {plural(len(job.reading), "message")}' if job.reading else ''
        with self._memory_bubble('memory-writing', linked=True):
            with ui.row().classes('items-baseline gap-2 no-wrap'):
                ui.html(f'Updating the memory{count}<span class="chat-dots" aria-hidden="true">'
                        '<span>.</span><span>.</span><span>.</span></span>', sanitize=False).classes('chat-replying')
                progress = ui.label(job.progress).classes('text-sm muted')
            with ui.row().classes('w-full justify-end gap-1 mt-1'):
                ui.button('Show', icon='north', on_click=self._scroll_to_marker) \
                    .props('flat dense no-caps').mark('memory-show')
                ui.button('Stop', icon='stop', on_click=lambda: self.replies.stop_memory(self.conversation.id)) \
                    .props('flat dense no-caps').mark('memory-stop')
        self._link(True, pulsing=True)
        def progressed(j: Job) -> None:
            if not progress.is_deleted:
                progress.set_text(j.progress)
                self._show_marker()  # (the next batch: the line moves down)
        job.on_progress(progressed)
        if scroll:
            self._scroll_to_bottom()
        job.on_done(self._memories_done)

    def _memories_done(self, job: Job) -> None:
        if self.client.is_deleted or self.list.is_deleted:
            return
        with self.memory_box:
            if (following := self.replies.remembering(self.conversation.id)) is not None:
                self._wait_for_memories(following, scroll=False)  # (asked for again meanwhile: it goes on)
                return
            self.memory_job = None
            self._show_memory_box(job)
            self._follow()  # (scrolled up to read: you stay there)

    def _show_memory_box(self, job: Job | None = None) -> None:
        """At the bottom: what the memory's last update brought, or why it failed (after opening the page: while
        the chat is as it was then). Places the dashed line too."""
        self.memory_box.clear()
        self._link(False)
        self._show_marker()
        c = self.conversation
        if job is None:
            last = self.replies.last_memory(c.id)
            if last and last.finished and c.messages and last.reply_to == c.messages[-1].id:
                job = last
        paused = self.replies.paused(c.id) if self.memory_on else None
        failed = (paused.stopped, paused.error, paused.request) if paused is not None else \
            (job.stopped, job.error, job.request) if job is not None and (job.error or job.stopped) else None
        if failed is None and job is None:
            return
        if failed is not None:  # (paused: said until you retry, whatever came since)
            stopped, error, request_id = failed
            text = 'You stopped the memory.' if stopped else f'The memory wasn\'t updated: {error}'
            request = self.store.memory_requests.get(c.id, request_id) if request_id else None
            with self._memory_bubble('memory-status'):
                ui.label(text).classes('text-sm ' + ('muted' if stopped else 'text-negative'))
                if paused is not None:
                    ui.label('No update starts by itself until you retry: replies go on without the messages it '
                             'hasn\'t read.').classes('text-xs muted').mark('memory-paused')
                with ui.row().classes('w-full justify-end gap-2 mt-1'):
                    if request is not None:
                        ui.button('Details', icon='receipt_long', on_click=lambda: show_memory_request(
                            request, positions={m.id: i for i, m in enumerate(c.messages, start=1)})) \
                            .props('flat dense no-caps').mark('memory-details')
                    if 'Settings' in error:
                        ui.button('Settings', on_click=lambda: ui.navigate.to('/settings')).props('flat dense no-caps')
                    ui.button('Retry', icon='refresh', on_click=self._retry_memories) \
                        .props('flat dense no-caps').mark('memory-retry')
            return
        source = f' from {plural(len(job.reading), "message")}' if job.reading else ''
        with self._memory_bubble('memory-status', linked=True):
            if not job.summary:
                ui.label(f'Memory checked{source}: nothing new to keep.').classes('text-sm muted')
            else:
                ui.label(f'Memory updated{source}: {job.summary}.').classes('text-sm text-weight-medium')
            with ui.row().classes('w-full justify-end gap-1 mt-1'):
                ui.button('Show', icon='north', on_click=self._scroll_to_marker) \
                    .props('flat dense no-caps').mark('memory-show')
                ui.button('See', icon='visibility', on_click=lambda: ui.navigate.to(f'{self.path}/memories')) \
                    .props('flat dense no-caps').mark('memory-review')

    def _retry_memories(self) -> None:
        job = self.replies.start_memory(self.conversation.id, retry=True)  # (the pause ends)
        if job is None:
            self._show_memory_box()
            ui.notify('Nothing to read now: the memory has every message the prompt will drop soon.')
            return
        self._js(BLUR_JS)
        self._wait_for_memories(job)

    def _set_busy(self, busy: bool, *, stopping: str = 'Stop the reply') -> None:
        if busy and not self.busy:
            self.busy_since = time.monotonic()  # (a Stop right after doesn't count: SEND_GUARD)
        self.busy = busy
        self.input.set_enabled(not busy)
        label = 'Stop' if busy else 'Send'
        self.button.props(f'icon={"stop" if busy else "send"} aria-label="{label}"')
        if busy:  # (for the browser: a press then is a Stop, SEND_CLICK_JS)
            self.button.props('data-busy')
        else:
            self.button.props(remove='data-busy')
        self.tooltip.text = stopping if busy else self._send_tooltip

    def _show_status(self, job: Job | None = None) -> None:
        """Under the messages: why there's no (new) reply, with a Retry button.

        Without `job`, after opening the page: only about your last message, if it has no reply.
        """
        self.status.clear()
        c = self.conversation
        if self.busy:
            return
        last = c.messages[-1] if c.messages else None
        if job is None and (job := self.replies.last(c.id)) and job.version_of:
            job = None  # a failed other version is only mentioned right after it happened
        if job and job.continue_scene and not job.version_of:
            if (last.id if last else '') != job.reply_to or not (job.stopped or job.error):
                return
            text, error = ('You stopped the new message.', False) if job.stopped else \
                (f'No new message: {job.error}', True)
            retry, label = self._continue_scene, 'Retry'
        elif last is None:
            return
        elif job and job.version_of:
            if last.id != job.version_of or not (job.stopped or job.error):
                return
            if job.extend:
                text, error = ('You stopped the extension.', False) if job.stopped else \
                    (f'Not extended: {job.error}', True)
                retry, label = self._extend_reply, 'Retry'
            else:
                text, error = ('You stopped the new reply.', False) if job.stopped else \
                    (f'No new reply: {job.error}', True)
                retry, label = (lambda: self._ask_for_version(last.id)), 'Retry'
        else:
            if last.role != 'user':
                return
            if job and job.reply_to != last.id:
                job = None  # about another message
            if job and job.stopped:
                text, error = 'You stopped the reply.', False
            elif job and job.error:
                text, error = f'No reply: {job.error}', True
            else:
                text, error = f'{self.char_name} hasn\'t replied to your last message.', False
            retry, label = self._ask_for_reply, 'Retry' if job else 'Get a reply'
        with self.status, ui.row().classes('w-full items-center no-wrap gap-2 chat-status').mark('reply-status'):
            ui.icon('error_outline' if error else 'info', size='sm') \
                .classes('text-negative' if error else 'muted')
            ui.label(text).classes('text-sm grow ' + ('text-negative' if error else 'muted'))
            if error and 'Settings' in text:
                ui.link('Settings', '/settings').classes('text-sm')
            ui.button(label, icon='refresh', on_click=retry).props('flat dense no-caps').mark('retry')

    # -- prompts and reply details -----------------------------------------------------

    # (`with self.list`: the element the click came from may be gone, like a closed dialog's button)

    def _show_prompt(self, message_id: str) -> None:
        with self.list:
            show_prompt(self.store.prompts.get(self.conversation.id, message_id),
                        self.conversation.message(message_id), time=short_time, copy_js=copy_js)

    def _shown(self, message: ChatMessage, text: str | None = None) -> str:
        """What a message shows (or `text`, a piece of it): the greeting, its pictures (the character's files, from
        its card: the AI never gets them, see descriptions.py), those whose file is gone left out. Others, as they
        are."""
        text = message.content if text is None else text
        if not message.greeting or 'picture:' not in text:
            return text
        images = self.characters.store.images
        shown = with_picture_urls(text, lambda name: self.characters.image_url(name)
                                  if images.path(name) is not None else None)
        if 'picture:' in shown:
            shown = PICTURE_SPAN.sub(lambda m: '' if 'picture:' in m.group(0) else m.group(0), shown)
        return shown

    def _show_summary(self, message_id: str) -> None:
        """The summary of the exchange the message is in (story_page.py)."""
        with self.list:
            show_summary(self.conversation.id, message_id, store=self.store, replies=self.replies,
                         names={'user': self.user_name, 'assistant': self.char_name})

    def _show_details(self, message: ChatMessage) -> None:
        details = self.replies.details(self.conversation.id, message)
        version = f'Version {message.alternative + 1} of {message.versions}' if message.alternatives else ''
        if details and details.prompt:  # an extension, or a continued scene: its prompt is kept with it
            def open_prompt() -> None:
                with self.list:
                    show_prompt(details.prompt, None, time=short_time, copy_js=copy_js,
                                title='Prompt for this extension' if details.extends is not None else
                                'Prompt for this message')
        elif details and details.reply_to and self.conversation.message(details.reply_to):
            def open_prompt() -> None:
                self._show_prompt(details.reply_to)
        else:
            open_prompt = None
        with self.list:
            show_reply_details(details, message, time=short_time, version=version, open_prompt=open_prompt)
