#!/usr/bin/env python3
"""Build data/czech.db from real morphological sources. One-off, not runtime.

Sources
-------
1. UniMorph `ces.xz` -- MorfFlex CZ 2.0 converted to UniMorph schema
   (nouns & adjectives only; CC BY-NC-SA 4.0).  ~121 MB compressed /
   2.7 GB uncompressed, streamed twice (score, then collect) -- never
   loaded whole.
2. hermitdave/FrequencyWords Czech wordform frequencies (Wikipedia +
   OpenSubtitles) -- used only to *rank* lemmas.
3. English Wiktionary Czech-section declension tables for pronouns
   (the MorfFlex conversion contains no pronouns at all).  Tables are
   parsed from the rendered HTML (`inflection-table`), restricted to the
   Czech (<h2 id="Czech">) section.  Wiktionary adjective-type tables
   omit the vocative row because it is identical to the nominative;
   it is filled from the same table's nominative row.  `jeho`/`jejich`
   are indeclinable (Wiktionary: "indeclinable"); they are entered as
   invariant forms for masculine/neuter possessors.

Keeps complete paradigms (7 cases x SG/PL) of the most frequent
nouns/adjectives plus all parseable pronouns.  Writes a small SQLite DB.
"""
from __future__ import annotations

import json
import lzma
import os
import re
import sqlite3
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / "data" / "_cache"
OUT = ROOT / "data" / "czech.db"

UNIMORPH_URL = "https://media.githubusercontent.com/media/unimorph/ces/master/ces.xz"
FREQ_URL = "https://raw.githubusercontent.com/hermitdave/FrequencyWords/master/content/2016/cs/cs_full.txt"
WIKI_API = "https://en.wiktionary.org/w/api.php"

UA = {"User-Agent": "czech-trainer-build/0.1 (educational; python urllib)"}

TOP_NOUNS = 3000
TOP_ADJECTIVES = 1500
# over-select before completeness filtering, then trim by frequency
POOL_NOUNS = 7000
POOL_ADJECTIVES = 3000
# Verbs/adverbs are retained (frequency-selected, like nouns/adjectives)
# for future features even though the trainer does not use them yet.
POOL_VERBS = 2500
POOL_ADVERBS = 800

CASES = {"NOM", "GEN", "DAT", "ACC", "VOC", "ESS", "INS"}  # ESS -> LOC later
SKIP_TOKENS = {"CMPR", "SPRL", "NEG", "DU"}
GENDERS = {"MASC", "FEM", "NEUT"}

# classication only (which slot a pronoun may fill) -- forms come from Wiktionary
PRONOUN_KINDS: dict[str, str] = {
    **{w: "PERSONAL" for w in
       ["já", "ty", "on", "ona", "ono", "my", "vy", "oni", "ony", "kdo", "co"]},
    **{w: "POSSESSIVE" for w in ["můj", "tvůj", "svůj", "náš", "váš", "její"]},
    **{w: "DEMONSTRATIVE" for w in
       ["ten", "tento", "tamten", "onen", "který", "jaký", "takový", "čí",
        "každý", "žádný", "některý", "všechen", "jiný", "sám", "samý"]},
}
INVARIANT_POSSESSIVES = ["jeho", "jejich"]  # indeclinable, masc/neut possessors

CASE_ROW_NAMES = {
    "nominative": "NOM", "genitive": "GEN", "dative": "DAT",
    "accusative": "ACC", "vocative": "VOC", "locative": "LOC",
    "instrumental": "INS",
}


def log(*a):
    print(*a, flush=True)


def download(url: str, dest: Path) -> Path:
    if dest.exists() and dest.stat().st_size > 0:
        log(f"cached: {dest}")
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    log(f"downloading {url} -> {dest}")
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req) as r, open(dest, "wb") as f:
        while chunk := r.read(1 << 20):
            f.write(chunk)
    return dest


def _merged_feats(parts: list[str]) -> str:
    # noun rows carry gender/animacy in a 4th column: N;NOM;SG \t MASC;INAN
    return ";".join(p for p in parts[2:] if p)


