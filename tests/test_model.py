import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from czech_trainer.model import (  # noqa: E402
    Cell,
    Lexeme,
    Phrase,
    PhraseComponent,
    char_diff,
    check,
    normalise,
)


def _phrase() -> Phrase:
    noun = PhraseComponent(
        Lexeme("dům", "N", "MASC", "INAN"),
        {
            Cell("NOM", "SG"): ("dům",),
            Cell("GEN", "SG"): ("domu", "domova"),
            Cell("LOC", "SG"): ("domě",),
        },
    )
    adj = PhraseComponent(
        Lexeme("starý", "ADJ", "MASC", "INAN"),
        {
            Cell("NOM", "SG"): ("starý",),
            Cell("GEN", "SG"): ("starého",),
            Cell("LOC", "SG"): ("starém",),
        },
    )
    return Phrase((adj, noun), "ADJ_NOUN")


class TestModel(unittest.TestCase):
    def test_phrase_answers(self):
        p = _phrase()
        self.assertEqual(p.nominative_singular, "starý dům")
        self.assertEqual(p.answer(Cell("GEN", "SG")), "starého domu")
        self.assertIsNone(p.answer(Cell("DAT", "SG")))
        self.assertIn("starého domova", p.variants(Cell("GEN", "SG")))

    def test_check(self):
        p = _phrase()
        self.assertTrue(check(p, Cell("GEN", "SG"), "starého domu").ok)
        self.assertTrue(check(p, Cell("GEN", "SG"), "starého domova").ok)  # variant
        self.assertTrue(check(p, Cell("GEN", "SG"), "  STARÉHO   domu ").ok)
        self.assertFalse(check(p, Cell("GEN", "SG"), "stareho domu").ok)  # diacritics
        self.assertFalse(check(p, Cell("GEN", "SG"), "").ok)

    def test_char_diff(self):
        d = char_diff("stareho domu", "starého domu")
        self.assertEqual(d.correct_marks[4], "!")
        self.assertEqual(d.user_marks[4], "!")
        self.assertEqual(d.correct_marks[0], " ")
        d2 = char_diff("dom", "domu")
        self.assertEqual(d2.correct_marks[-1], "-")
        self.assertEqual(d2.user_marks, "   ")

    def test_normalise(self):
        self.assertEqual(normalise("  DŮM "), "dům")


if __name__ == "__main__":
    unittest.main()
