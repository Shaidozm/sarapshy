import unittest
from pathlib import Path

from sarapshy import linter
from sarapshy.loader import load
from sarapshy.models import Finding
from sarapshy.pipeline import extract_offline
from sarapshy.verifier import Locator, verify_findings

DOC = Path(__file__).resolve().parent.parent / "examples" / "requirements.md"


class LoaderTest(unittest.TestCase):
    def test_load_and_sections(self):
        d = load(DOC)
        self.assertEqual(d.title, "Уведомление о расходах по карте")
        line = next(i for i, ln in enumerate(d.lines, 1) if "**Ф-2.**" in ln)
        self.assertIn("Функциональные требования", d.section_of(line))


class LinterTest(unittest.TestCase):
    def test_rest_and_status_rules(self):
        fs = linter.run(load(DOC))
        problems = " ".join(f.problem for f in fs)
        self.assertIn("GET", problems)
        self.assertIn("403", problems)
        self.assertIn("тиын", problems)
        self.assertTrue(any(f.severity == "critical" for f in fs))


class VerifierTest(unittest.TestCase):
    def test_exact_and_fuzzy(self):
        d = load(DOC)
        loc = Locator(d)
        line, _, conf = loc.find("Переводы и снятие наличных исключаются")
        self.assertGreater(line, 0)
        self.assertEqual(conf, 1.0)
        _, _, conf = loc.find("Система должна поддерживать криптовалюту биткоин")
        self.assertEqual(conf, 0)

    def test_hallucinated_finding_rejected(self):
        d = load(DOC)
        reqs = extract_offline(d)
        f = Finding("x", "req", [], "correct", "major", "порог хранится в долларах США", "p", "r")
        ok, bad = verify_findings(d, [f], reqs)
        self.assertEqual(len(ok), 0)
        self.assertEqual(len(bad), 1)


class SegmenterTest(unittest.TestCase):
    def test_offline_finds_functional(self):
        ids = [r.doc_id for r in extract_offline(load(DOC))]
        for x in ("Ф-1", "Ф-2", "Ф-3", "Ф-4"):
            self.assertIn(x, ids)


if __name__ == "__main__":
    unittest.main()
