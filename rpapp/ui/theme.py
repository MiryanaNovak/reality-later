"""Colors, fonts and widget defaults for the whole app.

Colors are CSS variables: --ink (text), --muted, --page, --surface (cards), --line, and the
accent: --q-primary, its --tint, and --dialogue for words spoken in chats. The accent is one
of ACCENTS, chosen in Settings › Appearance; accent_css() gives the variables for it, added
to every page by add_head(). Each accent has a light-mode color (white text on it, and it as
text on the light backgrounds, both at least 4.5:1) and a lighter dark-mode one (dark text
on it). --dialogue is the accent, darkened (lightened, in dark mode) only if it needs to be
for that 4.5:1 on both chat bubbles, the character's and your tinted one.

The fonts, Figtree and Literata, are served by the app itself, from fonts/ (see fonts.css).
"""
from pathlib import Path

from nicegui import app, ui

from .. import ICONS

FONTS = Path(__file__).parent / 'fonts'

# name -> (label, light mode, dark mode)
ACCENTS: dict[str, tuple[str, str, str]] = {
    'jade': ('Jade', '#1F7A70', '#4DB6A8'),
    'blue': ('Blue', '#2B5CB8', '#7AA7F0'),
    'violet': ('Violet', '#6A48C2', '#A893F2'),
    'rose': ('Rose', '#B03A5B', '#F08DA8'),
    'amber': ('Amber', '#8E5510', '#F0B456'),
    'slate': ('Slate', '#4A5568', '#A9B6CA'),
}
DEFAULT_ACCENT = 'jade'
PRIMARY, PRIMARY_DARK = ACCENTS[DEFAULT_ACCENT][1:]

# --page and --surface, light and dark; --tint is the accent at this opacity
LIGHT_PAGE, LIGHT_SURFACE, LIGHT_TINT = '#F3F5F7', '#FFFFFF', .10
DARK_PAGE, DARK_SURFACE, DARK_TINT = '#13161D', '#1B1F28', .16

# The parts of a prompt in its dialog's chart (prompt_view.py): key -> (light, dark). Eight hues of a categorical
# palette checked for colour-blind eyes, in an order where the parts that are next to each other in a prompt
# stay apart; a module's instructions, and lore and memories among the messages: the color of their kind, halfway
# to the surface; the hidden instruction (and the parts of the first saved prompts): a gray.
SHARE_COLORS = {
    'instructions': ('#257DE0', '#338CED'),
    'modules': ('#92BEF0', '#27568B'),
    'character': ('#F2A600', '#D28E05'),
    'persona': ('#EE7FAC', '#E24D8B'),
    'examples': ('#008A17', '#0AAC23'),
    'lore': ('#6A4CE2', '#9887EF'),
    'lore-chat': ('#B5A6F1', '#5A538C'),  # (lore too, among the messages: paler)
    'memories': ('#F47230', '#E76624'),
    'memories-chat': ('#FAB998', '#814326'),  # (memories too, among the messages: paler)
    'summaries': ('#007FA3', '#1A76A8'),  # (just before the messages, after memories)
    'messages': ('#00B894', '#00A888'),
    'final': ('#EC4647', '#EB6263'),
    'final-modules': ('#F6A3A3', '#834146'),
    'hidden': ('#8A90A0', '#969CAB'),
    'prefill': ('#9C087D', '#A632BF'),  # (last: next to the final and hidden instructions, and the instructions' blue)
    'other': ('#8A90A0', '#969CAB'),
}
SHARES_LIGHT = ' '.join(f'--share-{key}: {light};' for key, (light, _) in SHARE_COLORS.items())
SHARES_DARK = ' '.join(f'--share-{key}: {dark};' for key, (_, dark) in SHARE_COLORS.items())

# The browser's icons (rpapp/icons/web/): the tab's (NiceGUI also links favicon.ico, see main.py), the
# iPhone's and iPad's home screen, and Android's (manifest.json)
ICON_LINKS = (
    '<link rel="icon" href="/icons/favicon.svg" type="image/svg+xml">'
    '<link rel="icon" href="/icons/favicon-32.png" sizes="32x32" type="image/png">'
    '<link rel="apple-touch-icon" href="/icons/apple-touch-icon.png">'
    '<link rel="manifest" href="/icons/manifest.json">'
)

# Comments in the texts for the AI, in green in their fields (comments.js, rpapp/comments.py): light, dark (Rider's)
COMMENT_LIGHT, COMMENT_DARK = '#2E7D32', '#85C46C'  # (5.1:1 on the light surface, 7.9:1 on the dark one)
# Their @if lines (conditions.py), as code editors show keywords: light, dark (Rider's). 9.9:1, 5.6:1
DIRECTIVE_LIGHT, DIRECTIVE_DARK = '#0033B3', '#6C95EB'
COMMENTS_JS = (Path(__file__).parent / 'comments.js').read_text(encoding='utf-8')

