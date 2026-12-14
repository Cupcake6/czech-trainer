"""Engine tests against the built lexicon (skipped if not built yet)."""
import random
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from czech_trainer.db import PHRASE_MODES, Lexicon, default_db_path  # noqa: E402
from czech_trainer.model import CASES, NUMBERS, Cell  # noqa: E402

ALL_CELLS = [Cell(c, n) for c in CASES for n in NUMBERS]


@unittest.skipUnless((Path(__file__).resolve().parents[1] / "data" / "czech.db").exists(),
                   "MorfFlex dataset removed (data/czech.db absent) — class skipped")
class TestLexicon(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.lex = Lexicon(default_db_path())

    @classmethod
    def tearDownClass(cls):
        cls.lex.close()

    def test_stats(self):
        s = self.lex.stats()
        self.assertGreaterEqual(s["N"], 500)
        self.assertGreaterEqual(s["ADJ"], 200)
        self.assertGreaterEqual(s["V"], 100)  # verbs retained for future features
        self.assertGreater(s["forms"], 10000)

    def test_known_paradigm(self):
        comps = self.lex.paradigm("dům", "N")
        self.assertTrue(comps, "dům missing from lexicon")
        comp = comps[0]
        self.assertEqual(comp.forms[Cell("NOM", "SG")][0], "dům")
        self.assertEqual(comp.forms[Cell("GEN", "PL")][0], "domů")
        self.assertEqual(comp.forms[Cell("INS", "PL")][0], "domy")

    def test_expert_correction(self):
        # IJP: experti (not expertové); expertu beside expertovi in DAT/LOC SG
        comp = self.lex.paradigm("expert", "N")[0]
        self.assertEqual(comp.forms[Cell("NOM", "PL")], ("experti",))
        self.assertIn("expertu", comp.forms[Cell("DAT", "SG")])
        all_forms = {f for vs in comp.forms.values() for f in vs}
        self.assertNotIn("expertové", all_forms)

    def test_dat_loc_variants(self):
        # IJP: vzor pán -u beside -ovi, vzory muž/soudce -ovi beside -i,
        # vzor předseda only -ovi
        def dat_sg(lemma):
            return self.lex.paradigm(lemma, "N")[0].forms[Cell("DAT", "SG")]

        self.assertIn("doktoru", dat_sg("doktor"))
        self.assertIn("pánu", dat_sg("pán"))
        self.assertIn("mužovi", dat_sg("muž"))
        self.assertIn("učitelovi", dat_sg("učitel"))
        self.assertEqual(dat_sg("předseda"), ("předsedovi",))

    def test_dom_is_phantom_dom_acute_is_real(self):
        # MorfFlex has a bogus masc.-animate "dom" paradigm (not in IJP;
        # its score was inflated by homographs doma/domů/domy).  The real
        # word is "dóm", masc. inanimate.
        self.assertEqual(self.lex.paradigm("dom", "N"), [])  # type: ignore[arg-type]
        comps = self.lex.paradigm("dóm", "N")
        self.assertTrue(comps)
        comp = comps[0]
        self.assertEqual(comp.lexeme.gender, "MASC")
        self.assertEqual(comp.lexeme.animacy, "INAN")
        self.assertEqual(comp.forms[Cell("NOM", "SG")][0], "dóm")
        self.assertEqual(comp.forms[Cell("GEN", "PL")][0], "dómů")

    def test_no_short_adjective_forms_attributively(self):
        # Short (predicative-only) forms like "stár"/"mlád" must not appear
        # in attributive paradigms; masc. NOM SG must be the long form only.
        for lemma, masc_nom in (("starý", "starý"), ("mladý", "mladý"),
                                ("bezmocný", "bezmocný")):
            for comp in self.lex.paradigm(lemma, "ADJ"):
                forms = comp.forms.get(Cell("NOM", "SG"), ())
                if masc_nom in forms:
                    self.assertEqual(forms, (masc_nom,))

    def test_log_audit_fixes(self):
        # from history.tsv audit (IJP): mistr/synek/jak NOM PL doublets accepted;
        # pánbůh (singulare tantum) and správec (non-codified) excluded;
        # short predicative adjective variants (plni, stáry, stáru) not accepted.
        def nom_pl(lemma, pos="N"):
            return self.lex.paradigm(lemma, pos)[0].forms[Cell("NOM", "PL")]

        self.assertIn("mistrové", nom_pl("mistr"))
        self.assertIn("synkové", nom_pl("synek"))
        self.assertIn("jakové", nom_pl("jak"))
        self.assertEqual(self.lex.paradigm("pánbůh", "N"), [])
        self.assertEqual(self.lex.paradigm("správec", "N"), [])
        self.assertTrue(self.lex.paradigm("správce", "N"))
        for comp in self.lex.paradigm("plný", "ADJ"):
            self.assertNotIn("plni", comp.forms.get(Cell("NOM", "PL"), ()))
            self.assertNotIn("plnu", comp.forms.get(Cell("ACC", "SG"), ()))

    def test_random_phrases_all_cells(self):
        rng = random.Random(42)
        self.lex.reset_seen()
        for _ in range(60):
            phrase = self.lex.random_phrase(ALL_CELLS, rng=rng)
            self.assertTrue(phrase.has_cells(ALL_CELLS))
            self.assertTrue(phrase.nominative_singular)
            # every exercise is a multi-word slovní spojení ending in a noun
            self.assertGreaterEqual(len(phrase.components), 2)
            self.assertEqual(phrase.components[-1].lexeme.pos, "N")
            for comp in phrase.components:
                self.assertIn(Cell("NOM", "SG"), comp.forms)

    def test_random_phrase_templates(self):
        rng = random.Random(7)
        seen_templates = set()
        for _ in range(80):
            phrase = self.lex.random_phrase([Cell("GEN", "SG")], rng=rng)
            seen_templates.add(phrase.template)
            self.assertNotIn(phrase.template, ("NOUN", "PRONOUN"))
            self.assertEqual(phrase.components[-1].lexeme.pos, "N")
            for comp in phrase.components[:-1]:
                self.assertIn(comp.lexeme.pos, ("ADJ", "PRON"))
        self.assertGreaterEqual(len(seen_templates), 3)

    def test_phrase_modes(self):
        # every menu mode only ever yields its own templates
        rng = random.Random(3)
        self.lex.reset_seen()
        for name, templates in PHRASE_MODES.items():
            for _ in range(12):
                phrase = self.lex.random_phrase(
                    [Cell("GEN", "SG")], rng=rng, templates=templates
                )
                self.assertIn(phrase.template, templates, name)
                self.assertGreaterEqual(len(phrase.components), 2)
        # the demonstrative+adjective mode always gives 3-word phrases
        # starting with a demonstrative pronoun
        dem_adj = PHRASE_MODES["ukazovací + přídavné jméno"]
        for _ in range(10):
            phrase = self.lex.random_phrase([Cell("GEN", "SG")], rng=rng, templates=dem_adj)
            self.assertEqual(phrase.template, "DEM_ADJ_NOUN")
            self.assertEqual(len(phrase.components), 3)
            self.assertEqual(phrase.components[0].lexeme.kind, "DEMONSTRATIVE")
            self.assertEqual(phrase.components[1].lexeme.pos, "ADJ")


@unittest.skipUnless(
    (default_db_path().parent / "wiktionary.db").exists(),
    "data/wiktionary.db not built (run scripts/build_wiktionary_db.py)")
class TestWiktionaryLexicon(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from czech_trainer.db import dataset_path
        cls.lex = Lexicon(dataset_path("wiktionary"))

    @classmethod
    def tearDownClass(cls):
        cls.lex.close()

    def test_wiktionary_paradigms_and_verbs(self):
        s = self.lex.stats()
        self.assertGreaterEqual(s["N"], 1000)
        self.assertGreaterEqual(s["ADJ"], 500)
        self.assertGreaterEqual(s["V"], 100)  # verbs retained in extra_forms
        comp = self.lex.paradigm("dům", "N")[0]
        self.assertEqual(comp.lexeme.gender, "MASC")
        self.assertEqual(comp.lexeme.animacy, "INAN")
        self.assertEqual(comp.forms[Cell("GEN", "PL")][0], "domů")
        # dítě is neuter (dítěte), not masc. animate like soudce
        dite = self.lex.paradigm("dítě", "N")[0]
        self.assertEqual(dite.lexeme.gender, "NEUT")
        self.assertEqual(dite.forms[Cell("GEN", "SG")][0], "dítěte")
        soudce = self.lex.paradigm("soudce", "N")[0]
        self.assertEqual(soudce.lexeme.animacy, "ANIM")
        # phrases build from the wiktionary paradigms
        import random
        ph = self.lex.random_phrase(ALL_CELLS, rng=random.Random(1))
        self.assertTrue(ph.has_cells(ALL_CELLS))

    def test_kamo_vocative_phantom_excluded(self):
        # "kámo" is the vocative of kámoš promoted to a fake lemma by
        # Wiktionary; IJP lists only kámoš (m. živ., slang.).
        self.assertEqual(self.lex.paradigm("kámo", "N"), [])
        kamos = self.lex.paradigm("kámoš", "N")[0]
        self.assertEqual(kamos.lexeme.animacy, "ANIM")
        self.assertEqual(kamos.forms[Cell("ACC", "SG")], ("kámoše",))

    def test_masc_animate_adjective_not_polluted_by_inanimate(self):
        # Regression (log row "ti dobré lvi"): the extraction's untagged
        # masc. rows are inanimate; dobrý masc.-anim. must be dobří only.
        from czech_trainer.db import Lexicon
        loaded = next(x for x in self.lex._load() if x.lexeme.lemma == "dobrý")
        comp = Lexicon._component_for(loaded, "MASC", "ANIM")
        self.assertIsNotNone(comp)
        self.assertEqual(comp.forms[Cell("NOM", "PL")], ("dobří",))
        self.assertEqual(comp.forms[Cell("ACC", "SG")], ("dobrého",))
        comp_inan = Lexicon._component_for(loaded, "MASC", "INAN")
        self.assertEqual(comp_inan.forms[Cell("NOM", "PL")], ("dobré",))


if __name__ == "__main__":
    unittest.main()