def iter_unimorph(path: Path):
    """Yield (lemma, form, ';'-joined feature tokens) streaming the .xz file."""
    xz = subprocess.run(["which", "xz"], capture_output=True, text=True).stdout.strip()
    if xz:
        proc = subprocess.Popen([xz, "-dc", "-T0", str(path)],
                                stdout=subprocess.PIPE, text=True, encoding="utf-8")
        assert proc.stdout
        for line in proc.stdout:
            parts = line.rstrip("\n").split("\t")
            if len(parts) >= 3:
                yield parts[0], parts[1], _merged_feats(parts)
        proc.wait()
    else:
        with lzma.open(path, "rt", encoding="utf-8") as f:
            for line in f:
                parts = line.rstrip("\n").split("\t")
                if len(parts) >= 3:
                    yield parts[0], parts[1], _merged_feats(parts)


def kept_row(pos_tokens: frozenset[str], toks: set[str]) -> bool:
    return (bool(toks & CASES) and bool(toks & {"SG", "PL"})
            and not (toks & SKIP_TOKENS) and bool(toks & GENDERS))


def load_frequency(path: Path) -> dict[str, int]:
    freq: dict[str, int] = {}
    with open(path, encoding="utf-8") as f:
        for line in f:
            parts = line.rsplit(None, 1)
            if len(parts) != 2:
                continue
            try:
                freq[parts[0].strip()] = int(parts[1])
            except ValueError:
                continue
    log(f"frequency list: {len(freq)} wordforms")
    return freq


def score_lemmas(xz_path: Path, freq: dict[str, int]) -> dict[tuple[str, str], int]:
    """Pass 1: summed wordform frequency per (lemma, POS)."""
    scores: Counter[tuple[str, str]] = Counter()
    t0 = time.time()
    n = 0
    for lemma, form, feats in iter_unimorph(xz_path):
        toks = feats.split(";")
        pos = toks[0]
        if pos in ("V", "V.PTCP"):
            key = (lemma, "V")  # verbs+participles share one lemma score
        elif pos == "ADV":
            key = (lemma, "ADV")
        elif pos in ("N", "ADJ") and kept_row(None, set(toks)):
            key = (lemma, pos)
        else:
            continue
        n += 1
        c = freq.get(form)
        if c:
            scores[key] += c
    log(f"pass 1: {n} kept rows in {time.time()-t0:.0f}s")
    return dict(scores)


# MorfLex contains a phantom masc.-animate paradigm "dom" (domové, doma...)
# that is not codified Czech (absent from IJP, which redirects to "dóm",
# masc. inanimate).  Its frequency score is inflated by homographs belonging
# to "dům"/adverbs (doma 57090, domů 95529 in the frequency list), which
# pushed it into the top-3000 selection ahead of the real "dóm".
EXCLUDE_LEMMAS: set[tuple[str, str]] = {("dom", "N"), ("pánbůh", "N"), ("správec", "N")}
# pánbůh: IJP "užívá se jen v jednotném čísle" (singulare tantum) — MorfFlex's
# complete paradigm invents a plural.  správec: no IJP entry; codified lemma
# is správce (also in the lexicon with the same plural správci).
# ...and force-include the real word its score shadowed:
FORCE_INCLUDE: set[tuple[str, str]] = {("dóm", "N")}


def select_lemmas(scores: dict[tuple[str, str], int]) -> set[tuple[str, str]]:
    chosen: set[tuple[str, str]] = set(FORCE_INCLUDE)
    for pos, top in (("N", POOL_NOUNS), ("ADJ", POOL_ADJECTIVES),
                     ("V", POOL_VERBS), ("ADV", POOL_ADVERBS)):
        ranked = sorted(
            ((s, lem) for (lem, p), s in scores.items() if p == pos and lem[:1].islower()
             and lem.isalpha() and (lem, p) not in EXCLUDE_LEMMAS),
            reverse=True,
        )
        for _s, lem in ranked[:top]:
            chosen.add((lem, pos))
        log(f"selected {pos}: {min(top, len(ranked))} of {len(ranked)} scored")
    return chosen


