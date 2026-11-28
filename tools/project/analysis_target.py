#!/usr/bin/env python3
"""Resolve registered analysis-target metadata from data/analysis_targets.json."""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
REGISTRY = REPO / "data/analysis_targets.json"

def load() -> dict:
    obj = json.loads(REGISTRY.read_text())
    if obj.get("schema") != "ghidra-rh850-analysis-targets-v1":
        raise SystemExit("analysis target registry schema drift")
    return obj

def target(name: str | None) -> tuple[str, dict]:
    obj = load(); name = name or obj["default_target"]
    try: row = obj["targets"][name]
    except KeyError: raise SystemExit(f"unknown analysis target: {name}")
    return name, row

def analyzer_headless_args(name: str | None, phase: str) -> list[str]:
    resolved, row = target(name)
    choices = row.get("analyzer_options")
    if choices is None:
        return []
    if not isinstance(choices, dict) or not choices:
        raise SystemExit(f"target {resolved} has invalid analyzer_options")
    flag = "-preScript" if phase == "pre" else "-postScript"
    args = [flag, "ApplyAnalysisOptions.java"]
    for option, value in choices.items():
        if not isinstance(option, str) or not option or "\n" in option or "=" in option:
            raise SystemExit(f"target {resolved} has invalid analyzer option name")
        if not isinstance(value, bool):
            raise SystemExit(f"target {resolved} analyzer option {option} is not boolean")
        args.append(f"{option}={'true' if value else 'false'}")
    return args

def path(name: str | None, field: str) -> Path:
    resolved, row = target(name)
    value = row.get(field)
    if not isinstance(value, str):
        raise KeyError(f"target {resolved} has no path field {field}")
    return (REPO / value).resolve()

def verified_file(name: str | None, field: str) -> Path:
    """Resolve a registered file and enforce sibling size/hash metadata when present."""
    import hashlib
    resolved, row = target(name)
    value = row.get(field)
    if not isinstance(value, str):
        raise KeyError(f"target {resolved} has no field {field}")
    p = (REPO / value).resolve()
    if not p.is_file():
        raise FileNotFoundError(p)
    size = row.get(f"{field}_size")
    digest = row.get(f"{field}_sha256")
    if size is not None and p.stat().st_size != int(size):
        raise ValueError(f"target {resolved} {field} size drift: {p.stat().st_size} != {size}")
    if digest is not None and hashlib.sha256(p.read_bytes()).hexdigest() != digest:
        raise ValueError(f"target {resolved} {field} identity drift")
    return p

def _write_wrapper_settings(name: str, row: dict) -> None:
    for field in ("project_name", "program_name", "snapshot_dir", "work_dir"):
        if row.get(field) is None:
            raise SystemExit(f"target {name} has no field {field}")
    work_dir = os.environ.get("GHIDRA_PROJECT") or REPO / row["work_dir"]
    daemon_max_heap = row.get("daemon_max_heap")
    settings = (
        row["project_name"],
        row["program_name"],
        (REPO / row["snapshot_dir"]).expanduser().resolve(),
        Path(work_dir).expanduser().resolve(),
        (REPO / "projects").resolve(),
        daemon_max_heap if daemon_max_heap is not None else "",
    )
    # NUL framing keeps spaces and shell syntax as data, including in project paths.
    fields = [os.fsencode(str(value)) for value in settings]
    if any(b"\0" in field for field in fields):
        raise SystemExit(f"target {name} has an invalid NUL in its wrapper settings")
    sys.stdout.buffer.write(b"\0".join(fields) + b"\0")


def main() -> int:
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("target", nargs="?")
    ap.add_argument("--list", action="store_true", help="list configured analysis targets")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--field")
    ap.add_argument("--wrapper-settings", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--analyzer-headless-args", choices=("pre", "post"))
    args=ap.parse_args()
    if args.list:
        obj=load()
        rows=[{"name":name, **row} for name,row in obj["targets"].items()]
        if args.json: print(json.dumps(rows,indent=2,sort_keys=True))
        else:
            for row in rows:
                print(f"{row['name']}\t{row['status']}\t{row['vehicle']}\t{row['software_id']}")
        return 0
    if args.analyzer_headless_args:
        headless_args = analyzer_headless_args(args.target, args.analyzer_headless_args)
        if headless_args:
            print(*headless_args, sep="\n")
        return 0
    name,row=target(args.target)
    if args.wrapper_settings:
        _write_wrapper_settings(name, row)
        return 0
    if args.field:
        value=row.get(args.field)
        if value is None: raise SystemExit(f"target {name} has no field {args.field}")
        print(value); return 0
    print(json.dumps({"name":name, **row},indent=2,sort_keys=True))
    return 0
if __name__ == "__main__": raise SystemExit(main())
