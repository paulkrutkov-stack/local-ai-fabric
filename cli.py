"""Run the pinned standalone scripts without exposing their top-level imports."""
from pathlib import Path
import subprocess
import sys


def _launch(script):
    target = Path(__file__).resolve().with_name(script)
    return subprocess.call([sys.executable, "-E", "-s", "-B", str(target), *sys.argv[1:]])


def plan():
    return _launch("plan.py")


def serve():
    return _launch("r4.py")


def report():
    return _launch("report.py")
