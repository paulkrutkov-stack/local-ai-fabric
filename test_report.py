import json
import unittest

import fabric
from report import summarize


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.row = dict(profile=dict(name="PRIVATE", host_mib=4096, direct="1", context=16384),
                        status="PASS", min_ram_mib=5582, reason="PRIVATE",
                        runs=[dict(tokens=256, decode_ms=t, output_sha256=h, text="PRIVATE")
                              for t, h in zip([61317.141, 50548.325], fabric.REFERENCE_HASHES)])
        self.data = dict(version=1, model_sha256=fabric.MODEL_SHA, context=16384,
                         results=[self.row], winner=self.row, path="PRIVATE")

    def test_weighted_decode(self):
        result = summarize(self.data)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["decode_tok_s"], 4.577)
        self.assertTrue(result[0]["reference_match"])
        self.assertNotIn("PRIVATE", json.dumps(result))

    def test_skip(self):
        self.row.update(status="SKIPPED", runs=[])
        self.assertNotIn("decode_tok_s", summarize(self.data)[0])

    def test_bad_timing(self):
        self.row["runs"][0]["decode_ms"] = float("nan")
        with self.assertRaises(ValueError):
            summarize(self.data)

    def test_wrong_model(self):
        self.data["model_sha256"] = "unknown"
        with self.assertRaises(ValueError):
            summarize(self.data)
