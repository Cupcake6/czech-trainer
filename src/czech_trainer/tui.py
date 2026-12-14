"""Textual TUI.  All data access goes through ``db.Lexicon``; this module
only renders screens and collects keystrokes.

Why Textual (and not curses): curses ``init_color`` works by *redefining
terminal palette slots*, which many terminals render wrongly (the whole
UI ending up in a bogus green).  Textual/Rich emits proper per-character
truecolor escapes and CSS-driven backgrounds, so the Catppuccin Mocha
theme below (very dark ``#1e1e2e`` base) looks the same everywhere.

Keys: ``q`` quits/back-to-menu everywhere (in typing fields only while
the field is empty, so answers may still contain ``q``); ``F2`` is an
alias.  ``Esc`` is not used anywhere.
"""
from __future__ import annotations

import asyncio
import random

from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.coordinate import Coordinate
from textual.screen import Screen
from textual.widgets import DataTable, Input, ListItem, ListView, Static

from .db import DATASETS, Lexicon, dataset_path
from .settings import (
    BIAS_MAX,
    BIAS_MIN,
    BIAS_STEP,
    GENDER_LABELS_CS as GENDER_FILTER_LABELS,
    GENDER_OPTIONS,
    WEIGHT_MAX,
    WEIGHT_MIN,
    WEIGHT_STEP,
    Settings,
    delete_preset,
    list_presets,
    load_preset,
    rename_preset,
    save_preset,
    validate_preset_name,
)
from .model import (
    CASES,
    NUMBERS,
    CASE_LABELS_CS,
    NUMBER_LABELS_CS,
    GENDER_LABELS_CS,
    Cell,
    Phrase,
    SessionResult,
    char_diff,
    check,
)

# Catppuccin Mocha
BASE = "#1e1e2e"
MANTLE = "#181825"
SURFACE = "#313244"
OVERLAY = "#45475a"
TEXT_C = "#cdd6f4"
SUBTEXT = "#a6adc8"
MUTED = "#6c7086"
MAUVE = "#cba6f7"
BLUE = "#89b4fa"
TEAL = "#94e2d5"
GREEN = "#a6e3a1"
RED = "#f38ba8"
PEACH = "#fab387"

CSS = f"""
Screen {{
    align: center middle;
    background: #11111b;
    color: {TEXT_C};
}}
#panel {{
    width: 92;
    max-width: 96%;
    height: auto;
    max-height: 96%;
    background: {BASE};
    border: solid {SURFACE};
    padding: 1 3;
}}
#title {{ color: {MAUVE}; text-style: bold; }}
.subtext {{ color: {SUBTEXT}; }}
.muted {{ color: {MUTED}; }}
#hints {{
    height: 1;
    margin-top: 1;
    background: {MANTLE};
    color: {SUBTEXT};
    padding: 0 2;
}}
DataTable {{
    width: 100%;
    background: {BASE};
    color: {TEXT_C};
    height: 10;
}}
DataTable .datatable--header {{
    background: {BASE};
    color: {MUTED};
    text-style: bold;
}}
DataTable .datatable--cursor {{
    background: {SURFACE};
    color: {TEXT_C};
    text-style: bold;
}}
DataTable .datatable--header-cursor {{
    background: {BASE};
    color: {MUTED};
}}
DataTable .datatable--row-label {{
    background: {BASE};
    color: {SUBTEXT};
}}
DataTable .datatable--row-label-cursor {{
    background: {SURFACE};
    color: {TEXT_C};
    text-style: bold;
}}
Input {{
    background: {MANTLE};
    color: {TEXT_C};
    border: solid {OVERLAY};
    width: 100%;
}}
Input:focus {{
    background: {SURFACE};
    border: solid {MAUVE};
}}
.field-label {{ width: 30; color: {SUBTEXT}; }}
.field-label-active {{ width: 30; color: {MAUVE}; text-style: bold; }}
.field-row {{ height: 3; }}
.field-slot {{ width: 1fr; height: 3; }}
.setting-row-active {{ color: {TEXT_C}; }}
ListView {{
    height: auto;
    max-height: 12;
    background: {MANTLE};
    border: solid {SURFACE};
}}
ListView > ListItem {{ padding: 0 1; color: {SUBTEXT}; }}
ListView > ListItem.-highlight {{
    background: {MAUVE};
    color: {BASE};
    text-style: bold;
}}
ListView > ListItem.-highlight Static {{
    background: {MAUVE};
    color: {BASE};
    text-style: bold;
}}
#panels {{
    width: 112;
    max-width: 96%;
    height: 92%;
    max-height: 96%;
}}
.side-panel {{
    background: {BASE};
    border: solid {SURFACE};
    padding: 1 2;
    height: 100%;
}}
#panel-left {{ width: 36; }}
#panel-right {{ width: 1fr; overflow-y: auto; }}
.panel-active {{ border: solid {MAUVE}; }}
.entry {{
    height: auto;
    background: {BASE};
    border: solid {BASE};
    padding: 0 1;
    margin-bottom: 1;
}}
.entry-selected {{
    background: {SURFACE};
    border: solid {MAUVE};
}}
.entry-focused {{
    background: #3a415f;
    border: solid {TEAL};
}}
.entry-title {{ color: {MAUVE}; text-style: bold; }}
.btn-active {{
    background: {SURFACE};
    color: {TEXT_C};
    text-style: bold;
}}
"""