def collect_paradigms(xz_path: Path, chosen: set[tuple[str, str]]):
    """Pass 2: full paradigms for the chosen lemmas only.

    Returns {(lemma,pos): {(gender,animacy,case,number): [forms...]}} and
    per-lexeme (gender, animacy) for nouns.
    """
    paradigms: dict[tuple[str, str], dict[tuple, list[str]]] = {}
    noun_meta: dict[str, tuple[str, str | None]] = {}
    extra: dict[tuple[str, str], list[tuple[str, str]]] = {}
    t0 = time.time()
    n = 0
    for lemma, form, feats in iter_unimorph(xz_path):
        toks = feats.split(";")
        pos = toks[0]
        if pos in ("V", "V.PTCP") and (lemma, "V") in chosen:
            bucket = extra.setdefault((lemma, pos), [])
            if len(bucket) < 400:
                bucket.append((form, feats))
            continue
        if pos == "ADV" and (lemma, "ADV") in chosen:
            bucket = extra.setdefault((lemma, pos), [])
            if len(bucket) < 20:
                bucket.append((form, feats))
            continue
        if (lemma, pos) not in chosen:
            continue
        tokset = set(toks)
        if not kept_row(None, tokset):
            continue
        n += 1
        case = ("LOC" if "ESS" in tokset else
                next(c for c in CASES if c in tokset))
        number = "SG" if "SG" in tokset else "PL"
        gender = next(g for g in GENDERS if g in tokset)
        animacy = "ANIM" if "ANIM" in tokset else ("INAN" if "INAN" in tokset else None)
        if pos == "N":
            noun_meta[lemma] = (gender, animacy if gender == "MASC" else None)
        forms = paradigms.setdefault((lemma, pos), {})
        cell = (gender, animacy, case, number)
        bucket = forms.setdefault(cell, [])
        if form not in bucket and len(bucket) < 4:
            bucket.append(form)
    log(f"pass 2: {n} kept rows in {time.time()-t0:.0f}s")
    return paradigms, noun_meta, extra


def drop_short_masc_forms(paradigms: dict) -> int:
    """Drop short (predicative-only) adjective forms from attributive use.

    MorfFlex/UniMorph merges short and long adjective paradigms: the short
    masc. NOM SG (stár, mlád, bezmocen, ...) is tagged with *no* animacy,
    while long forms carry ANIM/INAN.  Short forms are predicative-only
    ("muž je stár") and ungrammatical attributively ("stár muž"), so where
    an ANIM/INAN counterpart exists for the same cell, the no-animacy
    bucket is dropped.  (69 lemmas affected; all have long counterparts.)
    """
    dropped = 0
    for (lemma, pos), forms in paradigms.items():
        if pos != "ADJ":
            continue
        for key in [k for k in forms if k[0] == "MASC" and k[1] is None]:
            g, _a, case, num = key
            if (g, "ANIM", case, num) in forms or (g, "INAN", case, num) in forms:
                dropped += len(forms.pop(key))
    return dropped


# Codification corrections where MorfFlex's paradigm assignment contradicts
# Internetová jazyková příručka (ÚJČ) -- each entry replaces MorfFlex's forms
# for the given cells (lemma -> (case, number) -> forms):
#   expert: IJP lists only "experti" in 1./5. p. mn. č. (SSČ: "vojenský
#   expert"; ASCS: "komise expertů") and "expertu" beside "expertovi" in
#   3./6. p. j. č.  MorfFlex has only "expertové"/"expertovi"; "expertové"
#   is not codified (0 occurrences in the frequency corpus vs. 604 for
#   "experti").  English Wiktionary's Czech table agrees with IJP exactly.
FORM_CORRECTIONS: dict[str, dict[tuple[str, str], list[str]]] = {
    "expert": {
        ("NOM", "PL"): ["experti"],
        ("VOC", "PL"): ["experti"],
        ("DAT", "SG"): ["expertovi", "expertu"],
        ("LOC", "SG"): ["expertovi", "expertu"],
    },
    # IJP lists both endings (MorfFlex only the first):
    "mistr": {("NOM", "PL"): ["mistři", "mistrové"], ("VOC", "PL"): ["mistři", "mistrové"]},
    "synek": {("NOM", "PL"): ["synci", "synkové"], ("VOC", "PL"): ["synci", "synkové"]},
    # IJP chapter on 1. p. mn. č.: jak -> jaci/jakové (doublet for -k animal names)
    "jak": {("NOM", "PL"): ["jaci", "jakové"], ("VOC", "PL"): ["jaci", "jakové"]},
    # IJP dóm: 6. p. j. č. "dómě, dómu" (MorfFlex only dómu)
    "dóm": {("LOC", "SG"): ["dómu", "dómě"]},
}


