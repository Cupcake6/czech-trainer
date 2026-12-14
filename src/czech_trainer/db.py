"""Data / querying engine.

Reads the SQLite lexicon built by ``scripts/build_db.py`` (real MorfFlex
forms converted to UniMorph tags -- see README) and generates random
``slovní spojení`` exercises.  No declension is computed here: every form
comes straight from the database; this module only *selects* and
*combines* attested forms that agree in gender/animacy.

Schema (created by scripts/build_db.py):

    meta(key, value)
    lexemes(id, lemma, pos, gender, animacy, kind, freq_rank, freq_count)
    forms(lexeme_id, case, number, gender, animacy, form, ord)

Noun rows carry the noun's own gender/animacy in ``forms``; adjective and
pronoun rows carry the gender/animacy they agree *with* (NULL where the
distinction does not apply, e.g. feminine/neuter adjectives).
"""
from __future__ import annotations

import random
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from .model import (
    CASES,
    NUMBERS,
    Cell,
    Lexeme,
    Phrase,
    PhraseComponent,
    normalise_case,
)

DATA_FILENAME = "wiktionary.db"

# Datasets (same schema; see scripts/build_wiktionary_db.py — the MorfFlex
# dataset was removed; unknown/legacy keys such as "morflex" in old presets
# fall back to the current dataset instead of failing):
# key -> (filename in data/, display label)
DATASETS: dict[str, tuple[str, str]] = {
    "wiktionary": ("wiktionary.db", "Wiktionář (kaikki)"),
}


def dataset_path(key: str) -> Path:
    filename = DATASETS.get(key, DATASETS["wiktionary"])[0]
    return default_db_path().parent / filename

# Phrase-type modes selectable in the menu (key ``t``): name -> template weights.
# The first mode is the default mix; DEM_ADJ_NOUN ("ta červená kniha",
# "ten vysoký chlapec") is the single most frequent template in it.
DEFAULT_TEMPLATES: dict[str, float] = {
    "DEM_ADJ_NOUN": 0.45,   # ta červená kniha, ten vysoký chlapec
    "ADJ_NOUN": 0.20,       # červená kniha
    "POSS_NOUN": 0.15,      # moji kamarádi
    "POSS_ADJ_NOUN": 0.10,  # moje červená kniha
    "DEM_NOUN": 0.10,       # ten dům
}
PHRASE_MODES: dict[str, dict[str, float]] = {
    "vše": DEFAULT_TEMPLATES,
    "ukazovací + přídavné jméno": {"DEM_ADJ_NOUN": 1.0},
    "ukazovací zájmeno": {"DEM_NOUN": 1.0, "DEM_ADJ_NOUN": 1.0},
    "přídavné jméno": {"ADJ_NOUN": 1.0},
    "přivlastňovací zájmeno": {"POSS_NOUN": 1.0, "POSS_ADJ_NOUN": 1.0},
    "tříslovná spojení": {"DEM_ADJ_NOUN": 1.0, "POSS_ADJ_NOUN": 1.0},
}


def default_db_path() -> Path:
    here = Path(__file__).resolve()
    # src/czech_trainer/db.py -> <project>/data/czech.db
    candidates = [
        here.parents[2] / "data" / DATA_FILENAME,
        Path.cwd() / "data" / DATA_FILENAME,
        here.parent / DATA_FILENAME,
    ]
    for c in candidates:
        if c.exists():
            return c
    return candidates[0]


@dataclass
class _Loaded:
    lexeme: Lexeme
    # (gender, animacy) -> cell -> variants.  animacy may be None (wildcard).
    paradigms: dict[tuple[str | None, str | None], dict[Cell, tuple[str, ...]]]


