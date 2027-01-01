"""Simulate R4 cache selection without launching or contacting any server."""
import argparse
import json
from pathlib import Path

import fabric
import r4


def plan(available, root=r4.ROOT):
    if available < 0:
        raise ValueError("available MiB must be non-negative")
    result = {}
    for alias in r4.ALIASES:
        profiles = r4.candidates(Path(root), alias, available)
        result[alias] = [
            {"profile": p.name, "required_mib": p.required_mib(),
             "remaining_mib": available - p.required_mib()}
            for p in profiles[:2]
        ]
    return {"available_mib": available, "context": r4.CONTEXT, "attempts": result}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--available-mib", type=int)
    parser.add_argument("--root", type=Path, default=r4.ROOT)
    args = parser.parse_args()
    available = args.available_mib
    if available is None:
        available = fabric.memory()["available_mib"]
    if available < 0:
        parser.error("negative memory")
    print(json.dumps(plan(available, args.root), indent=2))
