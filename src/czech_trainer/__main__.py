"""Entry point: ``python -m czech_trainer`` (or the ``czech-trainer`` script)."""
from __future__ import annotations

import argparse
import random
import sys

from pathlib import Path

from .db import DATASETS, Lexicon, dataset_path, default_db_path
from .model import CASES, NUMBERS, Cell
from .settings import Settings, list_presets, load_preset, presets_dir


def _parse_cells(spec: str) -> list[Cell]:
    cells = []
    for part in spec.split(","):
        part = part.strip().upper()
        if not part:
            continue
        case, _, num = part.partition(":")
        if case not in CASES or num not in NUMBERS:
            raise SystemExit(f"Bad cell {part!r}; expected e.g. GEN:SG,DAT:PL")
        cells.append(Cell(case, num))
    return cells


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        prog="czech-trainer",
        description="TUI trainer for Czech declension (pády) of slovní spojení.",
    )
    p.add_argument("--db", default=str(default_db_path()), help="path to czech.db")
    p.add_argument("--seed", type=int, default=None, help="RNG seed (reproducible sessions)")
    p.add_argument("--rounds", type=int, default=5, help="phrases per session (default 5)")
    p.add_argument("--show", metavar="LEMMA", help="print the paradigm of a lemma and exit")
    p.add_argument("--stats", action="store_true", help="print lexicon statistics and exit")
    p.add_argument("--demo", type=int, metavar="N", default=0,
                   help="print N sample phrases with answers for the given cells and exit")
    p.add_argument("--cells", default="GEN:SG,DAT:SG,LOC:PL,INS:PL",
                   help="cells for --demo, e.g. GEN:SG,DAT:PL (comma separated)")
    p.add_argument("--preset", metavar="NAME",
                   help="load this settings preset and start training immediately")
    p.add_argument("--list-presets", action="store_true",
                   help="list saved presets and exit")
    p.add_argument("--presets-dir", default=None,
                   help="override the presets directory (default: $XDG_CONFIG_HOME/czech-trainer/presets)")
    p.add_argument("--dataset", default=None,
                   help="initial dataset (overrides the preset's dataset); legacy names fall back to wiktionary")
    args = p.parse_args(argv)

    presets_directory = Path(args.presets_dir) if args.presets_dir else None

    if args.list_presets:
        names = list_presets(presets_directory)
        print(f"presets dir: {presets_directory or presets_dir()}")
        for n in names:
            print(f"  {n}")
        if not names:
            print("  (none)")
        return 0

    # legacy dataset names (e.g. presets saved with dataset="morflex")
    # fall back to the current dataset with a warning, never a crash
    requested_dataset = args.dataset
    if requested_dataset is not None and requested_dataset not in DATASETS:
        print(f"warning: dataset {requested_dataset!r} no longer exists — "
              "using 'wiktionary' instead", file=sys.stderr)
        requested_dataset = "wiktionary"

    settings: Settings | None = None
    if args.preset:
        try:
            settings = load_preset(args.preset, presets_directory)
            if settings.legacy_dataset_notice:
                print(f"warning: preset {args.preset!r} uses the old "
                      f"{settings.legacy_dataset_notice!r} database — "
                      "switched to 'wiktionary'", file=sys.stderr)
        except FileNotFoundError:
            avail = ", ".join(list_presets(presets_directory)) or "(none)"
            print(f"Preset {args.preset!r} not found. Available: {avail}",
                  file=sys.stderr)
            return 2
        except Exception as e:  # noqa: BLE001
            print(f"Could not load preset {args.preset!r}: {e}", file=sys.stderr)
            return 2

    if requested_dataset and settings is not None:
        settings.dataset = requested_dataset

    try:
        lex = Lexicon(str(dataset_path(requested_dataset)) if requested_dataset else args.db)
    except FileNotFoundError as e:
        print(e, file=sys.stderr)
        return 2

    with lex:
        if args.show:
            comps = lex.paradigm(args.show)
            if not comps:
                print(f"No lexeme {args.show!r} in the database.")
                return 1
            for comp in comps:
                lx = comp.lexeme
                bits = [lx.pos] + [b for b in (lx.gender, lx.animacy, lx.kind) if b]
                print(f"{lx.lemma} ({' '.join(bits)}) freq_rank={lx.freq_rank}")
                for case in CASES:
                    row = []
                    for num in NUMBERS:
                        row.append("/".join(comp.forms.get(Cell(case, num), ("—",))))
                    print(f"  {case:4s} SG {row[0]:<20s} PL {row[1]}")
            return 0

        if args.stats:
            print(f"DB: {args.db}")
            for k, v in {**lex.meta(), **lex.stats()}.items():
                print(f"  {k}: {v}")
            return 0

        if args.demo:
            cells = _parse_cells(args.cells)
            rng = random.Random(args.seed)
            lex.reset_seen()
            for i in range(args.demo):
                if settings is not None:
                    phrase = lex.random_phrase(
                        cells, rng=rng, templates=settings.effective_templates(),
                        freq_bias=settings.freq_bias, gender_filter=settings.gender)
                else:
                    phrase = lex.random_phrase(cells, rng=rng)
                print(f"{i + 1}. [{phrase.template}] {phrase.nominative_singular}")
                for cell in cells:
                    print(f"     {cell.label}: {' / '.join(phrase.variants(cell))}")
            return 0

        from .tui import main_tui

        if settings is None and requested_dataset:
            settings = Settings(rounds=args.rounds, dataset=requested_dataset)
        main_tui(lex, seed=args.seed, rounds=args.rounds, settings=settings,
                 autostart=args.preset is not None,
                 presets_directory=presets_directory)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
