"""Interactive Textual help and preview browser for ai-quotas."""

from __future__ import annotations

import argparse
import contextlib
import os
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import ClassVar, Literal

from rich.text import Text
from textual import events, on
from textual.app import App, ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Container, Vertical, VerticalScroll
from textual.widgets import Input, OptionList, Static

from ai_quotas.help_catalog import CommandItem, Swimlane, build_catalog
from ai_quotas.help_previews import PreviewResult, render_preview, resolve_monitor_url
from ai_quotas.tui_modals import (
    APP_CSS,
    ConfirmModal,
    KeysModal,
    build_option_list,
    copy_to_clipboard,
    open_browser,
)
from ai_quotas.ui_log import log_ui_event

CELL_ASPECT = 2.0
MIN_WIDE_COLS = 100


def is_wide_terminal(width: int, height: int) -> bool:
    """True when side-by-side layout has comfortable width and aspect ratio."""
    return width >= MIN_WIDE_COLS and width > height * CELL_ASPECT


@dataclass(frozen=True)
class ExitAction:
    """Action requested when exiting the TUI back to the terminal."""

    kind: Literal["print", "exec"]
    text: str = ""
    argv: tuple[str, ...] = ()


class QuotasTuiApp(App[ExitAction | None]):
    """Split-pane interactive explorer for ai-quotas views and commands."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("q", "quit_tui", "Quit", show=False),
        Binding("j", "move_cursor(1)", "Down", show=False),
        Binding("k", "move_cursor(-1)", "Up", show=False),
        Binding("bracketleft", "jump_lane(-1)", "Prev lane", show=False),
        Binding("bracketright", "jump_lane(1)", "Next lane", show=False),
        Binding("right", "activate", "Open", show=False),
        Binding("l", "activate", "Open", show=False),
        Binding("left", "unzoom", "Back", show=False),
        Binding("h", "unzoom", "Back", show=False),
        Binding("escape", "escape", "Back", show=False),
        Binding("p", "print_exit", "Print", show=False),
        Binding("c", "copy_cmd", "Copy", show=False),
        Binding("r", "refresh_preview", "Refresh", show=False),
        Binding("slash", "open_filter", "Filter", show=False),
        Binding("question_mark", "show_keys", "Keys", show=False),
    ]
    DEFAULT_CSS = APP_CSS

    def __init__(
        self, *, path: Path, initial_id: str = "table",
        parser: argparse.ArgumentParser | None = None, catalog: tuple[Swimlane, ...] | None = None,
    ) -> None:
        super().__init__()
        self._path, self._initial_id, self._parser = path, initial_id, parser
        self._catalog = catalog if catalog is not None else build_catalog()
        self._items_by_id = {it.id: it for ln in self._catalog for it in ln.items}
        self._oid_lane = {f"item:{it.id}": idx for idx, ln in enumerate(self._catalog) for it in ln.items}
        self._oid_lane.update({f"__toggle:{ln.id}": idx for idx, ln in enumerate(self._catalog)})
        self._plumbing_expanded = False
        self._filter_query = ""
        self._active_id: str | None = None
        self._cache: dict[str, tuple[int, PreviewResult]] = {}
        self._loading: tuple[str, int] | None = None
        self._gen = 0
        self._first_row_by_lane: list[str] = []

    def compose(self) -> ComposeResult:
        with Container(id="main"):
            with Vertical(id="list-pane"):
                yield Input(placeholder="filter commands… (Esc to clear)", id="filter-input")
                yield OptionList(id="items", markup=False)
            with VerticalScroll(id="preview-pane"):
                yield Static("", id="preview-header", markup=False)
                yield Static("", id="preview-body", markup=False)
        yield Static("", id="keys", markup=False)

    def on_mount(self) -> None:
        self._apply_layout(self.size.width, self.size.height)
        self._rebuild_options(select_id=self._initial_id)
        self.query_one("#items", OptionList).focus()
        log_ui_event("tui_open", self._initial_id, f"{self.size.width}x{self.size.height}")

    def on_resize(self, event: events.Resize) -> None:
        self._apply_layout(event.size.width, event.size.height)
        if self._active_id and not self._active_id.startswith("__toggle:"):
            self.call_after_refresh(self._refresh_if_width_changed, self._active_id)

    def on_key(self, event: events.Key) -> None:
        if event.key == "enter" and len(self.screen_stack) == 1 and isinstance(self.focused, VerticalScroll):
            self._activate_current()
            event.stop()

    def _apply_layout(self, width: int, height: int) -> None:
        main = self.query_one("#main", Container)
        wide = is_wide_terminal(width, height)
        main.set_class(wide, "wide")
        main.set_class(not wide, "tall")

    def _rebuild_options(self, *, select_id: str | None = None) -> None:
        ol = self.query_one("#items", OptionList)
        options, id_to_index, self._first_row_by_lane = build_option_list(
            self._catalog,
            self._filter_query.strip().lower(),
            plumbing_expanded=self._plumbing_expanded,
        )
        ol.set_options(options)
        target_key = f"item:{select_id}" if select_id and f"item:{select_id}" in id_to_index else None
        if target_key is None:
            target_key = next((k for k in id_to_index if k.startswith("item:")), None) or next(iter(id_to_index), None)
        if target_key is not None:
            ol.highlighted = id_to_index[target_key]
            self._handle_focus_id(target_key)

    def _handle_focus_id(self, oid: str | None) -> None:
        if oid and oid.startswith("item:"):
            self._select_item(oid.split(":", 1)[1])
        elif oid and oid.startswith("__toggle:"):
            self._active_id = oid
            self.query_one("#preview-header", Static).update(Text("Plumbing  ·  collapsed maintenance commands", style="bold cyan"))
            self.query_one("#preview-body", Static).update(Text("Press Enter or → to expand.", style="dim"))
            self._update_keys_bar(None)

    def _preview_width(self) -> int:
        pane_w = self.query_one("#preview-pane", VerticalScroll).size.width
        return max(60, pane_w - 4) if pane_w > 0 else 0

    def _refresh_if_width_changed(self, item_id: str) -> None:
        if self._active_id != item_id:
            return
        width = self._preview_width()
        cached = self._cache.get(item_id)
        if width > 0 and (cached is None or cached[0] != width):
            self._select_item(item_id)

    def _select_item(self, item_id: str) -> None:
        item = self._items_by_id.get(item_id)
        if item is None:
            return
        self._active_id = item_id
        width = self._preview_width()
        if width == 0:  # wait for first layout pass before computing responsive previews
            self._set_preview_header(item, "loading…")
            self.query_one("#preview-body", Static).update(Text(f"Loading {item.title}…", style="dim"))
            self._update_keys_bar(item)
            self.call_after_refresh(self._refresh_if_width_changed, item_id)
            return
        cached = self._cache.get(item_id)
        if cached is not None and cached[0] == width:
            self._set_preview_header(item, cached[1].status)
            self.query_one("#preview-body", Static).update(Text.from_ansi(cached[1].body))
            self._update_keys_bar(item)
            return
        if self._loading == (item_id, width):
            return
        self._set_preview_header(item, "loading…")
        self.query_one("#preview-body", Static).update(Text(f"Loading {item.title}…", style="dim"))
        self._update_keys_bar(item)
        self._gen += 1
        gen = self._gen
        self._loading = (item_id, width)
        threading.Thread(
            target=self._load_preview_worker,
            args=(item, gen, width),
            daemon=True,
        ).start()

    def _load_preview_worker(self, item: CommandItem, gen: int, width: int) -> None:
        t0 = time.perf_counter()
        res = render_preview(item, path=self._path, width=width, parser=self._parser, color=True)
        ms = round((time.perf_counter() - t0) * 1000)
        ok = not res.status.startswith("error:")
        log_ui_event("tui_tab" if ok else "tui_error", item.id, f"w={width} {ms}ms · {res.status}", ok=ok)
        if not self.is_running:
            return
        with contextlib.suppress(RuntimeError):
            self.call_from_thread(self._apply_preview, gen, width, res)

    def _apply_preview(self, gen: int, width: int, res: PreviewResult) -> None:
        self._cache[res.item.id] = (width, res)
        if self._loading == (res.item.id, width):
            self._loading = None
        if gen != self._gen or self._active_id != res.item.id:
            return
        self._set_preview_header(res.item, res.status)
        self.query_one("#preview-body", Static).update(Text.from_ansi(res.body))
        self.query_one("#preview-pane", VerticalScroll).scroll_home(animate=False)
        self._update_keys_bar(res.item)

    def _set_preview_header(self, item: CommandItem, status: str) -> None:
        hdr = Text.assemble((item.title, "bold cyan"), ("  ", ""), (item.command, "dim"), ("\n", ""), (f"{item.summary}  ·  {status}", "dim"))
        self.query_one("#preview-header", Static).update(hdr)

    def _update_keys_bar(self, item: CommandItem | None) -> None:
        zoomed = self.query_one("#main", Container).has_class("zoomed")
        if item is None:
            hint = "Enter expand/collapse"
        elif item.kind == "web":
            hint = "Enter open browser"
        elif item.kind == "action":
            hint = "Enter copy hint" if item.hint_only else "Enter confirm & run" if item.confirm else "Enter run"
        else:
            hint = "Esc/Enter back" if zoomed else "Enter zoom"
        self.query_one("#keys", Static).update(f" ↑↓/jk move  [/] lane  {hint}  p print  c copy  r refresh  / filter  ? keys  q quit")

    def _toggle_plumbing(self) -> None:
        self._plumbing_expanded = not self._plumbing_expanded
        target = "sampler" if self._plumbing_expanded else None
        self._rebuild_options(select_id=target)

    def _activate_current(self) -> None:
        if isinstance(self.focused, Input):
            self.query_one("#items", OptionList).focus()
            return
        if self._active_id and self._active_id.startswith("__toggle:"):
            self._toggle_plumbing()
            return
        item = self._items_by_id.get(self._active_id or "")
        if item is None:
            return
        if item.kind == "view":
            self._toggle_zoom()
        elif item.kind == "web":
            cached = self._cache.get(item.id)
            url = cached[1].open_url if cached and cached[1].open_url else resolve_monitor_url()
            open_browser(url)
            self.notify(f"Opened {url}")
        elif item.hint_only:
            copy_to_clipboard(item.command)
            self.notify(f"Copied template: {item.command}")
        elif item.confirm and item.action_argv:
            argv = item.action_argv
            self.push_screen(ConfirmModal(item), callback=lambda ok: self.exit(ExitAction("exec", argv=argv)) if ok else None)
        elif item.action_argv:
            self.exit(ExitAction("exec", argv=item.action_argv))

    def _toggle_zoom(self) -> None:
        main = self.query_one("#main", Container)
        zoomed = not main.has_class("zoomed")
        main.set_class(zoomed, "zoomed")
        (self.query_one("#preview-pane", VerticalScroll) if zoomed else self.query_one("#items", OptionList)).focus()
        self._update_keys_bar(self._items_by_id.get(self._active_id or ""))
        if self._active_id and not self._active_id.startswith("__toggle:"):
            self.call_after_refresh(self._refresh_if_width_changed, self._active_id)

    @on(OptionList.OptionHighlighted, "#items")
    def on_option_highlighted(self, event: OptionList.OptionHighlighted) -> None:
        self._handle_focus_id(event.option.id)

    @on(OptionList.OptionSelected, "#items")
    def on_option_selected(self, event: OptionList.OptionSelected) -> None:
        self._handle_focus_id(event.option.id)
        self._activate_current()

    @on(Input.Changed, "#filter-input")
    def on_filter_changed(self, event: Input.Changed) -> None:
        self._filter_query = event.value
        self._rebuild_options(select_id=self._active_id)

    @on(Input.Submitted, "#filter-input")
    def on_filter_submitted(self) -> None:
        self.query_one("#items", OptionList).focus()

    def action_activate(self) -> None:
        if not isinstance(self.focused, Input):
            self._activate_current()

    def action_move_cursor(self, step: int) -> None:
        if isinstance(self.focused, Input):
            return
        if self.query_one("#main", Container).has_class("zoomed"):
            self.query_one("#preview-pane", VerticalScroll).scroll_relative(y=3 * step, animate=False)
            return
        ol = self.query_one("#items", OptionList)
        ol.action_cursor_down() if step > 0 else ol.action_cursor_up()

    def action_jump_lane(self, step: int) -> None:
        if isinstance(self.focused, Input) or not self._first_row_by_lane:
            return
        cur = f"item:{self._active_id}" if self._active_id and not self._active_id.startswith("__toggle:") else (self._active_id or "")
        lanes = self._first_row_by_lane
        cur_lane = self._oid_lane.get(cur)
        lane_ids = [self._oid_lane.get(row) for row in lanes]
        idx = (lane_ids.index(cur_lane) + step) % len(lanes) if cur_lane in lane_ids else (0 if step > 0 else len(lanes) - 1)
        nxt = lanes[idx]
        ol = self.query_one("#items", OptionList)
        for pos, opt in enumerate(ol.options):
            if opt.id == nxt:
                ol.highlighted = pos
                self._handle_focus_id(nxt)
                break

    def action_unzoom(self) -> None:
        if not isinstance(self.focused, Input) and self.query_one("#main", Container).has_class("zoomed"):
            self._toggle_zoom()

    def action_escape(self) -> None:
        fin = self.query_one("#filter-input", Input)
        if fin.has_class("visible"):
            fin.value = ""
            fin.remove_class("visible")
            self._filter_query = ""
            self._rebuild_options(select_id=self._active_id)
            self.query_one("#items", OptionList).focus()
        elif self.query_one("#main", Container).has_class("zoomed"):
            self._toggle_zoom()

    def action_open_filter(self) -> None:
        fin = self.query_one("#filter-input", Input)
        fin.add_class("visible")
        fin.focus()

    def action_print_exit(self) -> None:
        if isinstance(self.focused, Input):
            return
        item = self._items_by_id.get(self._active_id or "")
        if item is None:
            return
        cached = self._cache.get(item.id)
        res = cached[1] if cached is not None else render_preview(item, path=self._path, parser=self._parser, color=True)
        self.exit(ExitAction("print", text=res.body))

    def action_copy_cmd(self) -> None:
        if isinstance(self.focused, Input):
            return
        item = self._items_by_id.get(self._active_id or "")
        if item:
            ok = copy_to_clipboard(item.command)
            self.notify(f"{'Copied' if ok else 'Command'}: {item.command}")

    def action_refresh_preview(self) -> None:
        if isinstance(self.focused, Input) or not self._active_id:
            return
        self._cache.pop(self._active_id, None)
        self._loading = None
        self._select_item(self._active_id)

    def action_show_keys(self) -> None:
        if not isinstance(self.focused, Input):
            self.push_screen(KeysModal())

    def action_quit_tui(self) -> None:
        if not isinstance(self.focused, Input):
            self.exit(None)


def run_tui(*, path: Path, initial_id: str = "table", parser: argparse.ArgumentParser | None = None) -> int:
    """Launch the interactive TUI and carry out any requested exit action."""
    if initial_id == "help":
        initial_id = "table"
    action = QuotasTuiApp(path=path, initial_id=initial_id, parser=parser).run()
    if action is None:
        return 0
    if action.kind == "print":
        print(action.text)
        return 0
    if action.kind == "exec" and action.argv:
        os.execv(sys.executable, [sys.executable, "-m", "ai_quotas", *action.argv])
    return 0
