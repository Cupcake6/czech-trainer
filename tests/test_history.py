import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from czech_trainer.history import HEADER, append_grades, log_path  # noqa: E402
from czech_trainer.model import (  # noqa: E402
    Cell,
    Lexeme,
    Phrase,
    PhraseComponent,
    SessionResult,
    check,
)


def _phrase() -> Phrase:
    noun = PhraseComponent(
        Lexeme("dům", "N", "MASC", "INAN"),
        {Cell("NOM", "SG"): ("dům",), Cell("GEN", "SG"): ("domu", "domova"),
         Cell("DAT", "SG"): ("domu",)},
    )
    adj = PhraseComponent(
        Lexeme("starý", "ADJ", "MASC", "INAN"),
        {Cell("NOM", "SG"): ("starý",), Cell("GEN", "SG"): ("starého",),
         Cell("DAT", "SG"): ("starému",)},
    )
    return Phrase((adj, noun), "ADJ_NOUN")


class TestHistory(unittest.TestCase):
    def test_append_rows_and_header_once(self):
        phrase = _phrase()
        result = SessionResult([
            check(phrase, Cell("GEN", "SG"), "starého domova"),   # accepted variant
            check(phrase, Cell("DAT", "SG"), "staremu domu"),     # diacritics missing
        ])
        when = datetime(2026, 12, 11, 10, 30, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            path = append_grades(phrase, result, d, when=when)
            self.assertEqual(path, log_path(d))
            # second append: no duplicate header
            append_grades(phrase, result, d, when=when)
            lines = path.read_text(encoding="utf-8").splitlines()
            self.assertTrue(lines[0].startswith("#"))
            self.assertEqual(lines[1], HEADER)
            self.assertEqual(lines.count(HEADER), 1)
            rows = [dict(zip(HEADER.split("\t"), l.split("\t"))) for l in lines[2:]]
            self.assertEqual(len(rows), 4)
            r0 = rows[0]
            self.assertEqual(r0["asked"], "starý dům")
            self.assertEqual(r0["template"], "ADJ_NOUN")
            self.assertEqual(r0["case"], "GEN")
            self.assertEqual(r0["number"], "SG")
            self.assertEqual(r0["user"], "starého domova")
            self.assertEqual(r0["correct"], "starého domu")
            self.assertEqual(r0["ok"], "1")
            self.assertIn("starého domova", r0["accepted"].split("|"))
            self.assertIn("starého domu", r0["accepted"].split("|"))
            self.assertEqual(rows[1]["ok"], "0")
            self.assertTrue(rows[0]["timestamp"].startswith("2026-12-11T10:30"))


if __name__ == "__main__":
    unittest.main()
