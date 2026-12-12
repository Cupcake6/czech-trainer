"""Core domain model. No I/O, no curses: safe to import and test headless.

Cases are stored as UniMorph codes (NOM, GEN, DAT, ACC, VOC, LOC, INS);
``LOC`` is the code after normalisation (source data uses ``ESS``).
"""
from __future__ import annotations

import difflib
from collections.abc import Iterable
from dataclasses import dataclass, field

CASES: tuple[str, ...] = ("NOM", "GEN", "DAT", "ACC", "VOC", "LOC", "INS")
NUMBERS: tuple[str, ...] = ("SG", "PL")

CASE_LABELS_CS: dict[str, str] = {
    "NOM": "Nominativ",
    "GEN": "Genitiv",
    "DAT": "Dativ",
    "ACC": "Akuzativ",
    "VOC": "Vokativ",
    "LOC": "Lokál",
    "INS": "Instrumentál",
}
NUMBER_LABELS_CS: dict[str, str] = {"SG": "singulár", "PL": "plurál"}
GENDER_LABELS_CS: dict[str, str] = {
    "MASC": "maskulinum",
    "FEM": "femininum",
    "NEUT": "neutrum",
}


def normalise_case(code: str) -> str | None:
    """Map source case codes (UniMorph ESS = locative) to our codes."""
    if code == "ESS":
        return "LOC"
    return code if code in CASES else None


def normalise(text: str) -> str:
    """Forgiving comparison key: case and whitespace ignored, diacritics NOT."""
    return " ".join(text.strip().lower().split())


@dataclass(frozen=True)
class Cell:
    case: str
    number: str

    @property
    def label(self) -> str:
        return f"{CASE_LABELS_CS[self.case]} ({NUMBER_LABELS_CS[self.number]})"


@dataclass(frozen=True)
class Lexeme:
    lemma: str
    pos: str  # N, ADJ, PRON
    gender: str | None  # MASC / FEM / NEUT / None (pronouns may vary by form)
    animacy: str | None  # ANIM / INAN / None
    kind: str | None = None  # for pronouns: PERSONAL / POSSESSIVE / DEMONSTRATIVE ...
    freq_rank: int | None = None  # rank within its POS by corpus frequency (1 = most frequent)
    freq_count: int = 0  # summed wordform frequency in the source frequency list


@dataclass
class PhraseComponent:
    """One word of the phrase plus all of its accepted forms per cell."""

    lexeme: Lexeme
    forms: dict[Cell, tuple[str, ...]]  # cell -> accepted variants (first = canonical)

    def form(self, cell: Cell) -> tuple[str, ...] | None:
        return self.forms.get(cell)


@dataclass
class Phrase:
    """A slovní spojení in nominativ singulár plus its full declension."""

    components: tuple[PhraseComponent, ...]
    template: str  # NOUN / ADJ_NOUN / POSS_NOUN / POSS_ADJ_NOUN / PRONOUN

    @property
    def start_cell(self) -> Cell:
        """Cell the phrase is given in: NOM SG normally; NOM PL for
        plural-only stems (e.g. personal pronouns my/vy/oni)."""
        sg = Cell("NOM", "SG")
        if all(sg in c.forms for c in self.components):
            return sg
        return Cell("NOM", "PL")

    @property
    def nominative_singular(self) -> str:
        return " ".join(
            c.forms[self.start_cell][0] for c in self.components
        )

    def answer(self, cell: Cell) -> str | None:
        """Canonical correct phrase for a cell, or None if any word lacks it."""
        parts: list[str] = []
        for c in self.components:
            variants = c.forms.get(cell)
            if not variants:
                return None
            parts.append(variants[0])
        return " ".join(parts)

    def variants(self, cell: Cell) -> tuple[str, ...]:
        """All accepted full-phrase variants for a cell (cartesian, capped)."""
        pools: list[tuple[str, ...]] = []
        for c in self.components:
            v = c.forms.get(cell)
            if not v:
                return ()
            pools.append(v)
        out: list[str] = [""]
        for pool in pools:
            out = [
                (head + " " if head else "") + v for head in out for v in pool
            ][:64]
        return tuple(out)

    def has_cells(self, cells: Iterable[Cell]) -> bool:
        return all(self.answer(c) is not None for c in cells)


@dataclass
class Grade:
    cell: Cell
    user: str
    correct: str  # canonical
    accepted: tuple[str, ...]
    ok: bool


def check(phrase: Phrase, cell: Cell, user_text: str) -> Grade:
    accepted = phrase.variants(cell)
    canonical = phrase.answer(cell) or ""
    return Grade(
        cell=cell,
        user=user_text,
        correct=canonical,
        accepted=accepted,
        ok=any(normalise(user_text) == normalise(a) for a in accepted),
    )


@dataclass
class CharDiff:
    """Character-level alignment of user text vs. correct text.

    ``user_marks`` / ``correct_marks`` align with the characters of the
    respective string: ' ' = same, '-' = missing/extra, '!' = different.
    """

    user_marks: str
    correct_marks: str


def char_diff(user: str, correct: str) -> CharDiff:
    sm = difflib.SequenceMatcher(a=correct, b=user, autojunk=False)
    cm = [" "] * len(correct)
    um = [" "] * len(user)
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            continue
        for i in range(i1, i2):
            cm[i] = "!" if tag == "replace" else "-"
        for j in range(j1, j2):
            um[j] = "!" if tag == "replace" else "-"
    return CharDiff(user_marks="".join(um), correct_marks="".join(cm))


@dataclass
class SessionResult:
    grades: list[Grade] = field(default_factory=list)

    @property
    def total(self) -> int:
        return len(self.grades)

    @property
    def correct(self) -> int:
        return sum(g.ok for g in self.grades)

    def by_case(self) -> dict[str, tuple[int, int]]:
        out: dict[str, list[int]] = {}
        for g in self.grades:
            slot = out.setdefault(g.cell.case, [0, 0])
            slot[1] += 1
            slot[0] += int(g.ok)
        return {k: (v[0], v[1]) for k, v in out.items()}
