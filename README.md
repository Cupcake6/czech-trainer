# Czech declension trainer (TUI)

A terminal trainer for putting Czech **slovní spojení** (phrases) into
different **pády** (cases). You pick which cells of the
singular/plural × 7-case table to practise, the program gives you a random
phrase in nominativ singulár, you type each requested form, and it shows a
character-level diff against the correct answer.

No declension is generated algorithmically — every form comes from a real
morphological database (see *Data* below), only filtered down to a
learnable size and ranked by frequency.

## Run

```sh
pip install -e .                     # installs textual (the only dependency)
czech-trainer
# or without installing the package:
PYTHONPATH=src python3 -m czech_trainer
```

Options: `--seed N` (reproducible session), `--rounds N` (phrases per
session, default 5), `--db PATH`.

Handy non-TUI modes:

```sh
python3 -m czech_trainer --stats
python3 -m czech_trainer --show dům
python3 -m czech_trainer --demo 10 --cells GEN:SG,DAT:PL,LOC:SG
```

## How a session works

1. **Menu (two panels, `Tab` or ←/→ at the edges switches)** — left panel: Začít cvičení /
   Uložit preset… / Presety… / Ukončit buttons (↑/↓ + Enter). Right
   panel (wider, scrollable):
   every setting fully expanded as a block at its natural height — the
   7×2 pád table (Nominativ…Instrumentál × singulár/plurál), Slova,
   Spojení, Cvičení, Presety. In the right panel ↑/↓ first move a big
   selection between whole entries (the panel scrolls to follow);
   Enter focuses the entry (↑/↓ between its settings, ←/→ adjust,
   Space toggles table cells); Enter again unfocuses. Picked values
   (bias, gender, weights, rounds, ticked cells, selected preset) are
   shown in bright peach so they scan quickly. Every setting appears
   exactly once.
2. **Phrase** — a whole slovní spojení in nominativ singulár, never a bare
   noun: e.g. `ta červená kniha`, `ten vysoký chlapec`, `moji kamarádi`.
   Every word must be declined together. The noun's gender/animacy is
   shown as a hint. Which additions (přídavné jméno, ukazovací zájmeno,
   přivlastňovací zájmeno) appear, and how often, is controlled by the
   Spojení weights in Settings (see below).

## Settings & presets

The right panel entries are:

- **Pády a čísla** — the cell table itself.
- **Slova** — dataset (MorfFlex vs. Wiktionář/UniMorph, see Data below),
  frequency bias (`0` = uniform sampling, `0.5` = √frequency
  default, `1` = proportional, *negative* = deliberately rare words) and
  the noun's gender (vše / maskulinum animováno / maskulinum neanimováno /
  femininum / neutrum).
- **Spojení** — per-addition weights for přídavné jméno / ukazovací
  zájmeno / přivlastňovací zájmeno (`0` = never use that addition, higher
  = more frequent; templates are weighted by the product of the weights
  of the additions they contain).
- **Cvičení** — phrases per session.

Presets are managed on their own screen (left panel → Presety…): Enter
loads, `s` saves under a new unique name, `r` renames, `d` deletes
(confirm screen with **Ne** pre-selected).

Settings are in-memory only until you explicitly save a preset — there is
no autosave. Presets are TOML files in
`$XDG_CONFIG_HOME/czech-trainer/presets/` (`~/.config/...` by default) and
can be edited in a text editor.

Every time you check your answers, a row is appended (and fsynced) to
`history.tsv` in that same presets directory — no need to finish the
session. It is plain tab-separated text, one row per graded cell, easy to
parse programmatically from any script (`csv` module with `delimiter="\t"`):

```
# czech-trainer history v1 (tab-separated)
timestamp	template	asked	case	number	user	correct	ok	accepted
2026-12-11T08:56:26+02:00	ADJ_NOUN	mezinárodní moc	GEN	SG	wrong	mezinárodní moci	0	mezinárodní moci
```

(`accepted` lists every accepted variant, `|`-separated.) From the CLI:

```sh
czech-trainer --list-presets
czech-trainer --preset "můj preset"     # loads it and starts training immediately
```
3. **Typing & checking (in place)** — one input field per ticked cell,
   inside a single centered panel. `↑`/`↓` move between fields (as do
   `Tab`/`Enter`); `←`/`→` only move the caret within a field and never
   hop to another field. `Enter` on the last field
   checks the answers *in place*: the layout (prompt, labels, positions)
   stays exactly the same, only each field is replaced by its diff
   (wrong/missing characters underlined). Diacritics matter;
   letter case and extra spaces don't. `q` on an empty field (or `F2`)
   quits back to the menu; `Esc` is not used anywhere.
4. **Next / summary** — after checking, `Enter` loads the next phrase into
   the same screen; `q`/`F2` = menu. After the last phrase there's a
   summary with a per-case breakdown.

The UI uses Textual's built-in Catppuccin Mocha theme plus explicit CSS
(very dark `#1e1e2e` base, colours only where they mean something:
selection, focus, correct/wrong) and assumes a truecolor Nerd-Font
terminal.

## Layout (modular)