HEAD = f'''
{ICON_LINKS}
<link rel="stylesheet" href="/fonts/fonts.css">
<style>
  :root {{
    --ink: #1D2233; --muted: #5B6376; --page: {LIGHT_PAGE}; --surface: {LIGHT_SURFACE};
    --line: #DDE2E8; --comment: {COMMENT_LIGHT}; --directive: {DIRECTIVE_LIGHT};
    {SHARES_LIGHT}
  }}
  .body--dark {{
    --ink: #E7E9EE; --muted: #A2A9B7; --page: {DARK_PAGE}; --surface: {DARK_SURFACE};
    --line: #2C313D; --comment: {COMMENT_DARK}; --directive: {DIRECTIVE_DARK};
    {SHARES_DARK}
  }}
  body {{
    font-family: 'Figtree', system-ui, -apple-system, 'Segoe UI', sans-serif;
    background: var(--page) !important; color: var(--ink); font-size: 15px;
  }}
  /* Red, like the jade, is lighter in dark mode to stay readable. */
  .body--dark {{ --q-negative: #F2766B !important; }}
  /* On those lighter colors, filled buttons need dark text. This has to sit in NiceGUI's "overrides"
     layer: Quasar's forced text colors live in a CSS layer, which plain rules can't beat. */
  @layer overrides {{
    .body--dark .q-btn.bg-primary {{ color: #0E1116 !important; }}
    .body--dark .q-btn.bg-negative {{ color: #1A0B09 !important; }}
  }}

  .app-header {{
    background: var(--surface); color: var(--ink); border-bottom: 1px solid var(--line);
    height: 57px;  /* the same with a second line or without: the menu on phones starts right under it */
  }}
  /* Keep the header (and its menu button) above the menu when the menu overlays the page on phones. */
  .q-header {{ z-index: 3001; }}
  .q-drawer--mobile {{ top: 57px !important; }}
  /* The top bar's page part (widgets.page_bar): back arrow, title and second line, buttons, ⋮ menu */
  .app-bar {{ display: flex; align-items: center; gap: 4px; flex: 1; min-width: 0; height: 100%; }}
  .app-bar-titles {{ flex: 1; min-width: 0; gap: 0; padding-left: 4px; }}
  .app-bar-title, .app-bar-subtitle {{
    width: 100%; white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
  }}
  .app-bar-title {{
    font-family: 'Literata', Georgia, serif; font-weight: 600; font-size: 1.25rem; line-height: 1.3;
  }}
  .app-bar-subtitle {{ font-size: .8rem; line-height: 1.25; color: var(--muted); }}
  .app-bar-actions {{ flex-wrap: nowrap; gap: 8px; margin-left: 8px; }}
  /* On phones, its buttons show their icon only (their name stays, for screen readers: aria-label) */
  @media (max-width: 599px) {{
    .app-bar-title {{ font-size: 1.1rem; }}
    .app-bar-actions {{ gap: 4px; }}
    .app-bar-actions .q-btn .q-btn__content > .q-icon {{ margin-right: 0; }}
    .app-bar-actions .q-btn {{ padding: 4px 8px; min-width: 40px; }}
    /* (Quasar's .block is display: block !important, in a CSS layer: only this layer beats it) */
    @layer overrides {{ .app-bar-actions .q-btn .q-btn__content > .block {{ display: none !important; }} }}
  }}
  .app-drawer {{ background: var(--surface) !important; border-right: 1px solid var(--line); }}
  /* A field's cheat sheet (cheat_sheet.py): at the right; on narrow screens over the page, never all of its width */
  .cheat-sheet {{ background: var(--surface) !important; border-left: 1px solid var(--line); }}
  @media (max-width: 1023px) {{ .q-drawer:has(> .cheat-sheet) {{ max-width: calc(100vw - 40px); }} }}
  .cheat-sheet-row {{ margin-bottom: -10px; }}
  .cheat-sheet-button {{ font-size: .8125rem; padding: 2px 6px; }}
  .cheat-sheet-button .q-icon {{ font-size: 1.05rem; }}
  .cheat-sheet-names {{ display: grid; grid-template-columns: auto 1fr; gap: 4px 10px; align-items: baseline; }}
  .cheat-sheet-names.stacked {{ grid-template-columns: 1fr; gap: 0; }}
  .cheat-sheet-names.stacked > :nth-child(even) {{ padding-left: 12px; margin-bottom: 6px; }}
  .nav-item {{ border-radius: 10px; margin: 2px 8px; color: var(--ink); min-height: 44px; align-self: stretch; }}
  .nav-item.q-item--active {{ background: var(--tint); color: var(--q-primary); font-weight: 600; }}
  .nav-divider {{ margin: 6px 16px; }}
  /* The menu's last lines (menu_links.py): small; at its bottom when there's room (the space left goes
     above them), else right after its entries */
  .menu-links {{
    margin: auto 8px 0; align-self: stretch; padding-top: 10px; border-top: 1px solid var(--line);
    display: flex; flex-direction: column; gap: 2px;
  }}
  .menu-links-row {{ display: flex; flex-wrap: wrap; margin-left: -4px; }}
  .menu-links-row .q-btn {{ font-size: .8rem; font-weight: 500; min-height: 28px; padding: 2px 4px; }}
  .menu-version {{ color: var(--muted); font-size: .75rem; }}
  .contact-address {{ font-weight: 600; font-size: 1.05rem; overflow-wrap: anywhere; user-select: all; }}

  .app-content {{ width: 100%; max-width: 780px; margin: 0 auto; padding: 8px 0 72px; gap: 20px; }}
  .page-title {{
    font-family: 'Literata', Georgia, serif; font-size: 1.9rem; font-weight: 600;
    line-height: 1.15; letter-spacing: -0.01em;
  }}
  .muted {{ color: var(--muted); }}
  a.nicegui-link {{ color: var(--q-primary); text-underline-offset: 2px; }}
  .panel {{
    background: var(--surface); border: 1px solid var(--line); border-radius: 14px;
    padding: 18px; width: 100%;
  }}
  .panel-title {{ font-weight: 600; font-size: 1.05rem; }}
  /* A dropdown choice on two lines: its name, then where it comes from (chat_settings.py) */
  .two-line-choice .q-field__native {{ min-width: 0; }}
  .choice-lines {{ min-width: 0; max-width: 100%; padding: 2px 0; }}
  .choice-name {{ white-space: normal; overflow-wrap: anywhere; line-height: 1.3; }}
  .choice-where {{ font-size: .8rem; line-height: 1.3; color: var(--muted); }}
  .module-box {{ border: 1px solid var(--line); border-radius: 12px; padding: 14px; }}  /* a prompt's module */
  .tracked-field {{ border: 1px solid var(--line); border-radius: 12px; padding: 12px; }}  /* a field tracked about you */
  .section-title {{ font-family: 'Literata', Georgia, serif; font-weight: 600; font-size: 1.35rem; }}
  .panel.fold {{ padding: 0; }}
  .panel.fold > .q-expansion-item__container > .q-item {{ padding: 14px 18px; border-radius: 14px; }}
  .panel.fold .q-expansion-item__content {{ padding: 0; }}
  .panel.fold .nicegui-expansion-content {{ padding: 4px 18px 18px; }}
  .item-grid.inset {{ padding: 0 19px; }}  /* (as a folder's grid is: its border, then its padding above) */
  .panel.fold > .q-expansion-item__container > .q-item .q-item__label {{ font-weight: 600; font-size: 1.05rem; }}
  .panel.fold > .q-expansion-item__container > .q-item .q-item__label--caption {{
    font-weight: 400; font-size: .85rem; color: var(--muted);
  }}
  .panel.fold .fold-title {{ font-weight: 600; font-size: 1.05rem; }}
  .panel.fold .fold-caption {{ font-size: .85rem; color: var(--muted); margin-top: 2px; }}
  /* A hint under a field can take two lines on phones: let it push what follows down rather than overlap it. */
  .q-field--with-bottom {{ padding-bottom: 0; }}
  .q-field__bottom--animated {{ position: static; transform: none; }}
  .field-grid {{ display: grid; grid-template-columns: 1fr; gap: 12px; width: 100%; }}
  @media (min-width: 600px) {{ .field-grid {{ grid-template-columns: 1fr 1fr; }} }}
  .item-list {{ padding: 0; overflow: hidden; }}
  .item-list .q-item {{ padding: 12px 16px; min-height: 64px; }}
  .item-grid {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(150px, 1fr)); gap: 14px; width: 100%; }}
  /* On phones, less room around the cards, for them: the page's sides (NiceGUI's 16px), a folder's padding (18px),
     the grids' gaps (14px). Keep in step with what counts on them: Home's two rows, the editor's card preview. */
  @media (max-width: 599px) {{
    .nicegui-content {{ padding-left: 12px; padding-right: 12px; }}
    .panel.fold .nicegui-expansion-content {{ padding: 4px 10px 12px; }}
    .item-grid.inset {{ padding: 0 11px; }}
    .item-grid {{ gap: 10px; }}  /* (a catalog's .character-grid: after its own rule, below) */
  }}
  .grid-card {{
    background: var(--surface); border: 1px solid var(--line); border-radius: 14px; overflow: hidden;
    cursor: pointer; transition: border-color .15s;
  }}
  .grid-card:hover, .grid-card:focus-visible {{ border-color: var(--q-primary); outline: none; }}
  .grid-card-image {{
    aspect-ratio: 1; background: var(--tint); display: flex; align-items: center; justify-content: center;
    overflow: hidden;
  }}
  .grid-card-picture {{ width: 100%; aspect-ratio: 1; object-fit: cover; display: block; }}
  .thumb-picture {{ width: 100%; height: 100%; object-fit: cover; display: block; }}  /* (list_view.thumbnail) */
  /* Cards off screen: not drawn until they come near it (list_view.py). A golden card's height follows from its
     width; another's is guessed until it's been drawn once, then remembered (auto). */
  .item-grid > .grid-card {{ content-visibility: auto; contain-intrinsic-height: auto 260px; }}
  .grid-card-initials {{
    font-family: 'Literata', Georgia, serif; font-size: 2.6rem; font-weight: 600; color: var(--q-primary);
    letter-spacing: .02em;
  }}
  .profile-identity {{ display: grid; grid-template-columns: 1fr; gap: 18px; width: 100%; }}
  @media (min-width: 600px) {{ .profile-identity {{ grid-template-columns: 180px 1fr; }} }}
  /* A character's Identity: its card as it shows (characters_page.identity_side), as wide as on its page on this
     screen. The editor's content is as wide as the pages' (.app-content): a container, for the rules below, one
     per column count, from the grids' own: the Characters page's .item-grid (minmax(150px, 1fr), 14px gaps; with
     folders, inside their padding and border: 19px a side; on phones, 10px gaps and 11px), a catalog's
     .character-grid the same (never in folders). Keep in step. Without container queries: their smallest. As wide as the page (a catalog's one column, on the
     narrowest phones): into the panel's padding, centered. Nothing in it reacts (inert, nor to the mouse). */
  @media (min-width: 600px) {{ .profile-identity.card-identity {{ grid-template-columns: minmax(220px, auto) 1fr; }} }}
  .app-content:has(.card-preview) {{ container: app-content / inline-size; }}
  .card-preview {{ width: 150px; max-width: calc(100% + 36px); flex: none; pointer-events: none; user-select: none; }}
  @media (min-width: 600px) {{
    @container app-content (width < 314px) {{ .card-preview.list, .card-preview.catalog {{ width: 100cqw; }} }}
    @container app-content (width >= 314px) and (width < 478px) {{ .card-preview.list, .card-preview.catalog {{ width: calc((100cqw - 14px) / 2); }} }}
    @container app-content (width >= 478px) and (width < 642px) {{ .card-preview.list, .card-preview.catalog {{ width: calc((100cqw - 28px) / 3); }} }}
    @container app-content (width >= 642px) and (width < 806px) {{ .card-preview.list, .card-preview.catalog {{ width: calc((100cqw - 42px) / 4); }} }}
    @container app-content (width >= 806px) {{ .card-preview.list, .card-preview.catalog {{ width: calc((100cqw - 56px) / 5); }} }}
    @container app-content (width < 352px) {{ .card-preview.list.inset {{ width: calc(100cqw - 38px); }} }}
    @container app-content (width >= 352px) and (width < 516px) {{ .card-preview.list.inset {{ width: calc((100cqw - 52px) / 2); }} }}
    @container app-content (width >= 516px) and (width < 680px) {{ .card-preview.list.inset {{ width: calc((100cqw - 66px) / 3); }} }}
    @container app-content (width >= 680px) and (width < 844px) {{ .card-preview.list.inset {{ width: calc((100cqw - 80px) / 4); }} }}
    @container app-content (width >= 844px) {{ .card-preview.list.inset {{ width: calc((100cqw - 94px) / 5); }} }}
  }}
  @media (max-width: 599px) {{  /* (the phones' smaller gaps and folder padding: above) */
    @container app-content (width < 310px) {{ .card-preview.list, .card-preview.catalog {{ width: 100cqw; }} }}
    @container app-content (width >= 310px) and (width < 470px) {{ .card-preview.list, .card-preview.catalog {{ width: calc((100cqw - 10px) / 2); }} }}
    @container app-content (width >= 470px) and (width < 630px) {{ .card-preview.list, .card-preview.catalog {{ width: calc((100cqw - 20px) / 3); }} }}
    @container app-content (width >= 630px) and (width < 790px) {{ .card-preview.list, .card-preview.catalog {{ width: calc((100cqw - 30px) / 4); }} }}
    @container app-content (width >= 790px) {{ .card-preview.list, .card-preview.catalog {{ width: calc((100cqw - 40px) / 5); }} }}
    @container app-content (width < 332px) {{ .card-preview.list.inset {{ width: calc(100cqw - 22px); }} }}
    @container app-content (width >= 332px) and (width < 492px) {{ .card-preview.list.inset {{ width: calc((100cqw - 32px) / 2); }} }}
    @container app-content (width >= 492px) and (width < 652px) {{ .card-preview.list.inset {{ width: calc((100cqw - 42px) / 3); }} }}
    @container app-content (width >= 652px) and (width < 812px) {{ .card-preview.list.inset {{ width: calc((100cqw - 52px) / 4); }} }}
    @container app-content (width >= 812px) {{ .card-preview.list.inset {{ width: calc((100cqw - 62px) / 5); }} }}
  }}
  .card-preview .grid-card, .card-preview .character-card {{ cursor: default; }}
  .profile-picture {{
    width: 180px; aspect-ratio: 1; border-radius: 14px; overflow: hidden; background: var(--tint);
    display: flex; align-items: center; justify-content: center;
  }}
  .profile-thumb {{
    width: 40px; height: 40px; flex: none; border-radius: 10px; overflow: hidden; background: var(--tint);
    display: flex; align-items: center; justify-content: center;
    font-family: 'Literata', Georgia, serif; font-weight: 600; font-size: .9rem; color: var(--q-primary);
  }}
  .grid-card {{ display: flex; flex-direction: column; }}
  .grid-card-body {{
    padding: 4px 12px 0; font-size: .875rem; color: var(--muted); white-space: pre-line; overflow-wrap: anywhere;
    flex-grow: 1;
  }}
  .grid-card-foot {{ margin: 10px 12px 12px; }}  /* (a count on the left, a button on the right, or one wide) */
  .grid-card-icon-button {{ min-width: 44px; min-height: 36px; }}  /* (New chat, its icon alone: a finger's size) */
  .card-link.card-count {{ color: var(--muted); font-weight: 400; }}  /* (a count, small, grey: not a button) */
  .card-link.card-count:hover {{ color: var(--q-primary); }}
  /* A character's card (list_view's Row.golden): its height fixed by the golden ratio, whatever it holds. Under
     its square picture, φ (1.618…) times the picture's height: the whole card is 1 + φ = φ² (2.618…) times as
     high as it's wide. The title takes two lines at most; the summary, the room left, cut with … (rpFitCards,
     below); the button stays at the bottom. */
  .grid-card.golden {{ aspect-ratio: 1 / 2.6180339887; min-height: 0; box-sizing: content-box; }}  /* (in its border) */
  .grid-card.golden > * {{ box-sizing: border-box; }}  /* (what's in it, as everywhere: Quasar has them inherit it) */
  .grid-card.golden > .grid-card-image {{ flex: none; }}
  .grid-card-under {{ flex: 1 1 0; min-height: 0; display: flex; flex-direction: column; }}
  .grid-card.golden .grid-card-head {{ flex: 0 1 auto; min-height: 0; overflow: hidden; }}
  .grid-card.golden .grid-card-title {{
    display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden;
  }}
  .grid-card.golden .row-note {{ white-space: normal; }}  /* ("No conversations yet": whole, on phones too) */
  .grid-card.golden .grid-card-body {{ flex: 1 1 0; min-height: 0; overflow: hidden; }}
  .grid-card-text {{ display: -webkit-box; -webkit-box-orient: vertical; overflow: hidden; line-height: 1.4; }}
  .grid-card.golden .grid-card-foot {{ flex: none; }}
  .card-link {{
    color: var(--q-primary); font-size: .85rem; font-weight: 500; cursor: pointer; width: fit-content;
    border-radius: 6px;
  }}
  .card-link:hover {{ text-decoration: underline; }}
  .card-link:focus-visible {{ outline: 2px solid var(--q-primary); outline-offset: 2px; }}
  .tree-group-title {{ font-weight: 600; font-size: 1.05rem; }}
  .picker-folder .q-item__section--avatar .q-icon {{ color: var(--q-primary); }}  /* (personas_page.picker) */
  /* A folder's icon (folders_page.folder_icon): a folder, an emoji or a picture, in its square */
  .folder-icon {{ color: var(--q-primary); }}
  .folder-icon img {{ width: 100%; height: 100%; object-fit: cover; display: block; }}
  .folder-emoji, .emoji-grid .q-btn {{
    font-family: 'Apple Color Emoji', 'Segoe UI Emoji', 'Noto Color Emoji', sans-serif; font-weight: 400;
    font-size: 1.45rem; line-height: 1; color: var(--ink);
  }}
  .folder-icon.small {{ width: 32px; height: 32px; border-radius: 8px; }}
  .folder-icon.small .folder-emoji {{ font-size: 1.15rem; }}
  .folder-icon.big {{ width: 64px; height: 64px; border-radius: 14px; }}
  .folder-icon.big .folder-emoji {{ font-size: 2.2rem; }}
  .emoji-grid {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(40px, 1fr)); gap: 2px; width: 100%; }}
  .emoji-grid .q-btn {{ font-size: 1.35rem; min-height: 40px; padding: 0; }}
  .emoji-grid .q-btn.chosen {{ background: var(--tint); }}
  .tree-items {{ border-left: 2px solid var(--line); margin: 0 0 0 19px; padding-left: 4px; align-self: stretch; }}
  .tree-items .q-item {{ border-radius: 10px; }}
  .grid-card-title {{ font-weight: 600; width: 100%; overflow-wrap: anywhere; line-height: 1.3; }}
  .dialog-card {{ width: min(480px, calc(100vw - 32px)); max-width: none; border-radius: 14px; padding: 20px; gap: 14px; }}
  .browse-list {{ max-height: 55vh; overflow-y: auto; }}
  .browse-list.steady {{ height: 55vh; flex-wrap: nowrap; }}  /* (the list searched: its place doesn't move) */
  .offscreen {{ position: absolute; width: 1px; height: 1px; overflow: hidden; opacity: 0; pointer-events: none; }}

  /* Chat */
  .app-content:has(.chat-page), .nicegui-content:has(.chat-page) {{ padding-bottom: 0; }}
  .chat-page {{ width: 100%; gap: 16px; }}
  .chat-messages {{ display: flex; flex-direction: column; gap: 14px; width: 100%; }}
  /* Earlier messages go in above what you read without moving it: the chat page sees to it (chat_page.py,
     OLDER_JS); the browser's own way, where there's one, would add to it */
  html:has(.chat-messages), body:has(.chat-messages) {{ overflow-anchor: none; }}
  .chat-older {{ display: flex; align-items: center; justify-content: center; min-height: 40px; }}
  .chat-head .chat-actions {{ margin-left: auto; }}
  .chat-row {{ display: flex; gap: 10px; align-items: flex-start; width: 100%; }}
  .chat-row.mine {{ flex-direction: row-reverse; }}
  .chat-avatar {{ flex-shrink: 0; margin-top: 2px; }}
  .chat-avatar-link, .thumb-link {{ cursor: pointer; }}  /* a picture opening its owner's page (chat_page.py,
                                                          list_view.py's thumb_link) */
  .thumb-link:focus-visible {{ outline: 2px solid var(--q-primary); outline-offset: 2px; }}
  .chat-avatar-link:focus-visible {{ outline: 2px solid var(--q-primary); outline-offset: 2px; }}
  .chat-bubble {{
    max-width: min(85%, 620px); min-width: 0; padding: 8px 12px 12px 14px; border-radius: 16px;
    background: var(--surface); border: 1px solid var(--line);
  }}
  .chat-bubble.editing {{ flex-grow: 1; }}
  .chat-row.theirs .chat-bubble {{ border-top-left-radius: 4px; }}
  .chat-row.mine .chat-bubble {{ background: var(--tint); border-color: transparent; border-top-right-radius: 4px; }}
  .chat-name {{ font-weight: 600; font-size: .85rem; }}
  .chat-time {{ font-size: .75rem; color: var(--muted); white-space: nowrap; }}
  /* --chat-text-size: Settings › Appearance, per device (appearance.py) */
  .chat-text {{ font-size: var(--chat-text-size, 1rem); line-height: 1.55; overflow-wrap: anywhere; }}
  .chat-input textarea {{ font-size: var(--chat-text-size, 1rem); }}
  .chat-text p {{ margin: 0 0 .6em; }}
  .chat-text p:last-child {{ margin-bottom: 0; }}
  .chat-text em {{ color: var(--muted); }}
  /* Dialogue: what's in quotation marks, the marks too (dialogue.py) */
  .chat-text .dialogue, .chat-text q {{ color: var(--dialogue, var(--q-primary)); }}
  .chat-text a {{ color: var(--q-primary); text-decoration: underline; text-underline-offset: 2px; }}
  .chat-compose {{
    position: sticky; bottom: 0; z-index: 5; width: 100%; padding: 10px 0 14px;
    background: linear-gradient(to bottom, transparent, var(--page) 14px);
  }}
  .chat-input .q-field__control {{ background: var(--surface); }}
  /* Send, pressed: a spinner at once, until the app has the message (chat_page.py: SEND_CLICK_JS) */
  .chat-compose .q-btn[data-sending] .q-icon {{ opacity: 0; }}
  .chat-compose .q-btn[data-sending]::after {{
    content: ""; position: absolute; inset: 0; margin: auto; width: 18px; height: 18px; border-radius: 50%;
    border: 2px solid currentColor; border-right-color: transparent; animation: send-spin .7s linear infinite;
  }}
  @keyframes send-spin {{ to {{ transform: rotate(360deg); }} }}
  /* Send with nothing written: what the AI can do instead (chat_page.py) */
  .send-menu {{ max-width: min(360px, calc(100vw - 24px)); }}
  .send-menu .q-item__section--avatar {{ color: var(--q-primary); min-width: 40px; }}
  /* Your bubbles keep clear of the pictures' column on the left, where the memory line runs. */
  .chat-row.mine .chat-bubble {{ margin-left: 50px; }}
  .chat-row {{ position: relative; z-index: 1; }}
  .chat-avatar {{ position: relative; z-index: 1;  /* above the memory line, which runs behind it */
    background: linear-gradient(var(--tint), var(--tint)), var(--page); }}

  /* The dashed line: how far the memories have read. */
  .memory-marker {{
    position: relative; display: flex; align-items: center; gap: 8px; width: 100%;
    color: var(--muted); font-size: .78rem; padding: 2px 0;
  }}
  .memory-marker.hidden {{ display: none; }}
  .memory-dash {{ flex: 1; min-width: 24px; border-top: 2px dashed var(--muted); opacity: .45; }}
  .memory-marker-label {{ text-align: center; }}
  /* The line on the left joining it to the memory bubble at the bottom: one segment per element in
     between, each also covering the gap above it. 19px: the middle of the 40px pictures. */
  .memory-threaded .memory-marker::after, .memory-threaded .memory-marker ~ .chat-box::before,
  .memory-threaded .chat-reply-status::before, .memory-threaded .memory-linked::before {{
    content: ''; position: absolute; left: 19px; border-left: 2px solid var(--q-primary); opacity: .55;
  }}
  .memory-threaded .memory-marker::after {{ top: 50%; bottom: -1px; }}
  .memory-threaded .memory-marker::before {{
    content: ''; position: absolute; left: 14px; top: calc(50% - 6px); width: 12px; height: 12px;
    border-radius: 50%; background: var(--q-primary); z-index: 1;
  }}
  .memory-threaded .memory-marker ~ .chat-box {{ position: relative; }}
  .memory-threaded .memory-marker ~ .chat-box::before {{ top: -14px; bottom: 0; }}
  .chat-reply-status {{ position: relative; }}
  .memory-threaded .chat-reply-status::before {{ top: -16px; bottom: 0; }}
  .memory-threaded .memory-linked::before {{ top: -16px; height: 36px; z-index: 0; }}
  .memory-pulsing .memory-marker::after, .memory-pulsing .memory-marker ~ .chat-box::before,
  .memory-pulsing .chat-reply-status::before, .memory-pulsing .memory-linked::before,
  .memory-pulsing .memory-marker::before {{ animation: memory-pulse 1.6s ease-in-out infinite; }}
  @keyframes memory-pulse {{ 0%, 100% {{ opacity: .2; }} 50% {{ opacity: .8; }} }}
  @media (prefers-reduced-motion: reduce) {{
    .memory-pulsing .memory-marker::after, .memory-pulsing .memory-marker ~ .chat-box::before,
    .memory-pulsing .chat-reply-status::before, .memory-pulsing .memory-linked::before,
    .memory-pulsing .memory-marker::before {{ animation: none; }}
  }}
  /* The day count: where a new day of the story starts (days.py), above a message, clear of the pictures'
     columns like the bubbles, or inside one */
  .day-divider {{
    display: flex; align-items: center; gap: 10px; padding: 0 50px 12px;
    color: var(--muted); font-size: .78rem; font-weight: 600; letter-spacing: .04em;
  }}
  .day-divider.inside {{ padding: 6px 0 12px; }}
  .day-rule {{ flex: 1; min-width: 24px; border-top: 1px solid var(--line); }}
  .chat-replying {{ color: var(--muted); font-style: italic; }}
  .chat-waiting {{ padding: 10px 16px; }}
  .chat-dots span {{ animation: chat-dot 1.4s infinite both; }}
  .chat-dots span:nth-child(2) {{ animation-delay: .2s; }}
  .chat-dots span:nth-child(3) {{ animation-delay: .4s; }}
  @keyframes chat-dot {{ 0%, 80%, 100% {{ opacity: .15; }} 40% {{ opacity: 1; }} }}
  @media (prefers-reduced-motion: reduce) {{ .chat-dots span {{ animation: none; }} }}
  .chat-status {{ padding: 2px 4px 2px 52px; }}
  .reply-facts {{
    display: grid; grid-template-columns: auto 1fr; gap: 4px 16px; font-size: .875rem; width: 100%;
  }}
  .device-code {{
    font-family: ui-monospace, 'SF Mono', Menlo, monospace; font-weight: 700; font-size: 1.5rem;
    letter-spacing: .06em; color: var(--q-primary);
  }}
  .device-request {{ border-color: var(--q-primary); }}
  .device-name .q-field__control {{ min-height: 28px; height: 28px; padding: 0; }}
  .device-name .q-field__native {{ padding: 0; font-weight: 500; }}
  .device-name .q-field__control:hover, .device-name.q-field--focused .q-field__control {{
    box-shadow: 0 1px 0 var(--q-primary);
  }}
  .pair-qr {{ background: #fff; border-radius: 10px; padding: 6px; line-height: 0; }}
  .pair-qr svg {{ max-width: min(70vw, 260px); height: auto; }}
  .pair-link {{ font-family: ui-monospace, Menlo, monospace; }}

  /* Framing a picture (frame_editor.js) */
  .frame-editor {{ display: flex; flex-direction: column; align-items: center; gap: 10px; }}
  .frame-viewport {{
    position: relative; width: min(320px, 70vw); aspect-ratio: 1; overflow: hidden; border-radius: 14px;
    background: var(--tint); touch-action: none; cursor: grab; user-select: none;
  }}
  .frame-viewport:active {{ cursor: grabbing; }}
  .frame-viewport:focus-visible {{ outline: 2px solid var(--q-primary); outline-offset: 3px; }}
  .frame-viewport img {{
    position: absolute; left: 0; top: 0; max-width: none; transform-origin: 0 0; pointer-events: none;
  }}
  .frame-grid {{  /* thirds, to help placing a face */
    position: absolute; inset: 0; pointer-events: none;
    background:
      linear-gradient(to right, transparent calc(33.33% - .5px), rgba(255,255,255,.45) calc(33.33% - .5px),
        rgba(255,255,255,.45) calc(33.33% + .5px), transparent calc(33.33% + .5px),
        transparent calc(66.66% - .5px), rgba(255,255,255,.45) calc(66.66% - .5px),
        rgba(255,255,255,.45) calc(66.66% + .5px), transparent calc(66.66% + .5px)),
      linear-gradient(to bottom, transparent calc(33.33% - .5px), rgba(255,255,255,.45) calc(33.33% - .5px),
        rgba(255,255,255,.45) calc(33.33% + .5px), transparent calc(33.33% + .5px),
        transparent calc(66.66% - .5px), rgba(255,255,255,.45) calc(66.66% - .5px),
        rgba(255,255,255,.45) calc(66.66% + .5px), transparent calc(66.66% + .5px));
    box-shadow: inset 0 0 0 1px rgba(0,0,0,.15);
  }}
  .frame-zoom {{ display: flex; align-items: center; gap: 8px; width: min(320px, 70vw); color: var(--muted); }}
  .frame-zoom input {{ flex: 1; accent-color: var(--q-primary); }}

  /* Settings › Appearance */
  .accent-swatch {{ width: 40px; height: 40px; box-shadow: 0 0 0 2px var(--surface), 0 0 0 3px var(--line); }}
  @layer overrides {{  /* (as above: to beat the button's own forced "primary" colors) */
    .q-btn.accent-swatch {{ background: var(--swatch-light) !important; color: #fff !important; }}
    .body--dark .q-btn.accent-swatch {{ background: var(--swatch-dark) !important; color: #0E1116 !important; }}
  }}
  .accent-swatch.chosen {{ box-shadow: 0 0 0 2px var(--surface), 0 0 0 4px var(--swatch-light); }}
  .body--dark .accent-swatch.chosen {{ box-shadow: 0 0 0 2px var(--surface), 0 0 0 4px var(--swatch-dark); }}

  /* Home page */
  .home-tip {{
    width: 100%; display: flex; flex-wrap: wrap; align-items: center; gap: 8px 12px;
    background: var(--surface); border: 1px solid var(--line); border-left: 4px solid var(--q-primary);
    border-radius: 12px; padding: 10px 12px 10px 14px;
  }}
  .home-tip-icon {{ color: var(--q-primary); font-size: 1.4rem; }}
  .home-tip-text {{ flex: 1 1 240px; min-width: 0; }}
  .home-tip-actions {{ display: flex; gap: 4px; margin-left: auto; }}
  /* A newer version is out (update_notice.py): above every page, like a tip, on the accent's tint */
  .update-notice {{
    width: 100%; display: flex; flex-wrap: wrap; align-items: center; gap: 8px 12px;
    background: var(--tint); border: 1px solid var(--line); border-left: 4px solid var(--q-primary);
    border-radius: 12px; padding: 10px 12px 10px 14px;
  }}
  .update-notice-icon {{ color: var(--q-primary); font-size: 1.4rem; }}
  .update-notice-text {{ flex: 1 1 260px; min-width: 0; display: flex; flex-direction: column; gap: 2px; }}
  .update-notice-title {{ font-weight: 600; }}
  .update-notice-actions {{ display: flex; gap: 4px; margin-left: auto; }}
  /* A character's card too big to be published (characters_page.py): at the top of its page, in red */
  .size-warning {{
    width: 100%; align-items: flex-start; gap: 10px; padding: 10px 14px; border-radius: 12px;
    background: color-mix(in srgb, var(--q-negative) 9%, var(--surface));
    border: 1px solid color-mix(in srgb, var(--q-negative) 35%, var(--line));
    border-left: 4px solid var(--q-negative); color: var(--q-negative); font-weight: 500;
  }}
  .size-warning-icon {{ font-size: 1.4rem; flex-shrink: 0; }}
  /* Away from home, with Settings › Privacy on (privacy.py): every picture blurred, whatever page it's on. The
     pictures of Quasar's ui.image, of the cards and of the small squares (characters', personas', framed: 220
     pixels at most) are scaled up inside their frame, so that their edges don't fade; the others (descriptions', chats': as wide as the page)
     are blurred more, and kept to their own box. */
  body.privacy-blur img {{ filter: blur(40px) saturate(1.2); clip-path: inset(0 round 8px); }}
  body.privacy-blur .q-img__image, body.privacy-blur .grid-card-picture, body.privacy-blur .thumb-picture {{
    filter: blur(22px) saturate(1.2); transform: scale(1.3); clip-path: none;
  }}
  /* A character's page (characters_page.py's view_page): its picture beside its title, tags and summary */
  .character-identity {{ display: grid; grid-template-columns: 1fr; gap: 18px; }}
  @media (min-width: 600px) {{ .character-identity {{ grid-template-columns: 220px 1fr; }} }}
  .character-picture {{
    width: 220px; max-width: 100%; aspect-ratio: 1; border-radius: 14px; overflow: hidden; background: var(--tint);
    display: flex; align-items: center; justify-content: center; justify-self: center;
  }}
  .character-title {{
    font-family: 'Literata', Georgia, serif; font-weight: 600; font-size: 1.6rem; line-height: 1.2;
    overflow-wrap: anywhere;
  }}
  .character-summary {{ white-space: pre-line; overflow-wrap: anywhere; line-height: 1.55; }}
  .tag-chip {{
    font-size: .8rem; font-weight: 500; line-height: 1.6; padding: 0 9px; border-radius: 999px;
    background: var(--tint); color: var(--q-primary);
  }}
  /* A character's description, as it shows (Markdown, basic HTML, its own pictures) */
  .description-view {{ line-height: 1.6; overflow-wrap: anywhere; }}
  .description-view > :first-child {{ margin-top: 0; }}
  .description-view p, .description-view ul, .description-view ol, .description-view pre,
  .description-view blockquote, .description-view table {{ margin: 0 0 .8em; }}
  .description-view h1, .description-view h2, .description-view h3,
  .description-view h4, .description-view h5, .description-view h6 {{
    font-family: 'Literata', Georgia, serif; font-weight: 600; line-height: 1.25; margin: 1em 0 .5em;
    letter-spacing: normal;
  }}
  .description-view h1 {{ font-size: 1.6rem; }}
  .description-view h2 {{ font-size: 1.35rem; }}
  .description-view h3 {{ font-size: 1.15rem; }}
  .description-view h4, .description-view h5, .description-view h6 {{ font-size: 1rem; }}
  .description-view ul, .description-view ol {{ padding-left: 1.5em; }}
  .description-view ul {{ list-style: disc; }}
  .description-view ol {{ list-style: decimal; }}
  .description-view img {{ max-width: 100%; height: auto; border-radius: 10px; vertical-align: middle; }}
  .chat-text img {{ max-width: 100%; height: auto; border-radius: 10px; vertical-align: middle; }}
  .text-preview {{ width: 100%; border: 1px solid var(--line); border-radius: 12px; padding: 10px 14px; }}
  .description-view blockquote {{ border-left: 3px solid var(--line); padding-left: 12px; color: var(--muted); }}
  .description-view hr {{ border: 0; border-top: 1px solid var(--line); margin: 1.2em 0; }}
  .description-view table {{ border-collapse: collapse; display: block; overflow-x: auto; max-width: 100%; }}
  .description-view th, .description-view td {{ border: 1px solid var(--line); padding: 4px 8px; }}
  .description-view code {{ background: var(--tint); border-radius: 4px; padding: 0 4px; font-size: .9em; }}
  .description-view pre {{ background: var(--tint); border-radius: 8px; padding: 10px 12px; overflow-x: auto; }}
  .description-view pre code {{ background: none; padding: 0; }}
  .description-view a {{ color: var(--q-primary); text-underline-offset: 2px; }}
  .conversation-image {{ position: relative; }}
  .conversation-persona {{
    position: absolute; right: 8px; bottom: 8px; width: 36%; aspect-ratio: 1; border-radius: 50%;
    overflow: hidden; background: var(--tint); border: 3px solid var(--surface);
    box-shadow: 0 1px 4px rgba(0, 0, 0, .25); display: flex; align-items: center; justify-content: center;
    font-family: 'Literata', Georgia, serif; font-weight: 600; font-size: .95rem; color: var(--q-primary);
  }}
  /* A conversation's title, on its card: two lines at most, then "…" */
  .conversation-title {{ display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; }}
  /* Two rows at most: the cards past the second row of .item-grid are hidden. A row holds
     floor((width + gap) / (150 + gap)) cards, from .item-grid's minmax(150px, 1fr) and its gap (14px; on phones,
     10px: below): keep in step. */
  .home-grid {{ container: home-grid / inline-size; width: 100%; }}
  @media (min-width: 600px) {{
    @container home-grid (width < 314px) {{ .item-grid > :nth-child(n+3) {{ display: none; }} }}
    @container home-grid (314px <= width < 478px) {{ .item-grid > :nth-child(n+5) {{ display: none; }} }}
    @container home-grid (478px <= width < 642px) {{ .item-grid > :nth-child(n+7) {{ display: none; }} }}
    @container home-grid (642px <= width < 806px) {{ .item-grid > :nth-child(n+9) {{ display: none; }} }}
    @container home-grid (width >= 806px) {{ .item-grid > :nth-child(n+11) {{ display: none; }} }}
  }}
  @media (max-width: 599px) {{
    @container home-grid (width < 310px) {{ .item-grid > :nth-child(n+3) {{ display: none; }} }}
    @container home-grid (310px <= width < 470px) {{ .item-grid > :nth-child(n+5) {{ display: none; }} }}
    @container home-grid (470px <= width < 630px) {{ .item-grid > :nth-child(n+7) {{ display: none; }} }}
    @container home-grid (630px <= width < 790px) {{ .item-grid > :nth-child(n+9) {{ display: none; }} }}
    @container home-grid (width >= 790px) {{ .item-grid > :nth-child(n+11) {{ display: none; }} }}
  }}

  /* "Sent to the AI" / "Not sent to the AI" tags */
  .audience {{
    font-size: .75rem; font-weight: 600; line-height: 1.6; border-radius: 999px; padding: 0 9px 0 7px;
    white-space: nowrap; flex: none;
  }}
  .audience .q-icon {{ font-size: 14px; }}
  .audience-ai {{ background: var(--tint); color: var(--q-primary); }}
  .audience-you {{ border: 1px solid var(--line); color: var(--muted); }}
  .audience-legend {{
    display: grid; grid-template-columns: auto 1fr; gap: 6px 10px; align-items: center; justify-items: start;
  }}

  /* The "This computer" page */
  .running-dot {{
    width: 14px; height: 14px; border-radius: 50%; background: #2E9E5B; flex: none;
    animation: running-pulse 2.4s ease-out infinite;
  }}
  @keyframes running-pulse {{
    0% {{ box-shadow: 0 0 0 0 rgba(46, 158, 91, .45); }}
    70%, 100% {{ box-shadow: 0 0 0 11px rgba(46, 158, 91, 0); }}
  }}
  @media (prefers-reduced-motion: reduce) {{ .running-dot {{ animation: none; }} }}
  .address-box {{
    background: var(--tint); border-radius: 10px; padding: 6px 6px 6px 14px; width: 100%;
  }}
  .address {{
    font-family: ui-monospace, 'SF Mono', Menlo, Consolas, monospace; font-weight: 600; font-size: 1.05rem;
    overflow-wrap: anywhere; color: var(--ink); text-decoration: none;
  }}
  a.address:hover {{ text-decoration: underline; }}
  .file-path {{
    font-family: ui-monospace, 'SF Mono', Menlo, Consolas, monospace; font-size: .85rem; overflow-wrap: anywhere;
  }}
  .wizard-list {{ list-style: disc; padding-left: 1.3em; margin: 0; }}
  .wizard-list li {{ margin: 4px 0; }}
  .publish-card {{ width: min(560px, calc(100vw - 24px)); max-height: 92vh; overflow-y: auto; }}
  /* (Edit the character: on the buttons' line, on the left; on phones, on a line of its own above them) */
  .nav-before {{ flex: 1 0 100%; }}
  @media (min-width: 600px) {{ .nav-before {{ flex: 0 0 auto; }} }}
  .tag-row-name {{ min-width: 4.5rem; font-size: 0.875rem; color: var(--muted); }}
  /* The sharing pages' cards (sharing_cards.py) */
  .view-toggle {{ border: 1px solid var(--q-primary); border-radius: 8px; overflow: hidden; }}  /* (one control) */
  .view-toggle .q-btn {{ padding: 2px 12px; }}
.creator-grid {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(230px, 1fr)); gap: 14px; width: 100%; }}
  /* A catalog's characters: as the Characters page's (.item-grid: keep in step), their cards as high (below) */
  .character-grid {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(150px, 1fr)); gap: 14px;
                     width: 100%; align-items: start; }}
  @media (max-width: 599px) {{ .character-grid {{ gap: 10px; }} }}  /* (on phones: as .item-grid's) */
  .creator-card, .character-card {{
    background: var(--surface); border: 1px solid var(--line); border-radius: 14px; cursor: pointer;
    transition: border-color .15s; min-width: 0;
  }}
  .creator-card {{ padding: 14px; display: flex; flex-direction: column; gap: 10px; }}
  .character-card {{ overflow: hidden; display: flex; flex-direction: column; }}
  /* Its height as a golden card's (.grid-card.golden): 1 + φ times its width, in its border. Under the square
     picture: the name, the creator, where it stands (as much as they need), the summary in the room left (cut
     with … by rpFitCards, below), the tags at the bottom. */
  .character-card.golden {{ aspect-ratio: 1 / 2.6180339887; min-height: 0; box-sizing: content-box; }}
  .character-card.golden > * {{ box-sizing: border-box; }}
  .character-card.golden > .grid-card-image {{ flex: none; }}
  .character-card.golden .character-card-text {{ flex: 1 1 0; min-height: 0; flex-wrap: nowrap; }}
  .character-card.golden .character-card-text > * {{ flex: none; }}
  .character-card.golden .character-card-body {{ flex: 1 1 0; min-height: 0; overflow: hidden; padding: 0; }}
  .card-place {{ display: contents; }}  /* (a card's place in the grid: drawn again alone) */
  .creator-card:hover, .creator-card:focus-visible, .character-card:hover, .character-card:focus-visible {{
    border-color: var(--q-primary); outline: none;
  }}
  .creator-initials {{
    width: 44px; height: 44px; flex: none; border-radius: 50%; background: var(--tint); color: var(--q-primary);
    display: flex; align-items: center; justify-content: center;
    font-family: 'Literata', Georgia, serif; font-weight: 600;
  }}
  .creator-card-name {{ font-weight: 600; overflow-wrap: anywhere; line-height: 1.3; }}
  .character-card-name {{
    font-weight: 600; line-height: 1.3; overflow-wrap: anywhere;
    display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden;
  }}
  .character-card-summary {{
    font-size: .85rem; color: var(--muted); line-height: 1.4; overflow-wrap: anywhere; white-space: normal;
    display: -webkit-box; -webkit-box-orient: vertical; overflow: hidden;  /* (its lines: rpFitCards) */
  }}
  .character-badge {{
    border-radius: 6px; padding: 0 6px; background: var(--tint); color: var(--q-primary); font-weight: 600;
    font-size: .7rem; line-height: 1.5;
  }}
  .shared-tag {{ -webkit-touch-callout: none; user-select: none; -webkit-user-select: none; margin: 0; }}
  .shared-tags .q-chip {{ margin: 0; }}
  .tag-menu-hint {{ padding: 10px 16px 6px; max-width: 280px; font-size: .85rem; color: var(--muted); }}
  .tags-field-hint {{ font-size: 12px; line-height: 1.25; color: var(--muted); padding: 4px 12px 0; }}
  .tag-suggestions {{ display: flex; flex-direction: column; border: 1px solid var(--line); border-radius: 8px;
                      background: var(--surface); max-height: min(40vh, 320px) !important; }}
  .tag-suggestion {{ padding: 6px 12px; cursor: pointer; display: flex; flex-wrap: wrap; align-items: baseline;
                     column-gap: 10px; border-top: 1px solid var(--line); }}
  .tag-suggestion:first-child {{ border-top: none; }}
  .tag-suggestion:hover {{ background: var(--tint); }}
  .tag-suggestion-tag {{ font-weight: 500; }}
  .tag-suggestion-about {{ font-size: 0.85em; color: var(--muted); }}
  .publish-thumb {{ width: 80px; height: 80px; object-fit: cover; border-radius: 8px; flex: none;
                   background: var(--tint); }}
  /* A line whose text changes in place (a character's "changed since" / "up to date"): the height of a dense
     button, which one of them has, so that going from one to the other doesn't move the page */
  .status-line {{ min-height: 32px; display: flex; align-items: center; }}
  /* A chips field's placeholder, shown only when it's clicked (as a text field's is): with chips in it, Quasar
     shows it beside them all the time */
  .placeholder-on-focus:not(.q-field--focused) .q-field__input::placeholder {{ color: transparent; }}
  .fingerprint {{
    font-family: ui-monospace, 'SF Mono', Menlo, Consolas, monospace; font-size: .8rem; overflow-wrap: anywhere;
    background: var(--page); border: 1px solid var(--line); border-radius: 8px; padding: 8px 10px; width: 100%;
  }}
  .step-title {{ font-weight: 600; margin-top: 4px; }}
  /* One of the ways onto another device (computer_page.py): a QR code, or the address */
  .option-box {{ border: 1px solid var(--line); border-radius: 12px; padding: 14px; width: 100%; }}
  .option-box .step-title {{ margin-top: 0; }}
  /* An address of this computer (devices_page.address_row): a narrow icon column, so that it fits on a phone */
  .address-choice .q-item__section--avatar {{ min-width: 34px; padding-right: 10px; }}
  .address-choice .q-item__section--side {{ padding-left: 6px; }}
  @media (max-width: 599px) {{ .option-box {{ padding: 12px 10px; }} }}
  .shared-text {{ white-space: pre-wrap; overflow-wrap: anywhere; line-height: 1.5; }}
  .shared-card-picture {{ width: min(16rem, 100%); aspect-ratio: auto; border-radius: 0.75rem; object-fit: contain;
                          flex: none; }}
  .browser-steps {{ margin: 0; padding-left: 1.2em; }}
  .browser-steps li {{ margin: 3px 0; }}
  .prompt-card {{ width: min(760px, calc(100vw - 24px)); max-height: 88vh; }}
  /* The prompt's chart: a pie of its parts (2px of the surface between them), and its key under it */
  .prompt-pie {{ width: 176px; height: 176px; display: block; margin: 4px auto 0; overflow: visible; }}
  .prompt-pie .slice {{ stroke: var(--surface); stroke-width: 2px; stroke-linejoin: round; cursor: pointer; }}
  .prompt-pie .slice:hover {{ opacity: .8; }}
  .prompt-legend {{ width: 100%; max-width: 440px; margin: 0 auto; }}
  .legend-row {{
    display: grid; grid-template-columns: 12px minmax(0, 1fr) auto 3.4em; gap: 10px; align-items: center;
    padding: 5px 8px; border-radius: 8px; cursor: pointer; font-size: .875rem;
  }}
  .legend-row:hover, .legend-row:focus-visible {{ background: var(--tint); outline: none; }}
  .legend-row .figure {{ font-variant-numeric: tabular-nums; text-align: right; }}
  .legend-row .legend-name {{ overflow-wrap: anywhere; line-height: 1.3; }}
  .share-swatch {{ width: 12px; height: 12px; border-radius: 3px; flex: none; }}
  /* A text reformatted (reformat_view.py): before and after, side by side where there's room */
  .reformat-text {{ border-top: 1px solid var(--line); padding-top: 12px; }}
  .reformat-compare {{ display: grid; grid-template-columns: 1fr; gap: 10px; width: 100%; }}
  @media (min-width: 640px) {{ .reformat-compare {{ grid-template-columns: 1fr 1fr; }} }}
  .prompt-parts {{ overflow-y: auto; }}
  .prompt-role {{ font-size: .75rem; font-weight: 600; color: var(--q-primary); }}
  /* What the provider got (upstream_view.py): side by side when there's room */
  .upstream-bodies {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(min(300px, 100%), 1fr)); gap: 16px; }}
  .upstream-json {{ font-size: .78rem; overflow-wrap: anywhere; }}
  .upstream-part {{ border: 1px solid var(--line); border-radius: 8px; }}
  .upstream-part .q-item {{ min-height: 36px; padding: 4px 10px; }}
  .prompt-text {{
    white-space: pre-wrap; overflow-wrap: anywhere; font-size: .875rem; line-height: 1.5; width: 100%;
    background: var(--page); border: 1px solid var(--line); border-radius: 10px; padding: 10px 12px;
  }}
  .rp-code {{ font-family: ui-monospace, 'Cascadia Mono', Menlo, Consolas, 'DejaVu Sans Mono', monospace; }}
  .prompt-text.rp-code {{ font-size: .8125rem; }}
  .summary-text {{ white-space: pre-wrap; overflow-wrap: anywhere; line-height: 1.55; width: 100%; }}
  .summary-excerpt {{ overflow-wrap: anywhere; }}
  .summary-messages .q-item {{ padding-left: 0; padding-right: 0; }}
  .summary-message {{ white-space: pre-wrap; overflow-wrap: anywhere; padding: 6px 0; line-height: 1.5; }}
  .summary-dialog {{ width: min(620px, calc(100vw - 24px)); max-height: 88vh; overflow-y: auto; }}
  /* A picture in a chat message, opened over the page (the script below) */
  .chat-text img {{ cursor: zoom-in; }}
  .chat-text img:focus-visible {{ outline: 2px solid var(--q-primary); outline-offset: 2px; }}
  .rp-lightbox {{
    position: fixed; inset: 0; z-index: 9000; display: flex; flex-direction: column; align-items: center;
    justify-content: center; gap: 12px; padding: 56px 16px 16px; background: rgba(8, 8, 12, .9);
    cursor: zoom-out; animation: rp-lightbox-in .15s ease-out;
  }}
  .rp-lightbox img {{
    max-width: 100%; max-height: calc(100vh - 120px); object-fit: contain; border-radius: 8px;
    box-shadow: 0 10px 40px rgba(0, 0, 0, .5);
  }}
  .rp-lightbox-caption {{ color: #f1f1f4; font-size: .9rem; text-align: center; max-width: min(720px, 92vw); }}
  .rp-lightbox-close {{
    position: absolute; top: 12px; right: 12px; width: 40px; height: 40px; border: none; border-radius: 50%;
    background: rgba(255, 255, 255, .16); color: #fff; font-size: 26px; line-height: 40px; cursor: pointer;
  }}
  .rp-lightbox-close:hover {{ background: rgba(255, 255, 255, .28); }}
  .rp-lightbox-close:focus-visible {{ outline: 2px solid #fff; outline-offset: 2px; }}
  /* Comments in a text for the AI (comments.js): its text area's letters are see-through, a copy under it shows
     them, the comments in green. Its caret and selection stay. */
  .rp-mirror {{
    position: absolute; z-index: 0; margin: 0; overflow: hidden; pointer-events: none; box-sizing: border-box;
    border-style: solid; border-color: transparent; background: transparent;
  }}
  .rp-comment {{ color: var(--comment); }}
  .rp-directive {{ color: var(--directive); }}
  .rp-off {{ opacity: .45; }}  /* (a branch the page's connection doesn't take: conditions.py) */
  textarea.rp-commented {{ position: relative; z-index: 1; background: transparent; -webkit-text-fill-color: transparent; }}
  textarea.rp-commented::placeholder {{ -webkit-text-fill-color: currentColor; }}
  textarea.rp-commented::selection {{
    background: rgba(66, 133, 244, .3); background: color-mix(in srgb, var(--q-primary) 30%, transparent);
    -webkit-text-fill-color: transparent;
  }}
  @keyframes rp-lightbox-in {{ from {{ opacity: 0; }} to {{ opacity: 1; }} }}
  @media (prefers-reduced-motion: reduce) {{ .rp-lightbox {{ animation: none; }} }}
</style>
<script>
  // Copy text, also on pages served over plain http (e.g. from a phone on the home network),
  // where the browser's clipboard API isn't available.
  window.rpCopy = (text) => {{
    if (navigator.clipboard && window.isSecureContext) {{ navigator.clipboard.writeText(text); return; }}
    const area = document.createElement('textarea');
    area.value = text; area.setAttribute('readonly', ''); area.style.position = 'fixed'; area.style.opacity = '0';
    document.body.appendChild(area); area.select(); document.execCommand('copy'); area.remove();
  }};
  // Where you are on a page. A part of the page drawn again (Write again on the Story so far, a list after a
  // delete...) stays where you are
  // reading. NiceGUI (4.0) takes the old part out before putting the new one in: for a moment the page is shorter,
  // and the browser scrolls up to fit, and its scroll anchoring follows what's taken out, up to the top. So while a
  // change takes something out, the page keeps its height and the anchoring is off, until it's drawn again.
  (() => {{
    let timer = null;
    const letGo = () => {{
      const root = document.documentElement, body = document.body;
      clearTimeout(timer);
      timer = null;
      if (body) body.style.minHeight = root.style.overflowAnchor = body.style.overflowAnchor = '';
    }};
    const hold = () => {{
      const root = document.documentElement, body = document.body;
      if (!body) return;
      body.style.minHeight = Math.max(parseFloat(body.style.minHeight) || 0, root.scrollHeight) + 'px';
      root.style.overflowAnchor = body.style.overflowAnchor = 'none';
      clearTimeout(timer);
      timer = setTimeout(letGo, 500);
    }};
    const listen = () => {{
      if (!window.socket) return setTimeout(listen, 50);
      // (before NiceGUI's own handler: an update listing an element as null takes it out)
      window.socket.onAny((event, change) => {{
        if (event === 'update' && change && Object.values(change).includes(null)) hold();
      }});
    }};
    listen();

    // A page that opens at a place (tree_view.py: back from a conversation, the Conversations page, with its row
    // where it was on the screen as you opened it, or mid-screen; or a group, under the top bar): put there as it's
    // drawn, before the browser shows it. A row's place is noted as it's opened (for the tab). NiceGUI scrolls a
    // new page to its top a frame later (sub_pages.py): put back, then left alone.
    let noted = null;
    try {{ noted = JSON.parse(sessionStorage.getItem('rp-row') || 'null'); }} catch (error) {{}}
    document.addEventListener('click', (e) => {{
      const row = e.target.closest && e.target.closest('[data-key]');
      if (!row) return;
      noted = {{key: row.dataset.key, top: row.getBoundingClientRect().top}};
      try {{ sessionStorage.setItem('rp-row', JSON.stringify(noted)); }} catch (error) {{}}
    }}, true);
    const where = (page) => {{
      const find = (name, key) => key ? page.querySelector('[' + name + '=' + JSON.stringify(key) + ']') : null;
      const item = page.dataset.placeItem, row = find('data-key', item);
      const target = row || find('data-group', page.dataset.placeGroup);
      if (!target) return null;
      const bar = document.querySelector('.q-header'), under = (bar ? bar.offsetHeight : 0) + 8;
      const box = target.getBoundingClientRect();
      const at = !row ? under : noted && noted.key === item ? noted.top : Math.max(under, (innerHeight - box.height) / 2);
      return Math.max(0, Math.round(box.top + window.scrollY - at));
    }};
    const place = (page) => {{
      letGo();  // (the page left keeps its height a moment: not this one's)
      const y = where(page);
      if (y === null || y === 0) return;
      window.scrollTo(0, y);
      let frames = 30;
      const look = () => new ResizeObserver((entries, watch) => {{  // (each frame: after its scrolls, before it's shown)
        watch.disconnect();
        if (window.scrollY === 0) window.scrollTo(0, y);  // (NiceGUI's scroll to the top: undone, once)
        else if (--frames > 0) requestAnimationFrame(look);
      }}).observe(document.body);
      requestAnimationFrame(look);
    }};
    new MutationObserver((records) => {{
      for (const record of records) {{
        for (const node of record.addedNodes) {{
          if (node.nodeType !== 1) continue;
          const page = node.matches('[data-place-item], [data-place-group]') ? node
            : node.querySelector('[data-place-item], [data-place-group]');
          if (page && !page.rpPlaced) {{
            page.rpPlaced = true;
            place(page);
            return;
          }}
        }}
      }}
    }}).observe(document.documentElement, {{childList: true, subtree: true}});
  }})();
  // Characters' cards (Row.golden, and a catalog's): their summary cut with "…" at the last line that fits in the card. CSS can
  // only cut at a given number of lines: that number is worked out here, again whenever the card's size changes
  // (another width, a folder opened...). Each new card is found as it's added to the page.
  (() => {{
    const fit = (box) => {{
      const text = box.firstElementChild;
      if (!text) return;
      const line = parseFloat(getComputedStyle(text).lineHeight) || 18;
      const room = box.clientHeight - (parseFloat(getComputedStyle(box).paddingTop) || 0);
      const lines = Math.floor((room + 0.5) / line);
      text.style.webkitLineClamp = String(Math.max(lines, 1));
      text.style.visibility = lines >= 1 ? '' : 'hidden';
    }};
    const sizes = new ResizeObserver((entries) => entries.forEach((entry) => fit(entry.target)));
    const watch = (node) => {{
      if (node.nodeType !== 1) {{
        const box = node.parentElement && node.parentElement.closest('.golden .grid-card-body');
        if (box) fit(box);  // (its text changed)
        return;
      }}
      const boxes = node.matches('.golden .grid-card-body') ? [node] : node.querySelectorAll('.golden .grid-card-body');
      boxes.forEach((box) => {{
        if (!box.rpFitted) {{ box.rpFitted = true; sizes.observe(box); }} else fit(box);
      }});
      const inside = node.parentElement && node.parentElement.closest('.golden .grid-card-body');
      if (inside) fit(inside);
    }};
    new MutationObserver((changes) => changes.forEach((change) => change.addedNodes.forEach(watch)))
      .observe(document.documentElement, {{ childList: true, subtree: true }});
  }})();
  // A picture in a chat message (a greeting's), opened over the page: a click or Enter on it; closed by a click
  // anywhere, the close button or Escape. One inside a link is the link's.
  (() => {{
    const PICTURES = '.chat-text img';
    let shown = null;
    const close = () => {{
      if (!shown) return;
      shown.box.remove();
      document.body.style.overflow = shown.overflow;
      document.removeEventListener('keydown', shown.keys, true);
      if (shown.from && document.contains(shown.from)) shown.from.focus({{ preventScroll: true }});
      shown = null;
    }};
    const open = (picture) => {{
      close();
      const box = document.createElement('div');
      box.className = 'rp-lightbox';
      box.setAttribute('role', 'dialog');
      box.setAttribute('aria-modal', 'true');
      const alt = (picture.getAttribute('alt') || '').trim();
      box.setAttribute('aria-label', alt || 'Picture');
      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'rp-lightbox-close';
      button.setAttribute('aria-label', 'Close');
      button.textContent = '\u00d7';
      const big = document.createElement('img');
      big.src = picture.currentSrc || picture.src;
      big.alt = alt;
      box.append(button, big);
      if (alt && alt.toLowerCase() !== 'image') {{
        const caption = document.createElement('div');
        caption.className = 'rp-lightbox-caption';
        caption.textContent = alt;
        box.append(caption);
      }}
      box.addEventListener('click', (event) => {{ event.stopPropagation(); close(); }});
      const keys = (event) => {{
        if (event.key === 'Escape') {{ event.preventDefault(); event.stopPropagation(); close(); }}
        else if (event.key === 'Tab') {{ event.preventDefault(); button.focus(); }}  // (the focus stays in it)
      }};
      document.addEventListener('keydown', keys, true);
      shown = {{ box, keys, from: document.activeElement, overflow: document.body.style.overflow }};
      document.body.style.overflow = 'hidden';
      document.body.appendChild(box);
      button.focus({{ preventScroll: true }});
    }};
    const target = (event) => {{
      const picture = event.target instanceof Element ? event.target.closest(PICTURES) : null;
      return picture && picture.getAttribute('src') && !picture.closest('a') ? picture : null;
    }};
    document.addEventListener('click', (event) => {{
      const picture = target(event);
      if (!picture) return;
      event.preventDefault();
      event.stopPropagation();
      open(picture);
    }}, true);
    document.addEventListener('keydown', (event) => {{
      if (event.key !== 'Enter' && event.key !== ' ') return;
      const picture = target(event);
      if (!picture) return;
      event.preventDefault();
      open(picture);
    }});
    // (reachable by keyboard: each chat picture, as it's added to the page)
    const reachable = (node) => {{
      if (node.nodeType !== 1) return;
      const pictures = node.matches(PICTURES) ? [node] : node.querySelectorAll(PICTURES);
      pictures.forEach((picture) => {{
        if (picture.closest('a') || picture.hasAttribute('tabindex')) return;
        picture.setAttribute('tabindex', '0');
        picture.setAttribute('role', 'button');
        const alt = (picture.getAttribute('alt') || '').trim();
        picture.setAttribute('aria-label', alt && alt.toLowerCase() !== 'image' ? `Open the picture: ${{alt}}`
                                                                               : 'Open the picture');
      }});
    }};
    new MutationObserver((changes) => changes.forEach((change) => change.addedNodes.forEach(reachable)))
      .observe(document.documentElement, {{ childList: true, subtree: true }});
    document.addEventListener('DOMContentLoaded', () => reachable(document.body));
  }})();
</script>
<script>
{COMMENTS_JS}
</script>
'''

