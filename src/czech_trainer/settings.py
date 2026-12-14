"""User settings and TOML presets.

Settings live only in memory until the user deliberately saves them as a
named preset (no autosave).  Presets are plain TOML files in
``$XDG_CONFIG_HOME/czech-trainer/presets/`` (``~/.config`` by default),
so they can be edited in any text editor.

Frequency bias: word sampling weights are ``freq_count ** freq_bias``.
``0`` = uniform, ``0.5`` = sqrt (default), ``1`` = proportional,
negative values deliberately favour *infrequent* words.
"""
from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from .db import DATASETS, DEFAULT_TEMPLATES
from .model import CASES, NUMBERS, Cell

GENDER_OPTIONS: list[str] = ["all", "MASC_ANIM", "MASC_INAN", "FEM", "NEUT"]
GENDER_LABELS_CS: dict[str, str] = {
    "all": "vše",
    "MASC_ANIM": "maskulinum animováno",
    "MASC_INAN": "maskulinum neanimováno",
    "FEM": "femininum",
    "NEUT": "neutrum",
}

DATASET_OPTIONS: list[str] = list(DATASETS)
DATASET_LABELS: dict[str, str] = {k: v[1] for k, v in DATASETS.items()}

BIAS_MIN, BIAS_MAX, BIAS_STEP = -1.5, 1.5, 0.25
WEIGHT_MIN, WEIGHT_MAX, WEIGHT_STEP = 0.0, 3.0, 0.25


def presets_dir() -> Path:
    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    base = Path(xdg).expanduser() if xdg else Path.home() / ".config"
    return base / "czech-trainer" / "presets"


def _clamp(value: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, float(value)))


@dataclass
class Settings:
    cells: set[Cell] = field(default_factory=lambda: {Cell("GEN", "SG"), Cell("DAT", "SG")})
    rounds: int = 5
    dataset: str = "wiktionary"
    # set when a preset named a dataset that no longer exists (e.g. the
    # removed "morflex"): the UI/CLI warns the user it was switched over
    legacy_dataset_notice: str | None = field(default=None, repr=False)
    freq_bias: float = 0.5
    gender: str = "all"
    weight_adjective: float = 1.0
    weight_demonstrative: float = 1.0
    weight_possessive: float = 1.0

    # -- derived ----------------------------------------------------------
    def effective_templates(self) -> dict[str, float]:
        """Default template weights scaled by the per-addition multipliers.
        A multiplier of 0 excludes every template using that addition."""
        base = DEFAULT_TEMPLATES
        mult = {
            "ADJ": self.weight_adjective,
            "DEM": self.weight_demonstrative,
            "POSS": self.weight_possessive,
        }
        out: dict[str, float] = {}
        for template, w in base.items():
            m = float(w)
            for part in template.split("_"):
                if part in mult:
                    m *= mult[part]
            if m > 0:
                out[template] = m
        return out

    def validate(self) -> str | None:
        """Return an error message, or None if the settings can run."""
        if not self.cells:
            return "Nejdřív vyber aspoň jedno pole v menu."
        if not self.effective_templates():
            return ("Nelze vytvořit spojení: všechny váhy přídavných jmen / "
                    "zájmen jsou nastavené na 0.")
        return None

    # -- TOML ---------------------------------------------------------------
    def to_toml(self, name: str = "") -> str:
        cells = ",".join(
            f'"{c.case}:{c.number}"'
            for c in (Cell(cs, n) for cs in CASES for n in NUMBERS if Cell(cs, n) in self.cells)
        )
        return (
            "# Czech trainer preset — uprav v textovém editoru a ulož.\n"
            "# freq_bias: 0 = rovnoměrné, 0.5 = odmocnina (výchozí), 1 = přímo úměrné,\n"
            "#            záporné = záměrně vzácná slova\n"
            "# gender: all | MASC_ANIM | MASC_INAN | FEM | NEUT\n"
            "# dataset: wiktionary\n"
            + (f'name = "{name}"\n' if name else "")
            + f"rounds = {int(self.rounds)}\n"
            + f"freq_bias = {self.freq_bias:g}\n"
            + f'gender = "{self.gender}"\n'
            + f'dataset = "{self.dataset}"\n'
            + f"weight_adjective = {self.weight_adjective:g}\n"
            + f"weight_demonstrative = {self.weight_demonstrative:g}\n"
            + f"weight_possessive = {self.weight_possessive:g}\n"
            + f"cells = [{cells}]\n"
        )

    @classmethod
    def from_dict(cls, data: dict) -> "Settings":
        s = cls()
        try:
            s.rounds = max(1, min(50, int(data.get("rounds", s.rounds))))
        except (TypeError, ValueError):
            pass
        try:
            s.freq_bias = _clamp(float(data.get("freq_bias", s.freq_bias)), BIAS_MIN, BIAS_MAX)
        except (TypeError, ValueError):
            pass
        g = str(data.get("gender", s.gender))
        s.gender = g if g in GENDER_OPTIONS else "all"
        ds = str(data.get("dataset", s.dataset))
        if ds in DATASET_OPTIONS:
            s.dataset = ds
        else:
            s.dataset = "wiktionary"
            s.legacy_dataset_notice = ds
        # (an old "mode = ..." key from earlier presets is simply ignored)
        for attr in ("weight_adjective", "weight_demonstrative", "weight_possessive"):
            try:
                setattr(s, attr, _clamp(float(data.get(attr, getattr(s, attr))), WEIGHT_MIN, WEIGHT_MAX))
            except (TypeError, ValueError):
                pass
        raw_cells = data.get("cells")
        if isinstance(raw_cells, list) and raw_cells:
            cells: set[Cell] = set()
            for item in raw_cells:
                case, _, num = str(item).upper().partition(":")
                if case in CASES and num in NUMBERS:
                    cells.add(Cell(case, num))
            if cells:
                s.cells = cells
        return s

    @classmethod
    def from_toml_file(cls, path: Path) -> "Settings":
        with open(path, "rb") as f:
            return cls.from_dict(tomllib.load(f))