def dat_loc_variant(lemma: str, gen_sg: str, dat_sg: str) -> str | None:
    """Accepted DAT/LOC SG variant for masculine-animate nouns, per IJP's
    chapter "konkurence krátkých a dlouhých tvarů ve 3. (6.) p. j. č.":
    vzor „pán" has -u beside -ovi (doktoru/doktorovi), vzory „muž"/„soudce"
    have -ovi beside -i (mužovi/muži, soudcovi/soudci); vzor „předseda"
    (lemmas in -a) has only -ovi.  MorfFlex lists only one of each pair.
    The variant is *added* (canonical order unchanged); the stem is taken
    from the attested GEN SG form and cross-checked against DAT SG, so
    nothing is generated for irregular paradigms.
    """
    if dat_sg.endswith("ovi"):
        if lemma.endswith("a"):
            return None  # předseda pattern: -ovi only
        stem = gen_sg[:-1] if gen_sg.endswith("a") else None
        if stem and dat_sg[:-3] == stem:
            return stem + "u"
    elif dat_sg.endswith("i"):
        stem_dat = dat_sg[:-1]
        stem_gen = gen_sg[:-1] if gen_sg.endswith("e") else None
        if stem_gen is not None and stem_gen == stem_dat:
            return stem_dat + "ovi"
    return None


def add_dat_loc_variants(paradigms: dict, noun_meta: dict) -> int:
    """Append dat_loc_variant() forms to DAT/LOC SG of masc.-animate nouns."""
    added = 0
    for (lemma, pos), forms in paradigms.items():
        if pos != "N" or noun_meta.get(lemma, (None,))[0] != "MASC" \
                or noun_meta.get(lemma, (None, None))[1] != "ANIM":
            continue
        gen_forms = next((fs for (g, a, c, n), fs in forms.items()
                          if c == "GEN" and n == "SG"), None)
        if not gen_forms:
            continue
        for case in ("DAT", "LOC"):
            for key in [k for k in forms if k[2] == case and k[3] == "SG"]:
                variant = dat_loc_variant(lemma, gen_forms[0], forms[key][0])
                if variant and variant not in forms[key]:
                    forms[key].append(variant)
                    added += 1
    return added


_LENGTHEN = {"a": "á", "e": "é", "i": "í", "o": "ó", "u": "ú", "y": "ý"}


def _lengthen_stem(word: str) -> str | None:
    for i, ch in enumerate(word):
        if ch in _LENGTHEN:
            return word[:i] + _LENGTHEN[ch] + word[i + 1:]
    return None


def short_counterparts(long_form: str) -> set[str]:
    """Short (predicative) counterparts of a long adjective form:
    shortened ending (plní->plni, plné->plny, plná->plna, starou->staru),
    optionally with the stem vowel lengthened (starou->stáru, staré->stáry)."""
    out: set[str] = set()
    if long_form.endswith("ou"):
        bases = {long_form[:-2] + "u"}
    elif long_form.endswith("ý"):
        bases = {long_form[:-2]}
    elif long_form[-1:] in ("í", "é", "á"):
        bases = {long_form[:-1] + {"í": "i", "é": "y", "á": "a"}[long_form[-1]]}
    else:
        return out
    out |= bases
    for b in bases:
        lv = _lengthen_stem(b)
        if lv:
            out.add(lv)
    return out


def drop_short_variants(paradigms: dict) -> int:
    """Drop short-form variants from attributive adjective paradigms.

    Within a cell, a variant that is the short counterpart (see
    short_counterparts) of another variant in the same cell is a
    predicative-only short form and must not be taught/accepted
    attributively (plni, stáry, stáru, bezmocna, ...)."""
    dropped = 0
    for (lemma, pos), forms in paradigms.items():
        if pos != "ADJ":
            continue
        for key, variants in list(forms.items()):
            if len(variants) < 2:
                continue
            keep = [v for v in variants
                    if not any(v in short_counterparts(u) for u in variants if u != v)]
            dropped += len(variants) - len(keep)
            if keep:
                forms[key] = keep
    return dropped


def apply_form_corrections(paradigms: dict) -> None:
    for lemma, cells in FORM_CORRECTIONS.items():
        forms = paradigms.get((lemma, "N"))
        if not forms:
            continue
        for (case, num), new_forms in cells.items():
            for key in [k for k in forms if k[2] == case and k[3] == num]:
                forms[key] = list(new_forms)


def complete_noun(forms: dict, meta) -> bool:
    gender, _anim = meta
    cells = {(c[2], c[3]) for c in forms}
    if len(cells) != 14:
        return False
    distinct = {fs[0] for fs in forms.values() if fs}
    # >=4 keeps syncretic paradigms (e.g. feminine -e nouns have 6 distinct
    # forms over 14 cells) while dropping indeclinables (1 distinct form)
    return len(distinct) >= 4