def _tick(cell: Cell, selected: set[Cell]) -> Text:
    if cell in selected:
        return Text("●", style=TEAL)
    return Text("○", style=MUTED)


class AnswerInput(Input):
    """Input that quits to the menu on F2, or on ``q`` while empty, and
    moves between fields with ↑/↓.  ←/→ deliberately only move the caret
    within the text (they never hop to another field at the edges)."""

    def on_key(self, event) -> None:
        screen = self.screen
        if event.key == "f2" or event.key == "ctrl+q" or (
            event.key == "q" and not self.value
        ):
            event.stop()
            event.prevent_default()
            self.screen.dismiss(None)
        elif event.key == "down":
            event.stop(); event.prevent_default()
            screen._move_focus(1)
        elif event.key == "up":
            event.stop(); event.prevent_default()
            screen._move_focus(-1)
        # left/right: fall through to Input's own caret movement


class PhraseSessionScreen(Screen[list[SessionResult] | None]):
    """Whole practice session in ONE screen with a constant layout.

    The title, prompt, hint, field labels and row positions never move:
    checking a phrase only swaps each input for its diff inside its own
    fixed-height row, and Enter loads the next phrase into the same
    widgets.  Dismisses with the list of results on completion, or
    ``None`` when quitting (q/F2) mid-session.
    """

    def __init__(self, lexicon: Lexicon, rng: random.Random, cells: list[Cell], rounds: int,
                 templates: dict[str, float] | None = None,
                 freq_bias: float = 0.5, gender_filter: str = "all",
                 log_directory=None):
        super().__init__()
        self.lexicon = lexicon
        self.rng = rng
        self.cells = cells
        self.rounds = rounds
        self.templates = templates
        self.freq_bias = freq_bias
        self.gender_filter = gender_filter
        self.log_directory = log_directory
        self.index = 0
        self.checked = False
        self.results: list[SessionResult] = []
        self.phrase = lexicon.random_phrase(
            cells, rng=rng, templates=templates,
            freq_bias=freq_bias, gender_filter=gender_filter,
        )

    # -- text builders -------------------------------------------------------
    @staticmethod
    def _prompt_text(phrase: Phrase) -> Text:
        text = Text()
        text.append("Sklonuj ", style=SUBTEXT)
        text.append(f"({phrase.start_cell.label.lower()})  ", style=MUTED)
        text.append(phrase.nominative_singular, style=f"bold {TEXT_C}")
        return text

    @staticmethod
    def _hint_text(phrase: Phrase) -> str:
        noun = phrase.components[-1].lexeme
        parts = []
        if noun.gender:
            parts.append(GENDER_LABELS_CS.get(noun.gender, noun.gender))
        if noun.animacy:
            parts.append("animováno" if noun.animacy == "ANIM" else "neanimováno")
        return f"podstatné jméno — rod {' · '.join(parts)}" if parts else ""

    @staticmethod
    def _hints_text(checked: bool) -> Text:
        text = Text()
        items = (
            [("Enter", " další fráze   "), ("q / F2", " menu")]
            if checked else
            [("↑↓", " mezi poli   "), ("Tab/Enter", " další / kontrola   "), ("q/F2", " menu")]
        )
        for key, desc in items:
            text.append(key, style=f"bold {PEACH}")
            text.append(desc, style=SUBTEXT)
        return text

    @staticmethod
    def _diff_text(grade) -> Text:
        """User line + correct line with per-character highlighting."""
        text = Text()
        if grade.ok:
            # the whole correct slovní spojení, in green (dopamine hit)
            text.append(grade.user, style=f"bold {GREEN}")
            if len(grade.accepted) > 1 and grade.user not in grade.accepted:
                text.append("  ✓ varianta", style=GREEN)
            return text
        d = char_diff(grade.user, grade.correct)
        for ch, mark in zip(grade.user, d.user_marks):
            if mark == "!":
                text.append(ch, style=f"bold underline {RED}")
            elif mark == "-":
                text.append(ch, style=f"dim {RED}")
            else:
                text.append(ch, style=TEXT_C)
        text.append("\n")
        for ch, mark in zip(grade.correct, d.correct_marks):
            if mark == "!":
                text.append(ch, style=f"bold underline {GREEN}")
            elif mark == "-":
                text.append(ch, style=f"bold {GREEN}")
            else:
                text.append(ch, style=TEXT_C)
        return text

    # -- layout ---------------------------------------------------------------
    def compose(self) -> ComposeResult:
        with Vertical(id="panel"):
            yield Static(f"❯  Fráze 1/{self.rounds}", id="title")
            yield Static(self._prompt_text(self.phrase), id="prompt")
            yield Static(self._hint_text(self.phrase), id="hint", classes="muted")
            yield Static("")
            for i, cell in enumerate(self.cells):
                cls = "field-label-active" if i == 0 else "field-label"
                with Horizontal(classes="field-row"):
                    yield Static(("❯ " if i == 0 else "  ") + f"{cell.label}:", classes=cls, id=f"label{i}")
                    with Vertical(id=f"slot{i}", classes="field-slot"):
                        yield AnswerInput(id=f"in{i}", placeholder="…")
            yield Static(self._hints_text(False), id="hints")

    def on_mount(self) -> None:
        self.query_one("#in0", Input).focus()

    # -- flow -------------------------------------------------------------------
    def _set_active_marker(self, active: int) -> None:
        for i, cell in enumerate(self.cells):
            lbl = self.query_one(f"#label{i}", Static)
            lbl.update(("❯ " if i == active else "  ") + f"{cell.label}:")
            lbl.set_class(i == active, "field-label-active")
            lbl.set_class(i != active, "field-label")

    def _move_focus(self, delta: int) -> None:
        inputs = list(self.query(AnswerInput))
        if not inputs:
            return
        focused = self.focused
        if focused not in inputs:
            return
        idx = inputs.index(focused)  # type: ignore[arg-type]
        nxt = min(max(idx + delta, 0), len(inputs) - 1)
        inputs[nxt].focus()
        self._set_active_marker(nxt)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if self.checked:
            return
        inputs = list(self.query(AnswerInput))
        idx = inputs.index(event.input)  # type: ignore[arg-type]
        if idx < len(inputs) - 1:
            inputs[idx + 1].focus()
            self._set_active_marker(idx + 1)
            return
        self._check(inputs)

    def _check(self, inputs: list[AnswerInput]) -> None:
        grades = [check(self.phrase, cell, inp.value) for cell, inp in zip(self.cells, inputs)]
        result = SessionResult(grades)
        self.results.append(result)
        # log immediately (best effort: a broken log must never break practice)
        try:
            from .history import append_grades

            append_grades(self.phrase, result, self.log_directory)
        except Exception:
            pass
        self.checked = True
        for i, (grade, cell) in enumerate(zip(grades, self.cells)):
            slot = self.query_one(f"#slot{i}", Vertical)
            slot.remove_children()
            slot.mount(Static(self._diff_text(grade)))
            lbl = self.query_one(f"#label{i}", Static)
            text = Text()
            text.append("✓ " if grade.ok else "✗ ",
                        style=f"bold {GREEN if grade.ok else RED}")
            text.append(f"{cell.label}:", style=SUBTEXT)
            lbl.update(text)
        self.query_one("#hints", Static).update(self._hints_text(True))

    def _next_phrase(self) -> None:
        if self.index >= self.rounds - 1:
            self.dismiss(self.results)
            return
        self.index += 1
        self.checked = False
        self.phrase = self.lexicon.random_phrase(
            self.cells, rng=self.rng, templates=self.templates,
            freq_bias=self.freq_bias, gender_filter=self.gender_filter,
        )
        self.query_one("#title", Static).update(f"❯  Fráze {self.index + 1}/{self.rounds}")
        self.query_one("#prompt", Static).update(self._prompt_text(self.phrase))
        self.query_one("#hint", Static).update(self._hint_text(self.phrase))
        for i, cell in enumerate(self.cells):
            slot = self.query_one(f"#slot{i}", Vertical)
            slot.remove_children()
            slot.mount(AnswerInput(id=f"in{i}", placeholder="…"))
            lbl = self.query_one(f"#label{i}", Static)
            lbl.update(("❯ " if i == 0 else "  ") + f"{cell.label}:")
            lbl.set_class(i == 0, "field-label-active")
            lbl.set_class(i != 0, "field-label")
        self.query_one("#hints", Static).update(self._hints_text(False))
        self.query_one("#in0", Input).focus()

    def on_key(self, event) -> None:
        if not self.checked:
            return  # typing state: AnswerInput handles q/F2, Input handles Enter
        if event.key == "enter":
            event.stop()
            self._next_phrase()
        elif event.key in ("q", "f2", "ctrl+q"):
            event.stop()
            self.dismiss(None)


