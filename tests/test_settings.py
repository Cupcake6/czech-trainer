import random
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from czech_trainer.db import Lexicon, default_db_path  # noqa: E402
from czech_trainer.model import Cell  # noqa: E402
from czech_trainer.settings import (  # noqa: E402
    Settings,
    delete_preset,
    list_presets,
    load_preset,
    rename_preset,
    save_preset,
)


class TestSettings(unittest.TestCase):
    def test_effective_templates_weights(self):
        s = Settings(weight_adjective=0.0)
        eff = s.effective_templates()
        self.assertNotIn("ADJ_NOUN", eff)
        self.assertNotIn("DEM_ADJ_NOUN", eff)
        self.assertIn("DEM_NOUN", eff)
        s2 = Settings(weight_adjective=0.0,
                     weight_demonstrative=0.0, weight_possessive=0.0)
        self.assertEqual(s2.effective_templates(), {})
        self.assertIsNotNone(s2.validate())

    def test_toml_roundtrip(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            s = Settings(rounds=7, freq_bias=-0.75, gender="FEM", dataset="wiktionary",
                         weight_adjective=2.5, weight_demonstrative=0.0,
                         weight_possessive=1.25,
                         cells={Cell("GEN", "SG"), Cell("INS", "PL")})
            save_preset("můj preset", s, d)
            self.assertEqual(list_presets(d), ["můj preset"])
            loaded = load_preset("můj preset", d)
            self.assertEqual(loaded.rounds, 7)
            self.assertEqual(loaded.freq_bias, -0.75)
            self.assertEqual(loaded.gender, "FEM")
            self.assertEqual(loaded.dataset, "wiktionary")
            self.assertEqual(loaded.weight_adjective, 2.5)
            self.assertEqual(loaded.weight_demonstrative, 0.0)
            self.assertEqual(loaded.cells, s.cells)
            # unique-name enforcement + rename + delete
            with self.assertRaises(FileExistsError):
                save_preset("můj preset", s, d)
            rename_preset("můj preset", "jiný název", d)
            self.assertEqual(list_presets(d), ["jiný název"])
            delete_preset("jiný název", d)
            self.assertEqual(list_presets(d), [])

    def test_from_dict_clamps_and_ignores_junk(self):
        # (a legacy "mode" key from old presets must be harmlessly ignored)
        s = Settings.from_dict({"freq_bias": 99, "gender": "bogus", "mode": "ukazovací zájmeno",
                                "dataset": "bogus",
                                "rounds": -3, "cells": ["GEN:SG", "XXX:ZZ"]})
        self.assertEqual(s.dataset, "wiktionary")
        self.assertEqual(s.legacy_dataset_notice, "bogus")
        self.assertLessEqual(s.freq_bias, 1.5)
        self.assertEqual(s.gender, "all")
        self.assertEqual(s.rounds, 1)
        self.assertEqual(s.cells, {Cell("GEN", "SG")})


@unittest.skipUnless(default_db_path().exists(), "data/czech.db not built")
class TestBiasAndGender(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.lex = Lexicon(default_db_path())

    @classmethod
    def tearDownClass(cls):
        cls.lex.close()

    def test_gender_filter(self):
        rng = random.Random(4)
        self.lex.reset_seen()
        for _ in range(15):
            ph = self.lex.random_phrase([Cell("GEN", "SG")], rng=rng, gender_filter="FEM")
            self.assertEqual(ph.components[-1].lexeme.gender, "FEM")
            ph = self.lex.random_phrase([Cell("GEN", "SG")], rng=rng, gender_filter="MASC_ANIM")
            lx = ph.components[-1].lexeme
            self.assertEqual((lx.gender, lx.animacy), ("MASC", "ANIM"))

    def test_negative_bias_prefers_rare_words(self):
        import statistics

        def med_freq(bias):
            rng = random.Random(2)
            self.lex.reset_seen()
            return statistics.median([
                self.lex.random_phrase([Cell("GEN", "SG")], rng=rng, freq_bias=bias)
                .components[-1].lexeme.freq_count
                for _ in range(40)
            ])

        self.assertLess(med_freq(-1.5), med_freq(1.5))


if __name__ == "__main__":
    unittest.main()
