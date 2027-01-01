"""Print numeric, shareable metrics from an IQ4 calibration report."""
import argparse
import json
import math
from pathlib import Path

import fabric


def positive(value):
    if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
        raise ValueError("invalid measurement")
    return value


def summarize(data):
    if (data["version"] != 1 or data["model_sha256"] != fabric.MODEL_SHA
            or data["context"] != 16384):
        raise ValueError("expected IQ4 calibration at context 16384")
    rows = []
    for entry in data["results"]:
        profile = fabric.Profile(**entry["profile"])
        if profile.context != 16384:
            raise ValueError("context mismatch")
        status = entry["status"]
        if status not in ("PASS", "SKIPPED", "FAIL"):
            raise ValueError("invalid status")
        row = dict(host_mib=profile.host_mib, direct_io_requested=profile.direct, status=status)
        if status == "PASS":
            runs = entry["runs"]
            if len(runs) != 2 or any(type(r["tokens"]) is not int or
                                    not 256 <= r["tokens"] <= 260 for r in runs):
                raise ValueError("expected two complete probes")
            tokens = sum(r["tokens"] for r in runs)
            ms = sum(positive(r["decode_ms"]) for r in runs)
            row.update(tokens=tokens, decode_ms=round(ms, 3),
                       decode_tok_s=round(1000 * tokens / ms, 3),
                       min_ram_mib=positive(entry["min_ram_mib"]),
                       reference_match=fabric.reference_matches(entry))
        elif entry.get("reason") == "NOT_ENOUGH_FREE_RAM_FOR_PROFILE":
            row["reason"] = "insufficient_ram"
        rows.append(row)
    if not rows:
        raise ValueError("empty calibration")
    return rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", type=Path)
    try:
        rows = summarize(json.loads(parser.parse_args().file.read_text("utf-8-sig")))
    except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError, RuntimeError):
        parser.error("unreadable or incompatible calibration report")
    print(json.dumps(rows, indent=2, allow_nan=False))
