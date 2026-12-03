"""Framing a picture: which square of it is shown (see profiles.Frame, and frame_editor.js for the browser side)."""
from __future__ import annotations

from typing import Any

from nicegui import ui

from ..profiles import Frame
from .widgets import Dialog

MOVE_HINT = 'Drag to move it; zoom with the slider, the mouse wheel or two fingers.'


async def ask_frame(src: str, frame: Frame, *, title: str, hint: str, cancel: str = 'Cancel') -> Frame | None:
    """Which square of the picture at `src` to show, starting from `frame`, in a dialog: the frame chosen, or None
    (closed with `cancel`). `hint`: what the square is for, after MOVE_HINT."""
    with ui.context.client.layout, Dialog() as dialog, \
            ui.card().classes('dialog-card items-center').mark('frame-dialog'):
        ui.label(title).classes('panel-title self-start')
        ui.label(f'{MOVE_HINT} {hint}').classes('text-sm muted self-start')
        editor = FrameEditor(src, frame).mark('frame-editor')
        with ui.row().classes('w-full justify-end gap-2'):
            ui.button(cancel, on_click=lambda: dialog.submit(None)).props('flat').mark('frame-cancel')
            ui.button('Save', icon='check', on_click=lambda: dialog.submit(editor.frame)).mark('frame-save')
    result = await dialog
    try:
        dialog.delete()
    except (ValueError, KeyError):  # the browser tab was closed meanwhile
        pass
    return result


class FrameEditor(ui.element, component='frame_editor.js'):
    def __init__(self, src: str, frame: Frame) -> None:
        super().__init__()
        self._props['src'] = src
        self._props['frame'] = frame.model_dump()
        self.frame = frame
        self.on('change', self._changed)

    def _changed(self, e: Any) -> None:
        args = e.args if isinstance(e.args, dict) else {}
        try:  # the browser's numbers, kept within bounds
            self.frame = Frame(x=_within(args.get('x'), 0, 1), y=_within(args.get('y'), 0, 1),
                               size=_within(args.get('size'), 0.01, 1))
        except (TypeError, ValueError):
            pass


def _within(value: Any, low: float, high: float) -> float:
    return min(max(float(value), low), high)
