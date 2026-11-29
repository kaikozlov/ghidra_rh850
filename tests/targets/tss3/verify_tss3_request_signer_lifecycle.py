#!/usr/bin/env python3
"""Run the request-signer lifecycle on exact CodeFlash in the P1M-E machine."""
from __future__ import annotations

from tools import REPO_ROOT
from tools.targets.tss3.request_signer_lifecycle import run_lifecycle


def main() -> int:
    summary = run_lifecycle(REPO_ROOT / "build/out/targets/tss3-request-signer-lifecycle")
    for failure in summary["failures"]:
        print(failure)
    return 0 if summary["status"] == "verified" else 1


if __name__ == "__main__":
    raise SystemExit(main())