def complete_adjective(forms: dict) -> bool:
    keys = [("MASC", "ANIM"), ("MASC", "INAN"), ("FEM", None), ("NEUT", None)]
    for g, a in keys:
        cells = {(c[2], c[3]) for c in forms if c[0] == g and (c[1] == a or a is None)}
        if len(cells) != 14:
            return False
    return True


# ------------------------------------------------------------------ Wiktionary
class _TableParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tables: list[dict] = []
        self.cur = None
        self.row = None
        self.cell = None
        self.in_caption = False
        self.in_navhead = False
        self.navbuf = ""
        self.pending_caption = ""
        self.sup = 0
        self.lang = ""

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        cls = attrs.get("class", "")
        if tag == "h2" and attrs.get("id"):
            self.lang = attrs["id"]
            return
        if tag == "div" and "NavHead" in cls:
            self.in_navhead, self.navbuf = True, ""
            return
        if tag == "table" and "inflection-table" in cls:
            self.cur = {"caption": self.pending_caption, "lang": self.lang, "rows": []}
            self.pending_caption = ""
            return
        if self.cur is None:
            return
        if tag == "caption":
            # a real <caption> is authoritative; drop any stale NavHead pending text
            self.cur["caption"] = ""
            self.in_caption = True
        elif tag == "tr":
            self.row = []
        elif tag in ("td", "th") and self.row is not None:
            self.cell = {"text": "", "colspan": int(attrs.get("colspan", 1)),
                         "rowspan": int(attrs.get("rowspan", 1))}
        elif tag == "sup":
            self.sup += 1
        elif tag == "br" and self.cell is not None:
            self.cell["text"] += " "

    def handle_endtag(self, tag):
        if tag == "div" and self.in_navhead:
            self.pending_caption = re.sub(r"\s+", " ", self.navbuf).strip()
            self.in_navhead = False
            return
        if self.cur is None:
            return
        if tag == "table":
            self.tables.append(self.cur)
            self.cur = None
        elif tag == "caption":
            self.in_caption = False
        elif tag == "sup":
            self.sup = max(0, self.sup - 1)
        elif tag in ("td", "th") and self.cell is not None:
            self.cell["text"] = re.sub(r"\s+", " ", self.cell["text"]).strip()
            self.row.append(self.cell)
            self.cell = None
        elif tag == "tr" and self.row is not None:
            if self.row:
                self.cur["rows"].append(self.row)
            self.row = None

    def handle_data(self, data):
        if self.in_navhead:
            self.navbuf += data
        elif self.in_caption and self.cur is not None:
            self.cur["caption"] += data
        elif self.cell is not None and self.sup == 0:
            self.cell["text"] += data


def _expand(rows):
    grid, carry = [], {}
    for r in rows:
        out, col, cells = [], 0, list(r)
        while cells or any(c >= col for c in carry):
            if col in carry:
                out.append(carry[col][0])
                col += 1
                continue
            if not cells:
                break
            c = cells.pop(0)
            for k in range(c["colspan"]):
                out.append(c["text"])
                if c["rowspan"] > 1:
                    carry[col + k] = [c["text"], c["rowspan"] - 1]
            col += c["colspan"]
        grid.append(out)
        for cc in list(carry):
            carry[cc][1] -= 1
            if carry[cc][1] <= 0:
                del carry[cc]
    return grid


def _clean_forms(text: str) -> list[str]:
    text = re.sub(r"\([^)]*\)", " ", text)
    out = []
    for piece in re.split(r"[,/]", text):
        piece = re.sub(r"\s*\d+$", "", piece.strip()).strip()
        if piece and piece not in ("—", "-", "–") and piece not in out:
            out.append(piece)
    return out[:4]


