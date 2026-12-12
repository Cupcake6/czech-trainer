"""Append-only practice log.

One TSV row per graded cell, appended *every time the user checks their
answers* (not at session end), so a crash/abort never loses checked work.

File: ``history.tsv`` in the same directory the presets live in
(``$XDG_CONFIG_HOME/czech-trainer/presets/`` by default).  Plain text,
tab-separated, with a ``#`` comment line and a header row; fields never
contain tabs/newlines (sanitised on write), variants are ``|``-joined:

    timestamp <TAB> template <TAB> asked <TAB> case <TAB> number <TAB>
    user <TAB> correct <TAB> ok(0/1) <TAB> accepted_variants
"""
from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path

from .model import Phrase, SessionResult
from .settings import presets_dir

LOG_FILENAME = "history.tsv"
HEADER = "timestamp\ttemplate\tasked\tcase\tnumber\tuser\tcorrect\tok\taccepted"


def log_path(presets_directory: Path | None = None) -> Path:
    return (presets_directory or presets_dir()) / LOG_FILENAME


def _clean(text: str) -> str:
    return " ".join(str(text).replace("\t", " ").split())


def append_grades(phrase: Phrase, result: SessionResult,
                  presets_directory: Path | None = None,
                  when: datetime | None = None) -> Path:
    """Append one row per grade in *result*; flush+fsync before returning."""
    path = log_path(presets_directory)
    path.parent.mkdir(parents=True, exist_ok=True)
    stamp = (when or datetime.now().astimezone()).isoformat(timespec="seconds")
    lines: list[str] = []
    if not path.exists() or path.stat().st_size == 0:
        lines.append("# czech-trainer history v1 (tab-separated)")
        lines.append(HEADER)
    asked = _clean(phrase.nominative_singular)
    for g in result.grades:
        lines.append("\t".join([
            stamp,
            _clean(phrase.template),
            asked,
            g.cell.case,
            g.cell.number,
            _clean(g.user),
            _clean(g.correct),
            "1" if g.ok else "0",
            "|".join(_clean(v) for v in g.accepted),
        ]))
    with open(path, "a", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
        f.flush()
        os.fsync(f.fileno())
    return path