| module | responsibility |
|---|---|
| `src/czech_trainer/model.py` | domain types (`Cell`, `Phrase`, …), answer checking, char diff. Pure, no I/O. |
| `src/czech_trainer/db.py` | data engine: loads the SQLite lexicon, resolves agreeing paradigms (gender/animacy), generates random phrases for a requested set of cells. |
| `src/czech_trainer/tui.py` | Textual UI only: menu table, practice screen, settings groups, preset management. (Textual/Rich emits proper truecolor escapes; the earlier curses version redefined terminal palette slots, which many terminals render with wrong colours.) |
| `src/czech_trainer/settings.py` | `Settings` dataclass (bias/gender/weights/cells/rounds), effective-template computation, TOML preset load/save/rename/delete in the XDG config dir. |
| `src/czech_trainer/history.py` | append-only TSV practice log (`history.tsv` next to the presets), written at every answer check. |
| `src/czech_trainer/__main__.py` | CLI wiring (+ `--show`/`--stats`/`--demo`/`--preset`/`--list-presets`/`--dataset`). |
| `scripts/build_db.py` | one-off builder: downloads the sources, filters, ranks by frequency, writes `data/czech.db` (MorfFlex). |
| `scripts/build_wiktionary_db.py` | builder for the second dataset, `data/wiktionary.db` (kaikki/Wiktextract Wiktionary). |

## Data

- **Noun/adjective forms:** [UniMorph `ces`](https://github.com/unimorph/ces)
  (`ces.xz`), the MorfFlex CZ 2.0 morphological dictionary converted to the
  UniMorph schema (MorfFlex: ÚFAL, Charles University; CC BY-NC-SA 4.0).
  The builder keeps complete paradigms (all 7 cases × both numbers), drops
  proper names/indeclinables/extremely rare lemmas, and ranks the rest by
  frequency.
- **Pronoun forms:** that conversion contains no pronouns, so these come
  from the Czech declension tables of English Wiktionary (CC BY-SA),
  parsed from the rendered tables: personal (já, ty, on, …), possessive
  (můj, tvůj, svůj, náš, váš, její, + indeclinable jeho/jejich) and
  demonstrative/relative (ten, tento, který, …) pronouns. Wiktionary's
  adjective-type tables omit the vocative row because it equals the
  nominative; it is filled from the same table's nominative row.
- **Codification corrections (vs. MorfFlex):** MorfFlex sometimes assigns
  a paradigm that contradicts Internetová jazyková příručka — e.g. *expert*
  (MorfFlex: `expertové`; IJP/Wiktionary: `experti`, with the `-u` variant
  beside `expertovi` in Dat/Lok SG) — and it lists only one of the
  two codified DAT/LOC SG endings for masculine animate nouns (`-ovi` for
  vzor *pán*, `-i` for vzory *muž/soudce*). The builder therefore (a) applies
  the explicit *expert* correction from IJP, and (b) adds the other
  IJP-sanctioned variant (`-u` beside `-ovi`, resp. `-ovi` beside `-i`,
  stems cross-checked against GEN SG; vzor *předseda* excluded — only
  `-ovi`). Both are accepted when typing; the MorfFlex form stays canonical.
  The phantom lemma *dom* (a masc.-animate paradigm absent from IJP whose
  score was inflated by the homographs *doma/domů/domy*) is excluded, and
  the real *dóm* (masc. inanimate) is force-included instead.
- **Frequency:** wordform counts from the
  [FrequencyWords](https://github.com/hermitdave/FrequencyWords) Czech
  list (Wikipedia + OpenSubtitles). A lemma's score is the sum of its
  forms' counts; the shipped MorfFlex lexicon keeps the 3 000 most
  frequent nouns and 1 500 most frequent adjectives (complete paradigms
  only) plus all 34 pronouns, so you practise declension *patterns*, not
  curiosities. Common words are sampled more often (weight ∝ √frequency).
  Verbs (top 2 500) and adverbs (top 800) are retained in `extra_forms`
  for future use, as is every row of the Wiktionary source — nothing is
  deleted wholesale.

## Datasets (swappable)

Two datasets ship side by side in `data/` and are swappable in the
**Slova** settings entry (and via `--dataset`, or the `dataset = …` line
in a preset):

- **MorfFlex** (`czech.db`, default) — the large MorfFlex conversion
  above, with the codification corrections documented there. Also
  includes Common Czech variants MorfFlex records.
- **Wiktionář (kaikki)** (`wiktionary.db`) — paradigms from kaikki.org's
  machine-readable Czech dictionary (Wiktextract extraction of English
  Wiktionary, CC BY-SA): aimed at codified standard Czech only — short
  predicative variants and colloquial-tagged forms are filtered out of
  the trainer paradigms (raw rows remain in `extra_forms`). Every form
  carries the tags Wiktionary itself assigns (case/number/gender/
  animacy); noun gender/animacy comes from its `{{cs-noun}}` templates.
  Regular adjective syncretisms collapsed by the extraction are restored
  from the lemma's own rows, and DAT/LOC SG `-u/-ovi` doublets are added
  per IJP, as in the MorfFlex builder. Pronouns are the same Wiktionary
  tables as above.

Rebuild with:

```sh
python3 scripts/build_db.py            # MorfFlex, downloads ~145 MB into data/_cache/
python3 scripts/build_wiktionary_db.py # Wiktionář (kaikki dump, ~246 MB into data/_cache/)
```

## Tests

```sh
python3 -m unittest discover -s tests -v   # stdlib only; DB tests are
                                           # skipped if data/czech.db absent
```