def parse_pronoun_table(lemma: str, grid: list[list[str]]):
    """Grid -> {(gender,animacy,case,number): [forms]} or None if unusable."""
    # locate the header block (rows before first case row)
    case_rows = [i for i, r in enumerate(grid)
                 if r and r[0].lower() in CASE_ROW_NAMES]
    if not case_rows:
        return None
    headers = grid[: case_rows[0]]
    header_flat = [c.lower() for r in headers for c in r]
    forms: dict[tuple, list[str]] = {}

    def put(gender, animacy, number, case, text):
        got = _clean_forms(text)
        if got:
            key = (gender, animacy, case, number)
            bucket = forms.setdefault(key, [])
            for f in got:
                if f not in bucket and len(bucket) < 4:
                    bucket.append(f)

    if any(g in header_flat for g in ("masculine", "feminine", "neuter")):
        # adjective-type table, split into singular/plural blocks
        number = None
        for row in grid:
            low = [c.lower() for c in row]
            if row and low[0] in ("singular", "plural") and \
                    all(c in ("singular", "plural", "") for c in low):
                number = "SG" if low[0] == "singular" else "PL"
                continue
            if not row or low[0] not in CASE_ROW_NAMES:
                continue
            case = CASE_ROW_NAMES[low[0]]
            if len(row) >= 5:      # masc animate, masc inanimate, fem, neut
                cols = [("MASC", "ANIM"), ("MASC", "INAN"), ("FEM", None), ("NEUT", None)]
            elif len(row) == 4:    # masc, fem, neut
                cols = [("MASC", None), ("FEM", None), ("NEUT", None)]
            else:
                return None
            for (g, a), text in zip(cols, row[1:]):
                put(g, a, number, case, text)
        # Wiktionary adjective tables omit vocative (== nominative, an
        # exceptionless syncretism for adjectives/pronouns used attributively)
        for (g, a, case, num), fs in list(forms.items()):
            if case == "NOM" and (g, a, "VOC", num) not in forms:
                forms[(g, a, "VOC", num)] = list(fs)
    elif any(n in header_flat for n in ("singular", "plural")):
        # personal-pronoun table: columns are number variants (stressed/clitic merged)
        col_numbers: list[str | None] = []
        for row in headers:
            low = [c.lower() for c in row]
            for i, c in enumerate(low):
                if c in ("singular", "plural"):
                    while len(col_numbers) <= i:
                        col_numbers.append(None)
                    col_numbers[i] = "SG" if c == "singular" else "PL"
        for row in grid:
            if not row or row[0].lower() not in CASE_ROW_NAMES:
                continue
            case = CASE_ROW_NAMES[row[0].lower()]
            for i, text in enumerate(row[1:], start=1):
                number = col_numbers[i] if i < len(col_numbers) else None
                if number:
                    put(None, None, number, case, text)
    else:
        return None
    return forms or None


def fetch_pronouns() -> dict[str, dict]:
    """lemma -> {(gender,animacy,case,number): [forms]} from English Wiktionary."""
    out: dict[str, dict] = {}
    for lemma in PRONOUN_KINDS:
        page = CACHE / "wiki" / f"{lemma}.json"
        html = None
        if page.exists():
            try:
                html = json.loads(page.read_text(encoding="utf-8")).get("parse", {}).get("text", "")
            except Exception:
                html = None
                page.unlink(missing_ok=True)
        if not html:
            page.parent.mkdir(parents=True, exist_ok=True)
            q = urllib.parse.urlencode({
                "action": "parse", "page": lemma, "prop": "text",
                "format": "json", "formatversion": "2",
            })
            for attempt in range(6):
                try:
                    req = urllib.request.Request(f"{WIKI_API}?{q}", headers=UA)
                    with urllib.request.urlopen(req, timeout=60) as r:
                        raw = r.read()
                    html = json.loads(raw.decode("utf-8")).get("parse", {}).get("text", "")
                    if html:
                        page.write_bytes(raw)
                        break
                except Exception as e:  # noqa: BLE001 - 429 etc: back off and retry
                    log(f"  pronoun {lemma}: attempt {attempt+1} failed ({e}); backing off")
                    time.sleep(5 * (attempt + 1) * (attempt + 1))
            time.sleep(0.5)
        if not html:
            log(f"  pronoun {lemma}: fetch failed, skipping")
            continue
        parser = _TableParser()
        parser.feed(html)
        best = None
        for table in parser.tables:
            if table["lang"] != "Czech":
                continue
            caption = re.sub(r"\s+", " ", table["caption"]).strip()
            m = re.search(r"Declension of (\S+)\b", caption)
            if not m or m.group(1) != lemma:
                continue
            forms = parse_pronoun_table(lemma, _expand(table["rows"]))
            if forms and (best is None or len(forms) > len(best)):
                best = forms
        if best:
            out[lemma] = best
            log(f"  pronoun {lemma}: {len(best)} cells")
        else:
            log(f"  pronoun {lemma}: NO usable Czech table found")
    return out