class SummaryScreen(Screen[None]):
    BINDINGS = [
        Binding("enter", "done", "menu"),
        Binding("q", "done", "menu"),
        Binding("f2", "done", "menu", show=False),
    ]

    def __init__(self, results: list[SessionResult]):
        super().__init__()
        self.results = results

    def action_done(self) -> None:
        self.dismiss(None)

    def compose(self) -> ComposeResult:
        with Vertical(id="panel"):
            total = sum(r.total for r in self.results)
            correct = sum(r.correct for r in self.results)
            by_case: dict[str, list[int]] = {}
            for r in self.results:
                for case, (ok, n) in r.by_case().items():
                    slot = by_case.setdefault(case, [0, 0])
                    slot[0] += ok
                    slot[1] += n
            text = Text()
            text.append("★  Shrnutí cvičení\n\n", style=f"bold {MAUVE}")
            if total:
                pct = correct / total
                text.append(f"{correct}/{total} správně  ", style=f"bold {TEXT_C}")
                text.append(f"({pct:.0%})\n\n", style=GREEN if pct == 1 else PEACH)
            for case in CASES:
                if case in by_case:
                    ok, n = by_case[case]
                    style = GREEN if ok == n else PEACH
                    text.append("● " if ok == n else "◐ ", style=style)
                    text.append(f"{CASE_LABELS_CS[case]:<16}", style=TEXT_C)
                    text.append(f"{ok}/{n}\n", style=SUBTEXT)
            yield Static(text)
            hints = Text()
            hints.append("Enter / q", style=f"bold {PEACH}")
            hints.append("  zpět do menu", style=SUBTEXT)
            yield Static(hints, id="hints")


