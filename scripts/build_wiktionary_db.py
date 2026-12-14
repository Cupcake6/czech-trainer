#!/usr/bin/env python3
"""Build data/wiktionary.db: the second dataset, beside MorfFlex.

Source: kaikki.org's machine-readable Czech dictionary (Wiktextract
extraction of English Wiktionary, CC BY-SA) — every form carries the
tags Wiktionary itself assigns (case, number, gender, animacy), so
nothing needs to be inferred from endings.  This is the codification-
first dataset: Wiktionary's Czech templates follow the standard vzory,
and forms tagged colloquial/dialectal are kept out of the trainer
paradigms (but retained in ``extra_forms``).

Nothing from the source is deleted: every form of every entry is stored
verbatim in ``extra_forms`` (tag = Wiktextract tags), including verbs
and paradigms the trainer doesn't use (yet).  The trainer-ready
``forms`` paradigms are selected from the tagged forms: nouns need a
complete 14-cell paradigm and a gender handed by the source
({{cs-noun}} head template or unanimous form tags); adjectives need
complete per-gender paradigms.  Regular, exceptionless Czech
syncretisms are restored from the lemma's own attested forms where the
extraction omits them (adjective/pronoun VOC := NOM, masc. ACC PL :=
GEN PL (anim.) / NOM PL (inan.), fem. INS SG := ACC SG, masc.↔neut.
singular obliques, genderless plural obliques as wildcard buckets),
and DAT/LOC SG -u/-ovi doublets are added per IJP exactly as in the
MorfFlex builder.  Short predicative adjective variants are dropped
from attributive paradigms.  Pronouns come from the same kaikki forms,
supplemented from the rendered Wiktionary tables (build_db) only for
lemmas kaikki lacks.
"""
from __future__ import annotations

import json
import sqlite3
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_db as B  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "wiktionary.db"
SOURCE_URL = "https://kaikki.org/dictionary/Czech/kaikki.org-dictionary-Czech.jsonl"

CASE_TAGS = {
    "nominative": "NOM", "genitive": "GEN", "dative": "DAT",
    "accusative": "ACC", "vocative": "VOC", "locative": "LOC",
    "instrumental": "INS",
}
GENDER_TAGS = {"masculine": "MASC", "feminine": "FEM", "neuter": "NEUT"}
BAD_TAGS = {"colloquial", "dialectal", "vulgar", "obsolete", "table-tags", "inflection-template"}


def _case_of(tags):
    for t in tags:
        if t in CASE_TAGS:
            return CASE_TAGS[t]
    return None


def _gender_of(tags):
    for t in tags:
        if t in GENDER_TAGS:
            return GENDER_TAGS[t]
    return None


def _animacy_of(tags):
    if "animate" in tags:
        return "ANIM"
    if "inanimate" in tags:
        return "INAN"
    return None


def _head_gender(entry):
    """(gender, animacy) from the {{cs-noun}} head template, if present."""
    for ht in entry.get("head_templates") or []:
        if ht.get("name") != "cs-noun":
            continue
        args = ht.get("args") or {}
        code = str(args.get("1", "")).strip()
        return {
            "m-an": ("MASC", "ANIM"), "m-in": ("MASC", "INAN"), "m": ("MASC", None),
            "f": ("FEM", None), "n": ("NEUT", None),
        }.get(code)
    return None


