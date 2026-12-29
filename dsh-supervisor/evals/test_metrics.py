"""End-to-end checks with synthetic DSH v4 records. No real session required."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "metrics.py"
MODEL = {"provider": "demo", "model": "flash", "reasoningEffort": "max"}
TOKENS = dict(inputTokens=100, outputTokens=30, cacheReadTokens=70, cacheWriteTokens=0, totalTokens=200)
CHILD = "a418738d-eb08-4d6e-964b-cce6b4401234"
SECRET = "DO_NOT_PRINT_FIXTURE"


def event(kind, seq, time, **data):
    return {"type": kind, "time": time, "seq": seq, "data": data}


def save(directory, events, identity=None):
    directory.mkdir(exist_ok=True)
    header = {"type": "session", "id": identity or directory.name, "createdAt": 1, "version": 4}
    lines = [json.dumps(r) for r in [header, *events]]
    (directory / "session.v4.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")


class MetricsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.parent = self.root / "session-parent"
        self.child = self.root / CHILD
        self.main = [event("model/selection", 1, 5, **MODEL),
                     event("assistant/message", 2, 8, usage=TOKENS),
                     event("subagent/catalog", 3, 12, name="dev", childId=CHILD, childCreatedAt=12),
                     event("assistant/message", 4, 25, usage=TOKENS)]
        self.sub = [event("model/selection", 1, 13, **MODEL),
                    event("tool/ptc-dispatch-start", 2, 15, name="read", arguments={"secret": SECRET}),
                    event("assistant/message", 3, 19, message={"content": SECRET}, usage=TOKENS),
                    event("turn/end", 4, 21, reason={"kind":"completed"})]

    def invoke(self, *args, identity=None):
        save(self.parent, self.main)
        save(self.child, self.sub, identity)
        p = subprocess.run([sys.executable, "-B", str(SCRIPT), "--session-dir", str(self.parent),
                            "--worker", "dev", "--provider", "demo", "--model", "flash",
                            "--effort", "max", "--since-ms", "10", *args],
                           text=True, capture_output=True, timeout=15)
        self.assertNotIn(SECRET, p.stdout + p.stderr)
        self.assertNotIn("Traceback", p.stderr)
        return json.loads(p.stdout)

    def test_verified_bounded_deduplicated(self):
        self.sub += self.sub[1:3]
        result = self.invoke()
        self.assertEqual(result["route"]["verdict"], "VERIFIED")
        self.assertTrue(result["route"]["replied"])
        for side in ("parent", "child"):
            self.assertEqual(result[side]["usage"], TOKENS)
        self.assertEqual(result["child"]["toolDispatchStarts"], 1)
        self.assertIsNone(result["cost"]["total"])

    def test_parent_does_not_establish_child_route(self):
        self.sub.pop(0)
        self.assertEqual(self.invoke()["route"]["verdict"], "UNVERIFIED")

    def test_wrong_effort(self):
        self.sub[0]["data"]["reasoningEffort"] = "low"
        self.assertEqual(self.invoke()["route"]["verdict"], "MISMATCH")

    def test_missing_effort(self):
        del self.sub[0]["data"]["reasoningEffort"]
        self.assertEqual(self.invoke()["route"]["verdict"], "UNVERIFIED")

    def test_ended_without_output(self):
        self.sub[2]["data"].update(message={"content": []}, usage={**TOKENS, "outputTokens": 0, "totalTokens": 170})
        route = self.invoke()["route"]
        self.assertEqual(route["verdict"], "VERIFIED")
        self.assertFalse(route["replied"])

    def test_catalog_collision(self):
        self.main.append(event("subagent/catalog", 5, 18, name="dev", childId="other"))
        self.assertEqual(self.invoke()["route"]["verdict"], "UNVERIFIED")

    def test_bad_child_id(self):
        self.main[2]["data"]["childId"] = "../outside"
        self.assertEqual(self.invoke()["route"]["verdict"], "UNVERIFIED")

    def test_wrong_child_header(self):
        self.assertEqual(self.invoke(identity="unrelated")["route"]["verdict"], "UNVERIFIED")

    def test_known_unit_prices(self):
        rates = self.root / "rates.json"
        rates.write_text(json.dumps({"demo/flash": dict(inputTokens=1, outputTokens=3, cacheReadTokens=0.5, cacheWriteTokens=2)}))
        result = self.invoke("--rates", str(rates))
        self.assertAlmostEqual(result["cost"]["child"], 225 / 1_000_000)
        self.assertAlmostEqual(result["cost"]["total"], 450 / 1_000_000)

    def test_missing_usage_means_unknown_cost(self):
        self.sub[2]["data"].pop("usage")
        rates = self.root / "rates.json"
        rates.write_text(json.dumps({"demo/flash": dict(inputTokens=1, outputTokens=3, cacheReadTokens=0.5, cacheWriteTokens=2)}))
        self.assertIsNone(self.invoke("--rates", str(rates))["cost"]["child"])


    def test_distinct_parent_and_child_prices(self):
        self.main[0]["data"] = dict(MODEL, model="lead")
        rates = self.root / "rates.json"
        rates.write_text(json.dumps({"demo/lead": {k: 5 for k in TOKENS},
                                     "demo/flash": {k: 1 for k in TOKENS}}))
        cost = self.invoke("--rates", str(rates))["cost"]
        self.assertAlmostEqual(cost["parent"], 0.001)
        self.assertAlmostEqual(cost["child"], 0.0002)
        self.assertAlmostEqual(cost["total"], 0.0012)

    def test_parallel_parent_and_repeated_worker_counted_once(self):
        save(self.root / "other", self.sub)
        self.main.append(event("subagent/catalog", 5, 15, name="qa", childId="other"))
        report = self.invoke("--worker", "qa", "--worker", "dev")
        self.assertEqual(report["usage"]["totalTokens"], 600)
        self.assertEqual(len(report["workers"]), 2)
        self.assertEqual(report["elapsedMs"], 15)

    def test_unbounded_history_is_not_current_evidence(self):
        self.main[2]["time"] = 9
        self.assertEqual(self.invoke()["route"]["verdict"], "UNVERIFIED")

    def test_tool_call_without_text_is_not_delivery(self):
        self.sub[2]["data"]["message"] = {"content": [{"type":"tool-call"}]}
        self.assertFalse(self.invoke()["route"]["replied"])

    def test_partial_usage_never_turns_into_free_usage(self):
        self.sub[2]["data"]["usage"] = dict(TOKENS)
        del self.sub[2]["data"]["usage"]["cacheWriteTokens"]
        rates = self.root / "rates.json"
        rates.write_text(json.dumps({"demo/flash": {k: 1 for k in TOKENS}}))
        result = self.invoke("--rates", str(rates))
        self.assertIsNone(result["cost"]["child"])
        self.assertIsNone(result["child"]["usage"]["cacheWriteTokens"])


if __name__ == "__main__":
    unittest.main()