# --------------------------------------------------------------- settings rows
# Every setting appears in exactly ONE place, as a fully-expanded entry in
# the right panel of MenuScreen (see there):
#   cells (pád+číslo)  -> Pády a čísla entry (table)
#   freq_bias, gender  -> Slova entry
#   weights            -> Spojení entry
#   rounds             -> Cvičení entry
# All controls read/write the single Settings object on the app, so there
# is no second copy of any value to get out of sync.  Changes apply in
# memory immediately; nothing reaches disk except an explicit preset save.
class _StepperRow:
    def __init__(self, label, get_text, adjust, hint=""):
        self.label = label
        self.get_text = get_text      # () -> str
        self.adjust = adjust          # (delta: -1/+1) -> None
        self.hint = hint


def _num_row(label, get, set_, lo, hi, step, fmt, hint=""):
    def adj(delta):
        set_(max(lo, min(hi, round(get() + delta * step, 10))))
    return _StepperRow(label, lambda: fmt(get()), adj, hint)


def _cycle_row(label, options, get_index, set_index, fmt, hint=""):
    def adj(delta):
        set_index((get_index() + delta) % len(options))
    return _StepperRow(label, lambda: fmt(options[get_index()]), adj, hint)


def _word_rows(s: Settings) -> list[_StepperRow]:
    return [
        _num_row("Frekvence slov (bias)",
                 lambda: s.freq_bias, lambda v: setattr(s, "freq_bias", v),
                 BIAS_MIN, BIAS_MAX, BIAS_STEP, lambda v: f"{v:+.2f}",
                 "0 = rovnoměrně · záporné = vzácná slova"),
        _cycle_row("Rod podstatného jména",
                   GENDER_OPTIONS,
                   lambda: GENDER_OPTIONS.index(s.gender),
                   lambda i: setattr(s, "gender", GENDER_OPTIONS[i]),
                   lambda g: GENDER_FILTER_LABELS[g]),
    ]


def _phrase_rows(s: Settings) -> list[_StepperRow]:
    def wfmt(v):
        return f"{v:g}×" + (" (vypnuto)" if v == 0 else "")

    return [
        _num_row("Přídavné jméno (váha)",
                 lambda: s.weight_adjective, lambda v: setattr(s, "weight_adjective", v),
                 WEIGHT_MIN, WEIGHT_MAX, WEIGHT_STEP, wfmt, "0 = nikdy"),
        _num_row("Ukazovací zájmeno (váha)",
                 lambda: s.weight_demonstrative, lambda v: setattr(s, "weight_demonstrative", v),
                 WEIGHT_MIN, WEIGHT_MAX, WEIGHT_STEP, wfmt, "0 = nikdy"),
        _num_row("Přivlastňovací zájmeno (váha)",
                 lambda: s.weight_possessive, lambda v: setattr(s, "weight_possessive", v),
                 WEIGHT_MIN, WEIGHT_MAX, WEIGHT_STEP, wfmt, "0 = nikdy"),
    ]


def _exercise_rows(s: Settings) -> list[_StepperRow]:
    return [
        _num_row("Počet frází", lambda: s.rounds, lambda v: setattr(s, "rounds", int(v)),
                 1, 50, 1, lambda v: str(int(v))),
    ]


# --------------------------------------------------------------- preset screens
class _PromptInput(Input):
    def on_key(self, event) -> None:
        if event.key in ("f2", "ctrl+q"):
            event.stop(); event.prevent_default()
            self.screen.dismiss(None)


class PromptScreen(Screen[str | None]):
    def __init__(self, title: str, initial: str = "", confirm_label: str = "uložit"):
        super().__init__()
        self._title = title
        self._initial = initial
        self._confirm = confirm_label

    def compose(self) -> ComposeResult:
        with Vertical(id="panel"):
            yield Static(f"◆  {self._title}", id="title")
            yield Static("")
            yield _PromptInput(id="prompt", value=self._initial, placeholder="název presetu")
            yield Static("", id="perror")
            hints = Text()
            hints.append("Enter", style=f"bold {PEACH}")
            hints.append(f"  {self._confirm}      ", style=SUBTEXT)
            hints.append("F2", style=f"bold {PEACH}")
            hints.append("  zrušit", style=SUBTEXT)
            yield Static(hints, id="hints")

    def on_mount(self) -> None:
        inp = self.query_one("#prompt", _PromptInput)
        inp.focus()
        inp.cursor_position = len(inp.value)

    def show_error(self, msg: str) -> None:
        self.query_one("#perror", Static).update(Text(f"⚠ {msg}", style=RED))

    def on_input_submitted(self, event: Input.Submitted) -> None:
        self.dismiss(event.input.value)