_defaults_set = False


def setup() -> None:
    """Call once at startup, before ui.run()."""
    global _defaults_set
    if _defaults_set:
        return
    _defaults_set = True
    app.colors(primary=PRIMARY, dark=DARK_SURFACE, dark_page=DARK_PAGE, negative='#C0392B', positive='#2E7D4F')
    app.add_static_files('/fonts', FONTS, max_cache_age=30 * 86400)
    app.add_static_files('/icons', ICONS / 'web', max_cache_age=86400)
    ui.button.default_props('no-caps unelevated')
    for element in (ui.input, ui.number, ui.select, ui.input_chips):
        element.default_props('outlined')


def add_head(accent: str = DEFAULT_ACCENT) -> None:
    """Call at the start of every page."""
    ui.add_head_html(HEAD)
    ui.add_head_html(f'<style id="rp-accent">{accent_css(accent)}</style>')


def accent_css(accent: str) -> str:
    """The CSS variables of an accent (the default one, if it's unknown)."""
    _, light, dark = ACCENTS.get(accent, ACCENTS[DEFAULT_ACCENT])
    light_dialogue = readable(light, LIGHT_SURFACE, tinted(light, LIGHT_TINT, LIGHT_PAGE))
    dark_dialogue = readable(dark, DARK_SURFACE, tinted(dark, DARK_TINT, DARK_PAGE))
    # !important: NiceGUI sets --q-primary on the body itself, from app.colors()
    return (f'body {{ --q-primary: {light} !important; --tint: {_rgba(light, LIGHT_TINT)}; '
            f'--dialogue: {light_dialogue}; }} '
            f'body.body--dark {{ --q-primary: {dark} !important; --tint: {_rgba(dark, DARK_TINT)}; '
            f'--dialogue: {dark_dialogue}; }}')


