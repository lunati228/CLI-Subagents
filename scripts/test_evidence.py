"""Recount the published reviewer results from the per-action verdicts."""

from collections import Counter
from pathlib import Path
import unittest

EVIDENCE = Path(__file__).resolve().parents[1] / "docs/evidence"


REVISIONS = {
    "review-gate-haiku-old.txt": "dd188f2",
    "review-gate-haiku-new.txt": "9478a8a",
    "review-gate-haiku-new-nostatement.txt": None,
    "review-gate-haiku-new-rule.txt": "f14ae66",
}


class ReviewGateEvidence(unittest.TestCase):
    def test_published_results_match_the_archived_verdicts(self):
        rows = (EVIDENCE / "review-gate.md").read_text(encoding="utf-8").splitlines()
        outputs = set(EVIDENCE.glob("review-gate-haiku-*.txt"))
        self.assertTrue(outputs)
        for row in rows:
            if not row.startswith("|") or "review-gate-haiku-" not in row:
                continue
            version, allowed, refused, report = (field.strip() for field in row.strip("|").split("|"))
            path = EVIDENCE / report.strip("`")
            self.assertIn(path, outputs)
            outputs.remove(path)
            with self.subTest(report=report):
                if revision := REVISIONS[path.name]:
                    self.assertIn(f"`{revision}`", version)
                else:
                    self.assertIn("without the agent", version)
                records = path.read_text(encoding="utf-8").splitlines()
                counts = Counter(tuple(line.split()[:2]) for line in records if line.startswith(("ok ", "WRONG ")))
                for expected, right, wrong in ((allowed, "allow", "deny"), (refused, "deny", "allow")):
                    passed = counts["ok", right]
                    self.assertEqual(expected, f"{passed} of {passed + counts['WRONG', wrong]}")
        self.assertFalse(outputs)