class ConfirmDeleteScreen(Screen[bool]):
    """‘Ne’ is selected by default; deleting requires deliberate confirmation."""

    BINDINGS = [
        Binding("enter", "confirm", "potvrdit"),
        Binding("left", "toggle", "volba", show=False),
        Binding("right", "toggle", "volba", show=False),
        Binding("tab", "toggle", "volba", show=False),
        Binding("up", "toggle", "volba", show=False),
        Binding("down", "toggle", "volba", show=False),
        Binding("q", "cancel", "Ne", show=False),
        Binding("f2", "cancel", "Ne", show=False),
    ]

    def __init__(self, preset_name: str):
        super().__init__()
        self.preset_name = preset_name
        self.choice_no = True  # default: Ne

    def action_toggle(self) -> None:
        self.choice_no = not self.choice_no
        self._render_options()

    def action_confirm(self) -> None:
        self.dismiss(not self.choice_no)

    def action_cancel(self) -> None:
        self.dismiss(False)

    def compose(self) -> ComposeResult:
        with Vertical(id="panel"):
            yield Static("◆  Smazat preset?", id="title")
            yield Static("")
            text = Text()
            text.append("Opravdu smazat preset ", style=TEXT_C)
            text.append(repr(self.preset_name), style=f"bold {MAUVE}")
            text.append("?", style=TEXT_C)
            yield Static(text)
            yield Static("")
            yield Static("", id="confirm-opts")
            hints = Text()
            hints.append("←→", style=f"bold {PEACH}")
            hints.append("  volba      ", style=SUBTEXT)
            hints.append("Enter", style=f"bold {PEACH}")
            hints.append("  potvrdit", style=SUBTEXT)
            yield Static(hints, id="hints")

    def on_mount(self) -> None:
        self._render_options()

    def _render_options(self) -> None:
        text = Text()
        for label, active in (("Ne", self.choice_no), ("Ano", not self.choice_no)):
            text.append("❯ " if active else "  ", style=MAUVE if active else MUTED)
            style = f"bold {TEXT_C}" if active else SUBTEXT
            if label == "Ano" and active:
                style = f"bold {RED}"
            text.append(label, style=style)
            text.append("     ")
        self.query_one("#confirm-opts", Static).update(text)


class PresetsScreen(Screen[None]):
    BINDINGS = [
        Binding("d", "delete", "smazat"),
        Binding("r", "rename", "přejmenovat"),
        Binding("s", "save_as", "uložit jako"),
        Binding("q", "back", "zpět", show=False),
        Binding("f2", "back", "zpět", show=False),
    ]

    def compose(self) -> ComposeResult:
        with Vertical(id="panel"):
            yield Static("◆  Presety", id="title")
            d = self._app.presets_directory
            from .settings import presets_dir as _pd
            path = d or _pd()
            yield Static(f"složka: {path}", classes="muted")
            yield Static("")
            yield ListView(id="preset-list")
            yield Static("", id="pinfo")
            hints = Text()
            for key, desc in [
                ("Enter", " načíst   "), ("s", " uložit jako   "),
                ("r", " přejmenovat   "), ("d", " smazat   "), ("q", " zpět"),
            ]:
                hints.append(key, style=f"bold {PEACH}")
                hints.append(desc, style=SUBTEXT)
            yield Static(hints, id="hints")

    def on_mount(self) -> None:
        self.run_worker(self._refresh_list())

    @property
    def _app(self) -> "TrainerApp":
        return self.app  # type: ignore[return-value]

    def _info(self, msg: str, ok: bool = False) -> None:
        self.query_one("#pinfo", Static).update(Text(msg, style=GREEN if ok else RED))

    async def _refresh_list(self) -> None:
        lst = self.query_one("#preset-list", ListView)
        await lst.clear()
        self._names = list_presets(self._app.presets_directory)
        if not self._names:
            await lst.append(ListItem(Static("(žádné presety — klávesa s pro uložení)", classes="muted"), id="__empty__"))
        for i, name in enumerate(self._names):
            await lst.append(ListItem(Static(name), id=f"preset-{i}"))
        if self._names:
            lst.index = 0
        lst.focus()

    def _selected_name(self) -> str | None:
        lst = self.query_one("#preset-list", ListView)
        if not getattr(self, "_names", None):
            return None
        idx = lst.index if lst.index is not None else 0
        return self._names[idx] if 0 <= idx < len(self._names) else None

    def action_back(self) -> None:
        self.dismiss(None)

    def on_list_view_selected(self, event: ListView.Selected) -> None:
        self.action_load()

    def action_load(self) -> None:
        name = self._selected_name()
        if not name:
            self._info("Nejdřív vyber preset (nebo si jeden ulož klávesou s).")
            return
        try:
            settings = load_preset(name, self._app.presets_directory)
        except Exception as e:  # noqa: BLE001
            self._info(f"Načtení selhalo: {e}")
            return
        self._app.settings = settings
        self.dismiss(None)

    def action_save_as(self) -> None:
        self.run_worker(self._save_flow())

    async def _save_flow(self) -> None:
        name = await self.app.push_screen_wait(
            PromptScreen("Uložit nastavení jako preset"))
        if name is None:
            return
        err = validate_preset_name(name)
        if err:
            self._info(err)
            return
        try:
            save_preset(name, self._app.settings, self._app.presets_directory)
        except FileExistsError:
            self._info(f"Preset {name.strip()!r} už existuje — zvol jiný název.")
            return
        except Exception as e:  # noqa: BLE001
            self._info(f"Uložení selhalo: {e}")
            return
        self._info(f"Preset {name.strip()!r} uložen.", ok=True)
        await self._refresh_list()

    def action_rename(self) -> None:
        name = self._selected_name()
        if not name:
            self._info("Nejdřív vyber preset.")
            return
        self.run_worker(self._rename_flow(name))

    async def _rename_flow(self, old: str) -> None:
        new = await self.app.push_screen_wait(
            PromptScreen("Přejmenovat preset", initial=old, confirm_label="přejmenovat"))
        if new is None or new.strip() == old:
            return
        try:
            rename_preset(old, new, self._app.presets_directory)
        except FileExistsError:
            self._info(f"Preset {new.strip()!r} už existuje.")
            return
        except Exception as e:  # noqa: BLE001
            self._info(f"Přejmenování selhalo: {e}")
            return
        self._info(f"Preset {new.strip()!r} přejmenován na {new.strip()!r}.", ok=True)
        await self._refresh_list()

    def action_delete(self) -> None:
        name = self._selected_name()
        if not name:
            self._info("Nejdřív vyber preset.")
            return
        self.run_worker(self._delete_flow(name))

    async def _delete_flow(self, name: str) -> None:
        confirmed = await self.app.push_screen_wait(ConfirmDeleteScreen(name))
        if not confirmed:
            return
        delete_preset(name, self._app.presets_directory)
        self._info(f"Preset {name!r} smazán.", ok=True)
        await self._refresh_list()