# ------------------------------------------------------------------ DB output
SCHEMA = """
CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE lexemes(
  id INTEGER PRIMARY KEY,
  lemma TEXT NOT NULL,
  pos TEXT NOT NULL,
  gender TEXT,
  animacy TEXT,
  kind TEXT,
  freq_rank INTEGER,
  freq_count INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX idx_lexemes_pos ON lexemes(pos);
CREATE TABLE forms(
  lexeme_id INTEGER NOT NULL REFERENCES lexemes(id),
  "case" TEXT NOT NULL,
  number TEXT NOT NULL,
  gender TEXT,
  animacy TEXT,
  form TEXT NOT NULL,
  ord INTEGER NOT NULL
);
CREATE INDEX idx_forms_lexeme ON forms(lexeme_id);
CREATE TABLE extra_forms(
  lexeme_id INTEGER NOT NULL REFERENCES lexemes(id),
  form TEXT NOT NULL,
  tag TEXT NOT NULL
);
CREATE INDEX idx_extra_lexeme ON extra_forms(lexeme_id);
"""


def main() -> int:
    CACHE.mkdir(parents=True, exist_ok=True)
    xz_path = download(UNIMORPH_URL, CACHE / "ces.xz")
    freq_path = download(FREQ_URL, CACHE / "cs_full.txt")
    freq = load_frequency(freq_path)

    scores = score_lemmas(xz_path, freq)
    chosen = select_lemmas(scores)
    paradigms, noun_meta, extra = collect_paradigms(xz_path, chosen)
    # selection only (by source-provided tags): short predicative masc.
    # NOM SG forms carry no animacy in the source; long forms do.
    apply_form_corrections(paradigms)
    n_short = drop_short_masc_forms(paradigms)
    log(f"dropped {n_short} short-form (predicative) masc. NOM SG variants")
    n_short2 = drop_short_variants(paradigms)
    log(f"dropped {n_short2} short-form variants in other cells")
    n_variants = add_dat_loc_variants(paradigms, noun_meta)
    log(f"corrections: expert/mistr/synek/jak/dóm per IJP; added {n_variants} DAT/LOC SG variants (IJP -u/-ovi, -i/-ovi)")

    # ranks within POS
    ranks: dict[tuple[str, str], int] = {}
    for pos in ("N", "ADJ", "V", "ADV"):
        ranked = sorted(((s, lem) for (lem, p), s in scores.items() if p == pos), reverse=True)
        for i, (_s, lem) in enumerate(ranked, start=1):
            ranks[(lem, pos)] = i

    lexicon_rows: list[tuple] = []   # (lemma,pos,gender,animacy,kind,rank,count)
    form_rows: list[tuple] = []      # (lexeme_index, case,number,gender,animacy,form,ord)
    dropped = Counter()

    def add_lexeme(forms: dict, lemma, pos, gender, animacy, kind):
        idx = len(lexicon_rows) + 1  # SQLite INTEGER PRIMARY KEY is 1-based, in insert order
        lexicon_rows.append((lemma, pos, gender, animacy, kind,
                             ranks.get((lemma, pos)), scores.get((lemma, pos), 0)))
        per_cell: Counter = Counter()
        for (g, a, case, num), variants in sorted(
            forms.items(), key=lambda kv: tuple(x or "" for x in kv[0])
        ):
            for v in variants:
                form_rows.append((idx, case, num, g, a, v, per_cell[(g, a, case, num)]))
                per_cell[(g, a, case, num)] += 1
        return idx

    kept: dict[str, list[tuple[str, dict, str | None, str | None]]] = {"N": [], "ADJ": []}
    for (lemma, pos), forms in paradigms.items():
        if pos == "N":
            if lemma not in noun_meta:
                dropped["noun-no-meta"] += 1
                continue
            if not complete_noun(forms, noun_meta[lemma]):
                dropped["noun-incomplete"] += 1
                continue
            gender, animacy = noun_meta[lemma]
            kept["N"].append((lemma, forms, gender, animacy))
        else:
            if not complete_adjective(forms):
                dropped["adj-incomplete"] += 1
                continue
            kept["ADJ"].append((lemma, forms, None, None))
    for pos, top in (("N", TOP_NOUNS), ("ADJ", TOP_ADJECTIVES)):
        pool = sorted(kept[pos], key=lambda t: scores.get((t[0], pos), 0), reverse=True)[:top]
        forced = [t for t in kept[pos] if (t[0], pos) in FORCE_INCLUDE and t not in pool]
        pool += forced  # force-included lemmas survive the frequency trim
        dropped[f"{pos}-trimmed"] = len(kept[pos]) - len(pool)
        for lemma, forms, gender, animacy in pool:
            add_lexeme(forms, lemma, pos, gender, animacy, None)

    # verbs/adverbs: retained for future features (not used by the trainer yet)
    extra_rows: list[tuple] = []
    _extra_idx: dict[tuple[str, str], int] = {}
    for (lemma, pos), rows_ in sorted(extra.items()):
        class_pos = "V" if pos in ("V", "V.PTCP") else "ADV"
        key = (lemma, class_pos)
        if key not in _extra_idx:
            _extra_idx[key] = add_lexeme({}, lemma, class_pos, None, None, None)
        idx = _extra_idx[key]
        seen: set[tuple[str, str]] = set()
        for form, tag in rows_:
            if (form, tag) not in seen:
                seen.add((form, tag))
                extra_rows.append((idx, form, tag))
    log(f"MorfFlex lexemes kept: {len(lexicon_rows)}  dropped: {dict(dropped)}; "
        f"extra verb/adverb rows: {len(extra_rows)}")

    log("fetching Wiktionary pronouns ...")
    pronouns = fetch_pronouns()
    for lemma, forms in pronouns.items():
        kind = PRONOUN_KINDS[lemma]
        # lemma frequency for weighting: sum over its attested forms
        total = sum(freq.get(f, 0) for fs in forms.values() for f in fs)
        scores[(lemma, "PRON")] = total
        add_lexeme(forms, lemma, "PRON", None, None, kind)
    for lemma in INVARIANT_POSSESSIVES:
        forms = {}
        for g in ("MASC", "NEUT"):
            for case in ("NOM", "GEN", "DAT", "ACC", "VOC", "LOC", "INS"):
                for num in ("SG", "PL"):
                    forms[(g, None, case, num)] = [lemma]
        scores[(lemma, "PRON")] = sum(freq.get(lemma, 0) for _ in forms)
        add_lexeme(forms, lemma, "PRON", None, None, "POSSESSIVE")
        log(f"  pronoun {lemma}: invariant (indeclinable)")

    if OUT.exists():
        OUT.unlink()
    conn = sqlite3.connect(OUT)
    conn.executescript(SCHEMA)
    conn.executemany(
        "INSERT INTO lexemes(lemma,pos,gender,animacy,kind,freq_rank,freq_count)"
        " VALUES (?,?,?,?,?,?,?)", lexicon_rows)
    conn.executemany(
        'INSERT INTO forms(lexeme_id,"case",number,gender,animacy,form,ord)'
        " VALUES (?,?,?,?,?,?,?)", form_rows)
    conn.executemany(
        "INSERT INTO extra_forms(lexeme_id,form,tag) VALUES (?,?,?)", extra_rows)
    n_by_pos = Counter(r[1] for r in lexicon_rows)
    meta = {
        "source_forms": "UniMorph ces.xz = MorfFlex CZ 2.0 conversion (CC BY-NC-SA 4.0), nouns/adjectives",
        "source_frequency": "hermitdave/FrequencyWords cs_full.txt (Wikipedia + OpenSubtitles wordform counts)",
        "source_pronouns": "English Wiktionary Czech declension tables (CC BY-SA); vocative filled from nominative row where the table omits it; jeho/jejich indeclinable",
        "lexemes_nouns": str(n_by_pos.get("N", 0)),
        "lexemes_adjectives": str(n_by_pos.get("ADJ", 0)),
        "lexemes_verbs": str(n_by_pos.get("V", 0)),
        "lexemes_adverbs": str(n_by_pos.get("ADV", 0)),
        "lexemes_pronouns": str(n_by_pos.get("PRON", 0)),
        "forms": str(len(form_rows)),
        "extra_forms": str(len(extra_rows)),
        "built_with": "scripts/build_db.py",
        "corrections": "expert/mistr/synek/jak/dóm per IJP; DAT/LOC SG -u/-ovi and -i/-ovi variants for masc. animate nouns per IJP; dom (phantom) + pánbůh (singulare tantum) + správec (non-codified doublet lemma) excluded, dóm force-included; short predicative adjective forms dropped for attributive paradigms",
    }
    conn.executemany("INSERT INTO meta VALUES (?,?)", meta.items())
    conn.commit()
    conn.execute("VACUUM")
    conn.close()
    log(f"wrote {OUT} ({OUT.stat().st_size/1e6:.1f} MB): {dict(n_by_pos)}, "
        f"{len(form_rows)} forms + {len(extra_rows)} extra forms")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