def main() -> int:
    B.CACHE.mkdir(parents=True, exist_ok=True)
    src = B.download(SOURCE_URL, B.CACHE / "kaikki-czech.jsonl")
    freq = B.load_frequency(B.download(B.FREQ_URL, B.CACHE / "cs_full.txt"))

    # ---- pass over the dump: group forms by (word, pos) -------------------
    groups: dict[tuple[str, str], dict] = {}
    n_entries = 0
    with open(src, encoding="utf-8") as f:
        for line in f:
            try:
                e = json.loads(line)
            except Exception:
                continue
            if e.get("lang_code") != "cs":
                continue
            word, pos = e.get("word"), e.get("pos")
            if not word or not pos:
                continue
            pos = {"noun": "N", "adj": "ADJ", "pron": "PRON", "verb": "V", "adv": "ADV"}.get(pos, pos)
            n_entries += 1
            # split noun homonyms by the gender the entry itself declares
            # (e.g. druh: one m-an entry + one m-in entry) — never merge them
            head_key = _head_gender(e) if pos == "N" else None
            g = groups.setdefault((word, pos, head_key), {"forms": []})
            for form in e.get("forms") or []:
                text = form.get("form", "")
                tags = form.get("tags") or []
                if text:
                    g["forms"].append((text, tags))
    B.log(f"kaikki entries (cs): {n_entries}; word/pos groups: {len(groups)}")

    # ---- lexemes + frequency ranks (per pos) -------------------------------
    scores: Counter[tuple[str, str]] = Counter()
    for (word, pos, _hk), g in groups.items():
        seen = set()
        for text, _tags in g["forms"]:
            if text not in seen:
                seen.add(text)
                scores[(word, pos)] += freq.get(text, 0)
    ranks: dict[tuple[str, str], int] = {}
    for pos in {k[1] for k in groups}:
        ranked = sorted(((s, w) for (w, p), s in scores.items() if p == pos), reverse=True)
        for i, (_s, w) in enumerate(ranked, start=1):
            ranks[(w, pos)] = i

    lexicon_rows: list[tuple] = []
    form_rows: list[tuple] = []
    extra_rows: list[tuple] = []
    idx_of: dict[tuple[str, str], int] = {}

    def lexeme_idx(word, pos, gender=None, animacy=None, kind=None, head_key=None):
        key = (word, pos, head_key)
        if key not in idx_of:
            idx_of[key] = len(lexicon_rows) + 1
            lexicon_rows.append((word, pos, gender, animacy, kind,
                                 ranks.get((word, pos)), scores.get((word, pos), 0)))
        return idx_of[key]

    for (word, pos, hk) in groups:
        lexeme_idx(word, pos, hk[0] if hk else None, hk[1] if hk else None, head_key=hk)
    # extra_forms: every form of every entry, verbatim (nothing deleted)
    for (word, pos, hk), g in groups.items():
        idx = idx_of[(word, pos, hk)]
        seen = set()
        for text, tags in g["forms"]:
            tag = " ".join(tags)
            if (text, tag) not in seen:
                seen.add((text, tag))
                extra_rows.append((idx, text, tag))

    def _obcena_counterparts(std_form: str) -> set[str]:
        """Obecná-čeština counterparts of a standard form (same cell):
        adj. -ý->-ej, -ých->-ejch, -ého->-ejho, -ému->-ejmu, -ým->-ejma/-ejm,
        -é->-ý (masc. inan. NOM PL); noun INS PL -ami->-ama."""
        out = set()
        for suf, rep in (("ých", "ejch"), ("ého", "ejho"), ("ému", "ejmu"),
                         ("ým", "ejma"), ("ý", "ej"), ("é", "ý")):
            if std_form.endswith(suf):
                out.add(std_form[: -len(suf)] + rep)
        if std_form.endswith("ým"):
            out.add(std_form[:-2] + "ejm")
        if std_form.endswith("ami"):
            out.add(std_form[:-2] + "ama")
        if std_form.endswith("mi"):
            out.add(std_form[:-1] + "a")  # INS PL obecná: všemi->všema, mužskými->mužskýma
        return out

    def paradigm_buckets(forms_list):
        """Tagged forms -> {(gender, animacy, case, number): [forms]}.

        Forms carrying a register tag (colloquial/dialectal/…) or template
        junk tags are excluded from trainer paradigms (kept in extra).
        Forms without a number tag are assigned by elimination within the
        paradigm (the other number's cell for that gender/animacy/case is
        already filled with a different form -> this one is the other)."""
        buckets: dict[tuple, list[str]] = defaultdict(list)
        numberless = []
        for text, tags in forms_list:
            if set(tags) & BAD_TAGS or not text.isalpha():
                continue
            case = _case_of(tags)
            if not case:
                continue
            gender = _gender_of(tags)
            animacy = _animacy_of(tags)
            if "singular" in tags:
                num = "SG"
            elif "plural" in tags:
                num = "PL"
            else:
                numberless.append((text, gender, animacy, case))
                continue
            bucket = buckets.setdefault((gender, animacy, case, num), [])
            if text not in bucket and len(bucket) < 4:
                bucket.append(text)
        for text, gender, animacy, case in numberless:
            # Wiktextract sometimes drops the number tag (e.g. fem. NOM PL
            # dobré, masc.-inan. NOM PL dobré).  Assign by elimination
            # against all compatible numbered cells (any gender/animacy
            # bucket that could merge with this one).  An inanimate-tagged
            # form with no gender belongs to the masculine paradigm.
            eff_gender = gender or ("MASC" if animacy else None)

            def _existing(num):
                out = []
                for (g, a, c, n), vs in buckets.items():
                    if c == case and n == num and (g is None or eff_gender is None or g == eff_gender) \
                            and (a is None or animacy is None or a == animacy):
                        out += vs
                return out

            sg, pl = _existing("SG"), _existing("PL")
            if sg and text not in sg:
                num = "PL"
            elif pl and text not in pl:
                num = "SG"
            else:
                num = "SG"
            bucket = buckets.setdefault((gender, animacy, case, num), [])
            if text not in bucket and len(bucket) < 4:
                bucket.append(text)
        # drop obecná-čeština variants when the standard counterpart is in
        # the same bucket (raw rows stay in extra_forms)
        for key, variants in list(buckets.items()):
            if len(variants) >= 2:
                keep = [v for v in variants
                        if not any(v in _obcena_counterparts(u) for u in variants if u != v)]
                if keep:
                    buckets[key] = keep
        return buckets

    def buckets_to_cells(buckets):
        cells: dict[tuple[str, str], list[str]] = defaultdict(list)
        for (_g, _a, case, num), vs in buckets.items():
            for v in vs:
                if v not in cells[(case, num)]:
                    cells[(case, num)].append(v)
        return dict(cells)

    # ---- trainer paradigms: nouns (per-entry, never merged across homonyms)
    noun_paradigms: dict[tuple, dict[tuple, list[str]]] = {}
    noun_meta: dict[tuple, tuple[str, str | None]] = {}
    # "kámo" is the vocative of kámoš (slang "buddy") promoted by Wiktionary
    # to a lemma with a generated paradigm (káma...); IJP lists only kámoš
    # (m. živ., slang.), so kámo is excluded from trainer paradigms.
    TRAINER_EXCLUDE_NOUNS = {"kámo"}
    for (word, pos, hk), g in sorted(groups.items(), key=lambda kv: (kv[0][0], kv[0][1], str(kv[0][2]))):
        if pos != "N" or not word[:1].islower() or not word.isalpha() or word in TRAINER_EXCLUDE_NOUNS:
            continue
        cells = buckets_to_cells(paradigm_buckets(g["forms"]))
        if len(cells) != 14 or len({v[0] for v in cells.values()}) < 4:
            continue
        gender_anim = hk
        # Wiktionary template errors (verified against IJP / the paradigm
        # forms themselves): flamendr and mandelík are declared "f" in their
        # cs-noun templates but are masculine animate (flamendra, flamendrovi;
        # IJP: flamendr m. živ., NOM PL flamendři).
        if word in ("flamendr", "mandelík"):
            gender_anim = ("MASC", "ANIM")
        if gender_anim is None:
            # fallback: unanimous gender across *case-tagged* forms of this
            # entry only (a bare [feminine] female-equivalent row must not
            # count — that is exactly how "druh" got misread as feminine)
            genders = set()
            anims = set()
            for text, tags in g["forms"]:
                if set(tags) & BAD_TAGS or not _case_of(tags):
                    continue
                gg = _gender_of(tags)
                if gg:
                    genders.add(gg)
                aa = _animacy_of(tags)
                if aa:
                    anims.add(aa)
            if len(genders) == 1:
                gender_anim = (next(iter(genders)),
                               next(iter(anims)) if len(anims) == 1 else None)
        if gender_anim is None:
            continue
        # Wiktextract artifact: bogus dat/loc poddůstojnicovi (fem. dat. sg
        # is poddůstojnici) — never hand it to the trainer.
        if word == "poddůstojnice":
            for _c in ("DAT", "LOC"):
                _k = (_c, "SG")
                if _k in cells:
                    cells[_k] = [v for v in cells[_k] if v != "poddůstojnicovi"]
        gender, animacy = gender_anim
        noun_meta[(word, hk)] = (gender, animacy)
        noun_paradigms[(word, "N", hk)] = {
            (gender, animacy, case, num): list(vs[:4])
            for (case, num), vs in cells.items()
        }
    # IJP DAT/LOC SG doublets, per paradigm (stem from its GEN SG form);
    # masc.-animate only — the rule must never touch fem./neut. paradigms
    n_var = 0
    for (lemma, _pos, _hk), forms in noun_paradigms.items():
        gender, animacy = noun_meta[(lemma, _hk)]
        if gender != "MASC" or animacy != "ANIM":
            continue
        gen_forms = forms.get((gender, animacy, "GEN", "SG")) or []
        if not gen_forms:
            continue
        for case in ("DAT", "LOC"):
            key = (gender, animacy, case, "SG")
            if key in forms:
                variant = B.dat_loc_variant(lemma, gen_forms[0], forms[key][0])
                if variant and variant not in forms[key]:
                    forms[key].append(variant)
                    n_var += 1
    B.log(f"added {n_var} DAT/LOC SG variants (IJP)")
    n_trainer = 0
    for (lemma, pos, hk), forms in sorted(noun_paradigms.items()):
        gender, animacy = noun_meta[(lemma, hk)]
        idx = lexeme_idx(lemma, pos, gender, animacy, head_key=hk)
        lexicon_rows[idx - 1] = (lemma, pos, gender, animacy, None,
                                 ranks.get((lemma, pos)), scores.get((lemma, pos), 0))
        for (g, a, case, num), variants in sorted(forms.items(), key=lambda kv: tuple(x or "" for x in kv[0])):
            for o, v in enumerate(variants):
                form_rows.append((idx, case, num, g, a, v, o))
        n_trainer += 1
    B.log(f"trainer nouns: {n_trainer}")

    # ---- trainer paradigms: adjectives ---------------------------------------
    def fill_adj_syncretisms(forms: dict) -> None:
        def forms_of(gender, case, num):
            out = []
            for (gg, _a, c, n), vs in forms.items():
                if gg == gender and c == case and n == num:
                    for v in vs:
                        if v not in out:
                            out.append(v)
            return out

        # VOC := NOM (exceptionless for attributive adjectives)
        for (g, a, case, num), vs in list(forms.items()):
            if case == "NOM" and (g, a, "VOC", num) not in forms:
                forms[(g, a, "VOC", num)] = list(vs)
        # ACC PL masc.: anim := GEN PL, inan := NOM PL (inanimate)/ACC PL forms
        for a in ("ANIM", "INAN"):
            if not forms_of("MASC", "ACC", "PL") or (a == "ANIM" and
                   not any(k[0] == "MASC" and k[1] == "ANIM" and k[2] == "ACC" for k in forms)):
                src_case = "GEN" if a == "ANIM" else "NOM"
                pool = forms_of("MASC", src_case, "PL")
                if pool and (a, ) and not any(k[0] == "MASC" and k[1] == a and k[2] == "ACC" and k[3] == "PL" for k in forms):
                    forms[("MASC", a, "ACC", "PL")] = list(pool)
        # plural obliques gender-invariant; masc.<->neut. SG obliques; fem INS SG == ACC SG
        for case in ("GEN", "DAT", "LOC", "INS"):
            pool = forms_of("MASC", case, "PL") or forms_of("FEM", case, "PL") \
                or forms_of("NEUT", case, "PL") or forms_of(None, case, "PL")
            for g in ("MASC", "FEM", "NEUT"):
                if pool and not forms_of(g, case, "PL"):
                    forms[(g, None, case, "PL")] = list(pool)
        for case in ("GEN", "DAT", "LOC", "INS"):
            for src_g, dst_g in (("MASC", "NEUT"), ("NEUT", "MASC")):
                pool = forms_of(src_g, case, "SG")
                if pool and not forms_of(dst_g, case, "SG"):
                    forms[(dst_g, None, case, "SG")] = list(pool)
        if not forms_of("FEM", "INS", "SG") and forms_of("FEM", "ACC", "SG"):
            forms[("FEM", None, "INS", "SG")] = list(forms_of("FEM", "ACC", "SG"))

    n_adj = 0
    for (word, pos, _hk), gdata in sorted(groups.items(), key=lambda kv: (kv[0][0], kv[0][1], str(kv[0][2]))):
        if pos != "ADJ" or not word[:1].islower() or not word.isalpha():
            continue
        if word == "kafrový":
            continue  # kaikki hands its fem. obliques as obecná "kafrovej" — not trusted for training
        forms = paradigm_buckets(gdata["forms"])
        fill_adj_syncretisms(forms)
        complete = True
        for g in ("MASC", "FEM", "NEUT"):
            got = {(c, n) for (gg, _a, c, n) in forms if gg == g or gg is None}
            if len(got) != 14:
                complete = False
        if not complete:
            continue
        B.drop_short_variants({(word, "ADJ"): forms})
        idx = lexeme_idx(word, "ADJ")
        n_adj += 1
        per_cell: Counter = Counter()
        for (g, a, case, num), variants in sorted(forms.items(), key=lambda kv: tuple(x or "" for x in kv[0])):
            for v in variants:
                form_rows.append((idx, case, num, g, a, v, per_cell[(g, a, case, num)]))
                per_cell[(g, a, case, num)] += 1
    B.log(f"trainer adjectives: {n_adj}")

    # ---- pronouns -------------------------------------------------------------
    pron_forms: dict[str, dict] = {}
    for word, kind in B.PRONOUN_KINDS.items():
        if (word, "PRON", None) not in groups:
            continue
        buckets = paradigm_buckets(groups[(word, "PRON", None)]["forms"])
        if buckets:
            pron_forms[word] = buckets
    missing = [w for w in B.PRONOUN_KINDS if w not in pron_forms]
    if missing:
        B.log(f"pronouns missing in kaikki ({missing}); supplementing from rendered tables")
        html_forms = B.fetch_pronouns()
        for w in missing:
            if w in html_forms:
                pron_forms[w] = html_forms[w]
    for lemma, forms in pron_forms.items():
        kind = B.PRONOUN_KINDS[lemma]
        # VOC := NOM where the source omits it (adjective-type pronouns)
        for (g, a, case, num), vs in list(forms.items()):
            if case == "NOM" and (g, a, "VOC", num) not in forms:
                forms[(g, a, "VOC", num)] = list(vs)
        total = sum(freq.get(f, 0) for fs in forms.values() for f in fs)
        idx = lexeme_idx(lemma, "PRON", None, None, kind)
        lexicon_rows[idx - 1] = (lemma, "PRON", None, None, kind, None, total)
        per_cell: Counter = Counter()
        for (g, a, case, num), variants in sorted(forms.items(), key=lambda kv: tuple(x or "" for x in kv[0])):
            for v in variants:
                form_rows.append((idx, case, num, g, a, v, per_cell[(g, a, case, num)]))
                per_cell[(g, a, case, num)] += 1
    for lemma in B.INVARIANT_POSSESSIVES:
        forms = {(g, None, case, num): [lemma] for g in ("MASC", "NEUT")
                 for case in ("NOM", "GEN", "DAT", "ACC", "VOC", "LOC", "INS") for num in ("SG", "PL")}
        idx = lexeme_idx(lemma, "PRON", None, None, "POSSESSIVE")
        lexicon_rows[idx - 1] = (lemma, "PRON", None, None, "POSSESSIVE", None, freq.get(lemma, 0))
        for (g, a, case, num), variants in sorted(forms.items(), key=lambda kv: tuple(x or "" for x in kv[0])):
            for v in variants:
                form_rows.append((idx, case, num, g, a, v, 0))

    if OUT.exists():
        OUT.unlink()
    conn = sqlite3.connect(OUT)
    conn.executescript(B.SCHEMA)
    conn.executemany(
        "INSERT INTO lexemes(lemma,pos,gender,animacy,kind,freq_rank,freq_count)"
        " VALUES (?,?,?,?,?,?,?)", lexicon_rows)
    conn.executemany(
        'INSERT INTO forms(lexeme_id,"case",number,gender,animacy,form,ord)'
        " VALUES (?,?,?,?,?,?,?)", form_rows)
    conn.executemany("INSERT INTO extra_forms(lexeme_id,form,tag) VALUES (?,?,?)", extra_rows)
    n_by_pos = Counter(r[1] for r in lexicon_rows)
    meta = {
        "source_forms": "kaikki.org Czech dictionary (Wiktextract extraction of English Wiktionary, CC BY-SA), all entries/forms retained in extra_forms",
        "source_frequency": "hermitdave/FrequencyWords cs_full.txt (Wikipedia + OpenSubtitles wordform counts)",
        "source_pronouns": "kaikki forms (Wiktionary tables), supplemented from rendered Wiktionary tables where kaikki lacks a lemma; jeho/jejich indeclinable",
        "lexemes_nouns": str(n_by_pos.get("N", 0)),
        "lexemes_adjectives": str(n_by_pos.get("ADJ", 0)),
        "lexemes_verbs": str(sum(v for k, v in n_by_pos.items() if k.startswith("verb"))),
        "lexemes_pronouns": str(n_by_pos.get("PRON", 0)),
        "forms": str(len(form_rows)),
        "extra_forms": str(len(extra_rows)),
        "trainer_nouns": str(n_trainer),
        "trainer_adjectives": str(n_adj),
        "notes": "trainer paradigms selected from dataset-tagged forms only: colloquial/dialectal-tagged forms excluded, short predicative variants dropped, regular syncretisms restored from the lemma's own rows (adj VOC:=NOM, masc ACC PL, PL obliques, masc<->neut SG obliques, fem INS SG:=ACC SG), DAT/LOC SG -u/-ovi doublets per IJP; noun gender/animacy from {{cs-noun}} templates or unanimous form tags",
        "built_with": "scripts/build_wiktionary_db.py",
    }
    conn.executemany("INSERT INTO meta VALUES (?,?)", meta.items())
    conn.commit()
    conn.execute("VACUUM")
    conn.close()
    B.log(f"wrote {OUT} ({OUT.stat().st_size/1e6:.1f} MB): {dict(n_by_pos)}, "
          f"{len(form_rows)} paradigm forms + {len(extra_rows)} extra forms")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