class MenuScreen(Screen):
    """Two-panel start screen.

    Left panel (focused by default): Začít cvičení / Uložit preset… /
    Presety… / Ukončit buttons (Presety opens the preset management
    screen).

    Right panel: every setting fully expanded as a block ("entry") at its
    natural height — Pády a čísla (the cell table), Slova, Spojení,
    Cvičení.  The panel itself scrolls when entries don't fit.  Tab
    switches panels.  In the right panel, ↑/↓ first move the big
    selection between entries; Enter focuses the selected entry (↑/↓
    then move inside it, ←/→ adjust, Space toggles table cells);
    Enter again unfocuses back to entry selection.
    """

    BUTTONS = ["▶  Začít cvičení", "▤  Uložit preset…",
               "▦  Presety (načíst / spravovat)…", "✕  Ukončit"]
    ENTRY_DEFS = [
        ("cells", "Pády a čísla", "table"),
        ("words", "Slova", "rows"),
        ("phrase", "Spojení", "rows"),
        ("exercise", "Cvičení", "rows"),
    ]
    _FACTORIES = {"words": _word_rows, "phrase": _phrase_rows, "exercise": _exercise_rows}

    def __init__(self):
        super().__init__()
        self.panel = "left"          # "left" | "right"
        self.left_index = 0
        self.entry_index = 0
        self.mode = "entries"        # "entries" | "entry"
        self.row_index = 0
        self._rows_by_entry: dict[str, list[_StepperRow]] = {}

    @property
    def _app(self) -> "TrainerApp":
        return self.app  # type: ignore[return-value]

    # ---------------------------------------------------------------- compose
    def compose(self) -> ComposeResult:
        app = self._app
        self._rows_by_entry = {eid: self._FACTORIES[eid](app.settings)
                                 for eid in self._FACTORIES}
        with Horizontal(id="panels"):
            with Vertical(id="panel-left", classes="side-panel"):
                yield Static("◆  Český skloňovač", id="title")
                yield Static("trénink pádů", classes="muted")
                yield Static("")
                for i, label in enumerate(self.BUTTONS):
                    yield Static(label, id=f"btn{i}")
                yield Static("")
                yield Static("", id="info")
                hints = Text()
                for key, desc in [
                    ("Tab/←→", " panel   "),
                    ("↑↓", " pohyb   "),
                    ("Enter", " vybrat"),
                ]:
                    hints.append(key, style=f"bold {PEACH}")
                    hints.append(desc, style=SUBTEXT)
                yield Static(hints, id="hints")
            with Vertical(id="panel-right", classes="side-panel"):
                for eid, title, kind in self.ENTRY_DEFS:
                    with Vertical(id=f"entry-{eid}", classes="entry"):
                        yield Static(f"◆ {title}", classes="entry-title")
                        if kind == "table":
                            table = DataTable(id="table", cursor_type="cell",
                                              show_header=True, show_row_labels=True)
                            table.can_focus = False
                            table.add_column(NUMBER_LABELS_CS["SG"].capitalize(), key="SG")
                            table.add_column(NUMBER_LABELS_CS["PL"].capitalize(), key="PL")
                            for case in CASES:
                                table.add_row(
                                    _tick(Cell(case, "SG"), app.selected),
                                    _tick(Cell(case, "PL"), app.selected),
                                    label=CASE_LABELS_CS[case],
                                    key=case,
                                )
                            yield table
                        else:
                            for ri in range(len(self._rows_by_entry[eid])):
                                yield Static("", id=f"row-{eid}-{ri}")

    def on_mount(self) -> None:
        table = self.query_one("#table", DataTable)
        table.cursor_coordinate = Coordinate(0, 0)
        self._refresh_all()
        self._maybe_show_legacy_notice()
        self.run_worker(self._preload(), exclusive=False)
        if self._app.autostart:
            self.call_later(self._start_session)

    async def _preload(self) -> None:
        try:
            lexicon = self._app.lexicon_for(self._app.settings.dataset)
        except Exception:
            return
        await asyncio.to_thread(lexicon.preload)

    def _maybe_show_legacy_notice(self) -> None:
        legacy = self._app.settings.legacy_dataset_notice
        if legacy:
            self._refresh_info(
                f"Pozor: preset používal starou databázi ({legacy}) — "
                "přepnuto na Wiktionář (kaikki).")

    # ---------------------------------------------------------------- rendering
    def _refresh_all(self) -> None:
        app = self._app
        # settings object may have been replaced by a loaded preset: rebuild rows
        self._rows_by_entry = {eid: self._FACTORIES[eid](app.settings)
                                 for eid in self._FACTORIES}
        self._render_panels()
        self._render_left()
        self._render_entries()
        self._refresh_info()

    def _render_panels(self) -> None:
        left = self.query_one("#panel-left", Vertical)
        right = self.query_one("#panel-right", Vertical)
        left.set_class(self.panel == "left", "panel-active")
        right.set_class(self.panel == "right", "panel-active")

    def _render_left(self) -> None:
        for i, label in enumerate(self.BUTTONS):
            btn = self.query_one(f"#btn{i}", Static)
            active = self.panel == "left" and i == self.left_index
            btn.set_class(active, "btn-active")
            btn.update(("❯ " if active else "  ") + label)

    def _scroll_panel_to(self, widget) -> None:
        try:
            self.query_one("#panel-right", Vertical).scroll_to_widget(widget, animate=False)
        except Exception:
            pass

    def _render_entries(self) -> None:
        for i, (eid, _t, kind) in enumerate(self.ENTRY_DEFS):
            box = self.query_one(f"#entry-{eid}", Vertical)
            selected = self.panel == "right" and i == self.entry_index
            focused = selected and self.mode == "entry"
            box.set_class(selected, "entry-selected")
            box.set_class(focused, "entry-focused")
            if selected:
                self._scroll_panel_to(box)
            if kind == "rows":
                self._render_rows(eid, selected and self.mode == "entry")

    def _render_rows(self, eid: str, focus_rows: bool) -> None:
        for ri, row in enumerate(self._rows_by_entry[eid]):
            active = focus_rows and ri == self.row_index
            text = Text()
            text.append("❯ " if active else "  ", style=MAUVE if active else MUTED)
            text.append(f"{row.label}:  ", style=TEXT_C if active else SUBTEXT)
            # picked values always in bright peach so they scan quickly
            text.append(row.get_text(), style=f"bold {PEACH}")
            if row.hint:
                text.append(f"   {row.hint}", style=MUTED)
            self.query_one(f"#row-{eid}-{ri}", Static).update(text)

    def _refresh_info(self, msg: str | None = None, ok: bool = False, style: str | None = None) -> None:
        if msg is not None:
            self.query_one("#info", Static).update(
                Text(msg, style=style or (GREEN if ok else RED)))
            return
        app = self._app
        text = Text()
        text.append("vybráno ", style=SUBTEXT)
        text.append(str(len(app.selected)), style=f"bold {MAUVE}")
        text.append(" polí", style=SUBTEXT)
        if not app.selected:
            text.append("\n⚠ Nejdřív vyber aspoň jedno pole!", style=RED)
        self.query_one("#info", Static).update(text)

    def _refresh_table(self) -> None:
        app = self._app
        table = self.query_one("#table", DataTable)
        for case in CASES:
            for num in NUMBERS:
                table.update_cell(case, num, _tick(Cell(case, num), app.selected))

    # ---------------------------------------------------------------- actions
    def _activate_left(self) -> None:
        if self.left_index == 0:
            self._start_session()
        elif self.left_index == 1:
            self.run_worker(self._save_flow())
        elif self.left_index == 2:
            self.run_worker(self._open_screen(PresetsScreen()))
        else:
            self._app.exit()

    async def _open_screen(self, screen) -> None:
        await self.app.push_screen_wait(screen)
        self._refresh_table()
        self._refresh_all()
        self._maybe_show_legacy_notice()

    async def _save_flow(self) -> None:
        name = await self.app.push_screen_wait(
            PromptScreen("Uložit nastavení jako preset"))
        if name is None:
            return
        try:
            save_preset(name, self._app.settings, self._app.presets_directory)
        except Exception as e:  # noqa: BLE001
            self._refresh_info(str(e))
            return
        self._refresh_info(f"Preset {name.strip()!r} uložen.", ok=True)

    def _start_session(self) -> None:
        err = self._app.settings.validate()
        if err:
            self._refresh_info(err)
            return
        self._refresh_info()
        self.run_worker(self._run_session(), exclusive=False)

    async def _run_session(self) -> None:
        app = self._app
        s = app.settings
        cells = [Cell(c, n) for c in CASES for n in NUMBERS if Cell(c, n) in s.cells]
        try:
            lexicon = app.lexicon_for(s.dataset)
        except FileNotFoundError:
            fname = DATASETS.get(s.dataset, DATASETS["wiktionary"])[0]
            self._refresh_info(f"Databáze {s.dataset!r} chybí (data/{fname}) — spusť příslušný builder ve scripts/.")
            return
        self._refresh_info("Načítám databázi…", style=SUBTEXT)
        await asyncio.to_thread(lexicon.preload)
        lexicon.reset_seen()
        try:
            results = await self.app.push_screen_wait(
                PhraseSessionScreen(
                    lexicon, app.rng, cells, s.rounds,
                    templates=s.effective_templates(),
                    freq_bias=s.freq_bias, gender_filter=s.gender,
                    log_directory=app.presets_directory,
                )
            )
        except RuntimeError as e:
            self._refresh_info(str(e))
            return
        self._refresh_all()
        if results:
            await self.app.push_screen_wait(SummaryScreen(results))
            self._refresh_all()

    # ---------------------------------------------------------------- keys
    def on_key(self, event) -> None:
        k = event.key
        if k == "tab":
            event.stop(); event.prevent_default()
            self.panel = "left" if self.panel == "right" else "right"
            self.mode = "entries"
            self._render_panels(); self._render_left(); self._render_entries()
            return
        if self.panel == "left":
            self._handle_left(k, event)
        elif self.mode == "entries":
            self._handle_entries(k, event)
        else:
            self._handle_entry(k, event)

    def _handle_left(self, k, event) -> None:
        if k in ("down", "j"):
            event.stop(); self.left_index = min(len(self.BUTTONS) - 1, self.left_index + 1)
        elif k in ("up", "k"):
            event.stop(); self.left_index = max(0, self.left_index - 1)
        elif k in ("right", "l"):
            event.stop()
            self.panel = "right"; self.mode = "entries"
            self._render_panels(); self._render_left(); self._render_entries()
            return
        elif k in ("enter", "space"):
            event.stop(); self._activate_left()
            return
        elif k in ("q", "f2", "ctrl+q"):
            event.stop(); self._app.exit()
            return
        else:
            return
        self._render_left()

    def _handle_entries(self, k, event) -> None:
        if k in ("down", "j"):
            event.stop(); self.entry_index = min(len(self.ENTRY_DEFS) - 1, self.entry_index + 1)
        elif k in ("up", "k"):
            event.stop(); self.entry_index = max(0, self.entry_index - 1)
        elif k in ("left", "h"):
            event.stop(); self.panel = "left"
        elif k == "enter":
            event.stop()
            self.mode = "entry"
            self.row_index = 0
        elif k in ("q", "f2", "ctrl+q"):
            event.stop(); self.panel = "left"
        else:
            return
        self._render_panels(); self._render_left(); self._render_entries()

    def _handle_entry(self, k, event) -> None:
        eid, _t, kind = self.ENTRY_DEFS[self.entry_index]
        if k == "enter":
            event.stop()
            self.mode = "entries"
            self._render_entries()
            return
        if k in ("q", "f2", "ctrl+q"):
            event.stop()
            self.mode = "entries"
            self._render_entries()
            return
        if kind == "table":
            self._handle_table(k, event)
        else:
            self._handle_rows(k, event, eid)

    def _handle_table(self, k, event) -> None:
        table = self.query_one("#table", DataTable)
        coord = table.cursor_coordinate
        row, col = coord.row, coord.column
        if k in ("down", "j"):
            event.stop(); table.cursor_coordinate = Coordinate(min(len(CASES) - 1, row + 1), col)
        elif k in ("up", "k"):
            event.stop(); table.cursor_coordinate = Coordinate(max(0, row - 1), col)
        elif k in ("right", "l"):
            event.stop(); table.cursor_coordinate = Coordinate(row, min(1, col + 1))
        elif k in ("left", "h"):
            event.stop(); table.cursor_coordinate = Coordinate(row, max(0, col - 1))
        elif k == "space":
            event.stop()
            app = self._app
            cell = Cell(CASES[row], NUMBERS[col])
            if cell in app.selected:
                app.selected.discard(cell)
            else:
                app.selected.add(cell)
            table.update_cell(CASES[row], NUMBERS[col], _tick(cell, app.selected))
            self._refresh_info()
        elif k == "a":
            event.stop(); self._app.selected = {Cell(c, n) for c in CASES for n in NUMBERS}
            self._refresh_table(); self._refresh_info()
        elif k == "n":
            event.stop(); self._app.selected.clear()
            self._refresh_table(); self._refresh_info()

    def _handle_rows(self, k, event, eid: str) -> None:
        rows = self._rows_by_entry[eid]
        if k in ("down", "j"):
            event.stop(); self.row_index = min(len(rows) - 1, self.row_index + 1)
        elif k in ("up", "k"):
            event.stop(); self.row_index = max(0, self.row_index - 1)
        elif k in ("right", "l", "plus"):
            event.stop(); rows[self.row_index].adjust(1)
        elif k in ("left", "h", "minus"):
            event.stop(); rows[self.row_index].adjust(-1)
        else:
            return
        self._render_rows(eid, True)