class Lexicon:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        if not self.path.exists():
            raise FileNotFoundError(
                f"Lexicon database not found: {self.path}\n"
                "Build it first:  python3 scripts/build_wiktionary_db.py"
            )
        self._conn = sqlite3.connect(f"file:{self.path}?mode=ro", uri=True,
                                     check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._loaded: list[_Loaded] | None = None
        self._seen_nouns: set[int] = set()
        self._nouns_cache: dict[str, list[_Loaded]] = {}
        self._agreeing_cache: dict[tuple[str | None, ...], list[_Loaded]] = {}

    def preload(self) -> None:
        """Load paradigms and build the noun/agreeing pools (idempotent).

        Safe to call from a worker thread; the TUI calls this off the UI
        thread so the first session doesn't freeze the interface."""
        self._load()
        self._nouns("all")
        for kinds in ((None,), ("DEMONSTRATIVE",), ("POSSESSIVE",), ("PERSONAL",)):
            self._agreeing(kinds)

    # -- lifecycle ---------------------------------------------------------
    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "Lexicon":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # -- meta / stats --------------------------------------------------------
    def meta(self) -> dict[str, str]:
        rows = self._conn.execute("SELECT key, value FROM meta").fetchall()
        return {r["key"]: r["value"] for r in rows}

    def stats(self) -> dict[str, int | str]:
        out: dict[str, int | str] = {}
        for pos, n in self._conn.execute(
            "SELECT pos, COUNT(*) FROM lexemes GROUP BY pos"
        ):
            out[pos] = n
        out["forms"] = self._conn.execute(
            "SELECT COUNT(*) FROM forms"
        ).fetchone()[0]
        return out

    # -- loading -------------------------------------------------------------
    def _load(self) -> list[_Loaded]:
        if self._loaded is not None:
            return self._loaded
        lexemes = {
            r["id"]: Lexeme(
                lemma=r["lemma"],
                pos=r["pos"],
                gender=r["gender"],
                animacy=r["animacy"],
                kind=r["kind"],
                freq_rank=r["freq_rank"],
                freq_count=r["freq_count"],
            )
            # trainer lexemes only (verbs etc. stay in the DB for future use,
            # but aren't loaded into memory)
            for r in self._conn.execute(
                "SELECT * FROM lexemes WHERE pos IN ('N', 'ADJ', 'PRON')")
        }
        by_lex: dict[int, _Loaded] = {
            i: _Loaded(lexeme=lx, paradigms={}) for i, lx in lexemes.items()
        }
        # forms arrive ordered by variant priority (`ord`)
        for r in self._conn.execute(
            "SELECT f.* FROM forms f JOIN lexemes l ON l.id=f.lexeme_id "
            "WHERE l.pos IN ('N', 'ADJ', 'PRON') ORDER BY f.lexeme_id, f.ord"
        ):
            loaded = by_lex.get(r["lexeme_id"])
            if loaded is None:
                continue
            case = normalise_case(r["case"])
            if case is None or r["number"] not in NUMBERS:
                continue
            key = (r["gender"], r["animacy"])
            cell_map = loaded.paradigms.setdefault(key, {})
            cell = Cell(case, r["number"])
            cell_map[cell] = cell_map.get(cell, ()) + (r["form"],)
        self._loaded = list(by_lex.values())
        return self._loaded

    # -- component resolution --------------------------------------------------
    @staticmethod
    def _component_for(
        loaded: _Loaded, gender: str | None, animacy: str | None
    ) -> PhraseComponent | None:
        """Pick the paradigm sub-table agreeing with gender/animacy.

        Exact-animacy buckets merge before animacy-wildcard buckets, so an
        inanimate form stored in a wildcard bucket can never become the
        canonical variant of an animate paradigm (and vice versa)."""
        merged: dict[Cell, tuple[str, ...]] = {}
        matched = False

        def _specificity(item):
            (g, a), _cells = item
            if g == gender and a == animacy:
                return 0
            if g == gender and a is None:
                return 1
            if g is None:
                return 2
            return 3

        for (g, a), cells in sorted(loaded.paradigms.items(), key=_specificity):
            if g is not None and gender is not None and g != gender:
                continue
            if (
                a is not None
                and animacy is not None
                and gender == "MASC"
                and a != animacy
            ):
                continue
            matched = True
            for cell, variants in cells.items():
                existing = merged.get(cell, ())
                merged[cell] = existing + tuple(
                    v for v in variants if v not in existing
                )
        if not matched or not merged:
            return None
        return PhraseComponent(lexeme=loaded.lexeme, forms=merged)

    @staticmethod
    def _weight(rng_lex: Lexeme, bias: float = 0.5) -> float:
        """Sampling weight = corpus frequency ** bias.

        bias 0 = uniform, 0.5 = dampened (common words recur often but the
        tail still shows), 1 = proportional to frequency, negative = rare
        words deliberately favoured.
        """
        if rng_lex.freq_count and rng_lex.freq_count > 0:
            score = float(rng_lex.freq_count)
        elif rng_lex.freq_rank:
            score = 1000.0 / rng_lex.freq_rank
        else:
            score = 1.0
        return max(score ** bias, 1e-12)

    def _pick(
        self, rng: random.Random, pool: list[_Loaded], gender, animacy,
        bias: float = 0.5,
    ) -> PhraseComponent | None:
        usable: list[tuple[PhraseComponent, float, int]] = []
        for loaded in pool:
            comp = self._component_for(loaded, gender, animacy)
            if comp is not None:
                usable.append((comp, self._weight(comp.lexeme, bias), id(comp)))
        if not usable:
            return None
        return rng.choices(
            usable, weights=[w for _, w, _ in usable], k=1
        )[0][0]

    # -- pools ---------------------------------------------------------------
    @staticmethod
    def _gender_ok(lx: Lexeme, gender_filter: str) -> bool:
        if gender_filter == "all":
            return True
        if gender_filter == "FEM":
            return lx.gender == "FEM"
        if gender_filter == "NEUT":
            return lx.gender == "NEUT"
        if gender_filter == "MASC_ANIM":
            return lx.gender == "MASC" and lx.animacy == "ANIM"
        if gender_filter == "MASC_INAN":
            return lx.gender == "MASC" and lx.animacy == "INAN"
        return True

    def _nouns(self, gender_filter: str = "all") -> list[_Loaded]:
        if gender_filter in self._nouns_cache:
            return self._nouns_cache[gender_filter]
        out = []
        for loaded in self._load():
            lx = loaded.lexeme
            if lx.pos != "N" or lx.gender is None or not self._gender_ok(lx, gender_filter):
                continue
            comp = self._component_for(loaded, lx.gender, lx.animacy)
            if comp is None:
                continue
            # need a (mostly) complete paradigm so any ticked combo works
            if len(comp.forms) < 14:
                continue
            if len({v[0] for v in comp.forms.values()}) < 4:
                continue  # (near-)indeclinable: nothing to practise
            out.append(loaded)
        self._nouns_cache[gender_filter] = out
        return out

    def _agreeing(self, kinds: tuple[str | None, ...]) -> list[_Loaded]:
        if kinds not in self._agreeing_cache:
            self._agreeing_cache[kinds] = [
                loaded
                for loaded in self._load()
                if loaded.lexeme.pos in ("ADJ", "PRON")
                and loaded.lexeme.kind in kinds
            ]
        return self._agreeing_cache[kinds]

    def _personal_pronouns(self) -> list[_Loaded]:
        return self._agreeing(("PERSONAL",))

    # -- phrase generation -----------------------------------------------------
    def reset_seen(self) -> None:
        self._seen_nouns.clear()

    def random_phrase(
        self,
        cells: list[Cell],
        rng: random.Random | None = None,
        templates: dict[str, float] | None = None,
        freq_bias: float = 0.5,
        gender_filter: str = "all",
    ) -> Phrase:
        """Random phrase (in NOM SG) that can be declined into every cell.

        By default every template is a multi-word slovní spojení whose
        every word must be declined together (determiner/pronoun and/or
        adjective + noun) -- bare nouns and lone pronouns are only
        available when explicitly requested via ``templates``.
        """
        rng = rng or random.Random()
        templates = templates or DEFAULT_TEMPLATES
        required = list(dict.fromkeys([Cell("NOM", "SG"), *cells]))
        nouns = self._nouns(gender_filter)
        if not nouns:
            raise RuntimeError(
                f"No nouns match gender filter {gender_filter!r} "
                "with a complete paradigm."
            )
        adjectives = self._agreeing((None,))
        demonstratives = self._agreeing(("DEMONSTRATIVE",))
        possessives = self._agreeing(("POSSESSIVE",))
        personals = self._personal_pronouns()

        feasible: list[str] = []
        weights: list[float] = []
        pools = {
            "NOUN": [nouns],
            "ADJ_NOUN": [nouns, adjectives],
            "DEM_NOUN": [nouns, demonstratives],
            "DEM_ADJ_NOUN": [nouns, demonstratives, adjectives],
            "POSS_NOUN": [nouns, possessives],
            "POSS_ADJ_NOUN": [nouns, adjectives, possessives],
            "PRONOUN": [personals],
        }
        for name, w in templates.items():
            if w > 0 and all(pools.get(name, [])):
                feasible.append(name)
                weights.append(w)
        if not feasible:
            raise RuntimeError("No phrase templates are available in the lexicon.")

        for _attempt in range(300):
            template = rng.choices(feasible, weights=weights, k=1)[0]
            phrase = self._try_build(
                template, required, rng, nouns, adjectives,
                possessives, personals, demonstratives, freq_bias,
            )
            if phrase is not None:
                return phrase
        raise RuntimeError(
            "Could not build a phrase for the selected cells; "
            "try selecting fewer cells."
        )

    def _try_build(
        self, template, required, rng, nouns, adjectives, possessives,
        personals, demonstratives, freq_bias: float = 0.5,
    ) -> Phrase | None:
        nom_sg = Cell("NOM", "SG")
        if template == "PRONOUN":
            loaded = rng.choice(personals) if personals else None
            if loaded is None:
                return None
            # gendered sub-paradigms (on/ona/ono...): pick one that fits
            options = list(loaded.paradigms.items())
            rng.shuffle(options)
            for (g, a), _cells in options:
                comp = self._component_for(loaded, g, a)
                if comp is None:
                    continue
                # plural-only pronouns (my, vy, oni...) are given in NOM PL
                start = Cell("NOM", "SG") if nom_sg in comp.forms else Cell("NOM", "PL")
                needed = [c for c in required if c != nom_sg] + [start]
                if start in comp.forms and all(c in comp.forms for c in needed):
                    return Phrase((comp,), template)
            return None

        # noun-anchored templates: try a few nouns (avoid repeats in a session),
        # sampled with dampened-frequency weights like adjectives
        noun_weights = [self._weight(n.lexeme, freq_bias) for n in nouns]
        for _ in range(12):
            noun_loaded = rng.choices(nouns, weights=noun_weights, k=1)[0]
            if id(noun_loaded) in self._seen_nouns and rng.random() < 0.9:
                continue
            noun = self._component_for(
                noun_loaded,
                noun_loaded.lexeme.gender,
                noun_loaded.lexeme.animacy,
            )
            if noun is None or not all(c in noun.forms for c in required):
                continue
            gender, animacy = noun.lexeme.gender, noun.lexeme.animacy

            def agree(pool) -> PhraseComponent | None:
                for _i in range(10):
                    comp = self._pick(rng, pool, gender, animacy, freq_bias)
                    if comp is not None and all(
                        c in comp.forms for c in required
                    ):
                        return comp
                return None

            components: tuple[PhraseComponent, ...] | None = None
            if template == "NOUN":
                components = (noun,)
            elif template == "ADJ_NOUN":
                adj = agree(adjectives)
                if adj:
                    components = (adj, noun)
            elif template == "DEM_NOUN":
                dem = agree(demonstratives)
                if dem:
                    components = (dem, noun)
            elif template == "DEM_ADJ_NOUN":
                dem = agree(demonstratives)
                adj = agree(adjectives) if dem else None
                if dem and adj:
                    components = (dem, adj, noun)
            elif template == "POSS_NOUN":
                poss = agree(possessives)
                if poss:
                    components = (poss, noun)
            elif template == "POSS_ADJ_NOUN":
                poss = agree(possessives)
                adj = agree(adjectives) if poss else None
                if poss and adj:
                    components = (poss, adj, noun)
            if components:
                self._seen_nouns.add(id(noun_loaded))
                return Phrase(components, template)
        return None

    # -- lookup (CLI / tests) ----------------------------------------------------
    def paradigm(self, lemma: str, pos: str | None = None) -> list[PhraseComponent]:
        out: list[PhraseComponent] = []
        for loaded in self._load():
            lx = loaded.lexeme
            if lx.lemma != lemma:
                continue
            if pos is not None and lx.pos != pos:
                continue
            genders = set(loaded.paradigms) or {(None, None)}
            seen: set[tuple[tuple[str, ...], ...]] = set()
            for g, a in sorted(genders, key=lambda t: (t[0] or "", t[1] or "")):
                comp = self._component_for(loaded, g, a)
                if comp is None:
                    continue
                key = tuple(
                    (c, comp.forms.get(c, ()))
                    for c in (Cell(cs, n) for cs in CASES for n in NUMBERS)
                )
                if key in seen:
                    continue
                seen.add(key)
                out.append(comp)
        return out
