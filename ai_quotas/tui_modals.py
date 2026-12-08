"""Modal screens and host OS integration helpers for ai-quotas TUI."""

from __future__ import annotations

import shutil
import subprocess
import sys
import webbrowser
from typing import ClassVar

from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Static
from textual.widgets.option_list import Option

from ai_quotas.help_catalog import CommandItem, Swimlane

APP_CSS = """
Screen { background: ansi_default; }
#main { width: 1fr; height: 1fr; }
#main.wide { layout: horizontal; }
#main.tall { layout: vertical; }
#list-pane { width: 1fr; height: 1fr; border: round $surface-lighten-2; }
#main.wide #list-pane { max-width: 44; }
#main.tall #list-pane { max-height: 14; }
#main.zoomed #list-pane { display: none; }
#preview-pane { width: 1fr; height: 1fr; overflow-y: auto; border: round $surface-lighten-2; padding: 0 1; }
#list-pane:focus-within, #preview-pane:focus-within { border: round $accent; }
#filter-input { display: none; height: 1; border: none; padding: 0 1; background: $boost; }
#filter-input.visible { display: block; }
#items { width: 1fr; height: 1fr; background: ansi_default; border: none; }
#preview-header { height: auto; margin-bottom: 1; }
#preview-body { width: auto; }
#keys { dock: bottom; height: 1; background: $surface; color: $text-muted; padding: 0 1; }
"""


def build_option_list(
    catalog: tuple[Swimlane, ...],
    query: str,
    *,
    plumbing_expanded: bool,
) -> tuple[list[Option], dict[str, int], list[str]]:
    """Build swimlane-grouped OptionList entries and lane jump targets."""
    options: list[Option] = []
    id_to_index: dict[str, int] = {}
    first_by_lane: list[str] = []
    for lane in catalog:
        entries = (
            [it for it in lane.items if query in it.title.lower() or query in it.command.lower() or query in it.summary.lower()]
            if query
            else ([] if (lane.collapsed_by_default and not plumbing_expanded) else list(lane.items))
        )
        if query and not entries:
            continue
        options.append(Option(Text(f"── {lane.title} ──", style="bold dim cyan"), id=f"hdr:{lane.id}", disabled=True))
        if lane.collapsed_by_default and not query:
            glyph = "▾" if plumbing_expanded else "▸"
            tid = f"__toggle:{lane.id}"
            id_to_index[tid] = len(options)
            first_by_lane.append(tid)
            options.append(Option(Text(f" {glyph} {lane.title} ({len(lane.items)})", style="dim"), id=tid))
        elif entries:
            first_by_lane.append(f"item:{entries[0].id}")
        for it in entries:
            oid = f"item:{it.id}"
            id_to_index[oid] = len(options)
            prompt = Text.assemble((" ", ""), (f"{it.title:<11}", "bold"), (" ", ""), (it.command, "dim"))
            options.append(Option(prompt, id=oid))
    if not options:
        options.append(Option(Text("  (no matching commands)", style="dim"), id="empty", disabled=True))
    return options, id_to_index, first_by_lane


class ConfirmModal(ModalScreen[bool]):
    """Minimal y/N confirmation modal before running a mutating command."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("y", "confirm", "Run"),
        Binding("enter", "confirm", "Run"),
        Binding("n", "cancel", "Cancel"),
        Binding("escape", "cancel", "Cancel"),
    ]
    DEFAULT_CSS = """
    ConfirmModal { align: center middle; background: rgba(0,0,0,0.55); }
    #confirm-box { width: 58; height: auto; border: round $warning; background: $surface; padding: 1 2; }
    #confirm-title { text-style: bold; margin-bottom: 1; }
    #confirm-btns { margin-top: 1; height: auto; align: right middle; }
    #confirm-btns Button { margin-left: 1; }
    """

    def __init__(self, item: CommandItem) -> None:
        super().__init__()
        self._item = item

    def compose(self) -> ComposeResult:
        with Vertical(id="confirm-box"):
            yield Static(f"Run {self._item.command}?", id="confirm-title")
            yield Static(self._item.summary)
            with Horizontal(id="confirm-btns"):
                yield Button("Cancel [n]", id="cancel")
                yield Button("Run [y]", variant="warning", id="run")

    @on(Button.Pressed, "#run")
    def action_confirm(self) -> None:
        self.dismiss(True)

    @on(Button.Pressed, "#cancel")
    def action_cancel(self) -> None:
        self.dismiss(False)


class KeysModal(ModalScreen[None]):
    """Keyboard shortcuts reference overlay."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape", "close", "Close"),
        Binding("enter", "close", "Close"),
        Binding("q", "close", "Close"),
        Binding("question_mark", "close", "Close"),
    ]
    DEFAULT_CSS = """
    KeysModal { align: center middle; background: rgba(0,0,0,0.55); }
    #keys-box { width: 64; height: auto; border: round $accent; background: $surface; padding: 1 2; }
    """
    _HELP = (
        "ai-quotas TUI keys\n\n"
        "  ↑/↓ or j/k   move through commands (scroll when zoomed)\n"
        "  [ / ]        jump previous / next swimlane\n"
        "  Enter / →    zoom view · open Dashboard · run action\n"
        "  Esc / ←      return from zoom or close filter\n"
        "  p            print current preview to stdout and exit\n"
        "  c            copy command to clipboard\n"
        "  r            refresh current preview\n"
        "  /            filter commands across all swimlanes\n"
        "  q            quit"
    )

    def compose(self) -> ComposeResult:
        with Vertical(id="keys-box"):
            yield Static(self._HELP, markup=False)

    def action_close(self) -> None:
        self.dismiss(None)


def copy_to_clipboard(text: str) -> bool:
    """Copy *text* to the OS clipboard when a standard clipboard helper exists."""
    for tool in (("pbcopy",), ("wl-copy",), ("xclip", "-selection", "clipboard")):
        exe = shutil.which(tool[0])
        if exe:
            try:
                subprocess.run([exe, *tool[1:]], input=text, text=True, check=True, timeout=3)
                return True
            except (OSError, subprocess.SubprocessError):
                return False
    return False


def open_browser(url: str) -> None:
    """Open *url* in the OS browser without blocking the TUI."""
    opener = "open" if sys.platform == "darwin" else shutil.which("xdg-open")
    if opener:
        try:
            subprocess.Popen([opener, url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return
        except OSError:
            pass
    webbrowser.open(url)