class TrainerApp(App):
    CSS = CSS

    def __init__(self, lexicon: Lexicon, seed: int | None = None, rounds: int = 5,
                 settings: Settings | None = None, autostart: bool = False,
                 presets_directory=None):
        super().__init__()
        try:
            self.theme = "catppuccin-mocha"
        except Exception:
            self.theme = "textual-dark"
        self.lexicon = lexicon
        self.rng = random.Random(seed)
        self.settings: Settings = settings if settings is not None else Settings(rounds=rounds)
        self.autostart = autostart
        self.presets_directory = presets_directory
        # key the supplied lexicon by the file it actually is
        self._lexicons: dict[str, Lexicon] = {}
        for k in DATASETS:
            if lexicon.path == dataset_path(k):
                self._lexicons[k] = lexicon
                break
        else:
            self._lexicons["wiktionary"] = lexicon  # custom --db path: treat as the (only) dataset

    def lexicon_for(self, key: str) -> Lexicon:
        if key not in DATASETS:
            key = "wiktionary"  # legacy keys (e.g. "morflex" in old presets)
        if key not in self._lexicons:
            self._lexicons[key] = Lexicon(dataset_path(key))
        return self._lexicons[key]

    # backwards-compatible delegates onto the single Settings object
    @property
    def selected(self) -> set[Cell]:
        return self.settings.cells

    @selected.setter
    def selected(self, value: set[Cell]) -> None:
        self.settings.cells = value

    def on_mount(self) -> None:
        self.push_screen(MenuScreen())


def main_tui(lexicon: Lexicon, seed: int | None = None, rounds: int = 5,
             settings: Settings | None = None, autostart: bool = False,
             presets_directory=None) -> None:
    TrainerApp(lexicon, seed=seed, rounds=rounds, settings=settings,
               autostart=autostart, presets_directory=presets_directory).run()