# --------------------------------------------------------------------- presets
_NAME_RE = re.compile(r"^[^/\\\x00]+$")


def validate_preset_name(name: str) -> str | None:
    name = name.strip()
    if not name:
        return "Zadej název presetu."
    if name.startswith("."):
        return "Název nesmí začínat tečkou."
    if not _NAME_RE.match(name) or name in (".", ".."):
        return "Název nesmí obsahovat / ani \\."
    return None


def preset_path(name: str, directory: Path | None = None) -> Path:
    return (directory or presets_dir()) / f"{name.strip()}.toml"


def list_presets(directory: Path | None = None) -> list[str]:
    d = directory or presets_dir()
    if not d.is_dir():
        return []
    return sorted(p.stem for p in d.glob("*.toml"))


def save_preset(name: str, settings: Settings, directory: Path | None = None) -> Path:
    """Save settings under a new (must-be-unique) preset name."""
    err = validate_preset_name(name)
    if err:
        raise ValueError(err)
    d = directory or presets_dir()
    d.mkdir(parents=True, exist_ok=True)
    path = preset_path(name, d)
    if path.exists():
        raise FileExistsError(f"Preset {name!r} už existuje.")
    path.write_text(settings.to_toml(name.strip()), encoding="utf-8")
    return path


def load_preset(name: str, directory: Path | None = None) -> Settings:
    path = preset_path(name, directory)
    if not path.exists():
        raise FileNotFoundError(f"Preset {name!r} neexistuje v {path.parent}.")
    return Settings.from_toml_file(path)


def delete_preset(name: str, directory: Path | None = None) -> None:
    preset_path(name, directory).unlink(missing_ok=True)


def rename_preset(old: str, new: str, directory: Path | None = None) -> Path:
    err = validate_preset_name(new)
    if err:
        raise ValueError(err)
    d = directory or presets_dir()
    src, dst = preset_path(old, d), preset_path(new, d)
    if not src.exists():
        raise FileNotFoundError(f"Preset {old!r} neexistuje.")
    if dst.exists():
        raise FileExistsError(f"Preset {new!r} už existuje.")
    src.rename(dst)
    return dst