def readable(color: str, *backgrounds: str, ratio: float = 4.5) -> str:
    """The color, as text that reads on all the backgrounds: darkened (lightened, on dark ones)
    step by step until its contrast with each is at least `ratio` (WCAG's 4.5:1 for text)."""
    target = (0, 0, 0) if _luminance(_rgb(backgrounds[0])) > .18 else (255, 255, 255)
    start = _rgb(color)
    for step in range(101):
        shade = tuple(round(c + (t - c) * step / 100) for c, t in zip(start, target))
        if all(contrast(shade, _rgb(b)) >= ratio for b in backgrounds):
            return '#{:02X}{:02X}{:02X}'.format(*shade)
    return color


def tinted(color: str, alpha: float, under: str) -> str:
    """What the color at that opacity looks like over `under`."""
    mixed = (round(c * alpha + u * (1 - alpha)) for c, u in zip(_rgb(color), _rgb(under)))
    return '#{:02X}{:02X}{:02X}'.format(*mixed)


def contrast(a: tuple[int, ...] | str, b: tuple[int, ...] | str) -> float:
    """WCAG's contrast ratio between two colors: from 1 (the same) to 21 (black on white)."""
    la, lb = sorted((_luminance(_rgb(a) if isinstance(a, str) else a),
                     _luminance(_rgb(b) if isinstance(b, str) else b)), reverse=True)
    return (la + .05) / (lb + .05)


def _luminance(rgb: tuple[int, ...]) -> float:
    def channel(c: int) -> float:
        c = c / 255
        return c / 12.92 if c <= .03928 else ((c + .055) / 1.055) ** 2.4
    r, g, b = (channel(c) for c in rgb)
    return .2126 * r + .7152 * g + .0722 * b


def _rgb(color: str) -> tuple[int, int, int]:
    return int(color[1:3], 16), int(color[3:5], 16), int(color[5:7], 16)


def _rgba(color: str, alpha: float) -> str:
    r, g, b = _rgb(color)
    return f'rgba({r}, {g}, {b}, {alpha})'
