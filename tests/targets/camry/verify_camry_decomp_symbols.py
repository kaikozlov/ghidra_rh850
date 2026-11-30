#!/usr/bin/env python3
"""Check that symbols.jsonl is the current projection of the decompiler corpus."""
from tools.targets.camry.decomp.cli import main

raise SystemExit(main(["symbols"]))
