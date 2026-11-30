"""Inspect the Camry reconstruction and run conversion and oracle workflows."""
from __future__ import annotations

import argparse
import json
import sys

from tools import REPO_ROOT

from . import corpus, sources, tree



def cmd_status(_args: argparse.Namespace) -> int:
    symbols = tree.load_symbols()
    report = tree.image_summary(symbols)
    rows = tree.load_matched()
    named = sum(1 for row in symbols if not row["name"].startswith("FUN_"))
    report["named_functions"] = named
    report["equivalent_functions"] = sum(1 for row in rows if row["status"] == "equivalent")
    report["byte_matched_functions"] = sum(1 for row in rows if row["status"] == "byte-matched")
    report["converted_functions"] = sum(1 for row in rows if row["status"] == "converted")
    report["unconvertible_functions"] = sum(1 for row in rows if row["status"] == "unconvertible")
    print(json.dumps(report, indent=2))
    return 0


def cmd_symbols(args: argparse.Namespace) -> int:
    tracked = tree.load_symbols()
    projected = tree.load_corpus_symbols()
    if args.write:
        if tracked != projected:
            rows = "".join(json.dumps(row, separators=(",", ":")) + "\n" for row in projected)
            tree.SYMBOLS_FILE.write_text(rows, encoding="utf-8")
        state = "rewritten" if tracked != projected else "unchanged"
        print(f"{tree.SYMBOLS_FILE.relative_to(REPO_ROOT)}: {len(projected)} functions, {state}")
        return 0
    tracked_by = {row["addr"]: row for row in tracked}
    projected_by = {row["addr"]: row for row in projected}
    for addr, row in projected_by.items():
        if addr not in tracked_by:
            print(f"missing from symbols.jsonl: {addr} {row['name']}", file=sys.stderr)
        elif tracked_by[addr] != row:
            fields = ", ".join(f"{key} {tracked_by[addr].get(key)!r} -> {row[key]!r}" for key in row if tracked_by[addr].get(key) != row[key])
            print(f"differs from the corpus: {addr} {row['name']}: {fields}", file=sys.stderr)
    for addr, row in tracked_by.items():
        if addr not in projected_by:
            print(f"not in the corpus: {addr} {row['name']}", file=sys.stderr)
    if tracked != projected:
        print("symbols.jsonl is not the decompiler corpus projection; run tools/toyota decomp symbols --write", file=sys.stderr)
        return 1
    print(f"symbols.jsonl projects the corpus: {len(tracked)} functions")
    return 0


def cmd_oracle(_args: argparse.Namespace) -> int:
    from .oracle import run_oracles

    return run_oracles()


def cmd_lift(args: argparse.Namespace) -> int:
    from .lifting.workflow import run

    return run(args.operation)


def cmd_source(args: argparse.Namespace) -> int:
    status = 0
    printed = False
    for result in sources.locate_sources(args.queries):
        if isinstance(result, str):
            sys.stdout.flush()
            print(result, file=sys.stderr)
            status = 1
            continue
        if printed:
            print()
        symbol = result.symbol
        address = symbol["addr"]
        context = ""
        if result.pc is not None:
            offset = result.pc - int(address, 16)
            context = f" (PC {result.pc:#010x}, offset {offset:+#x})"
        print(f"/* {tree.TARGET}: {symbol['name']} @ {address}{context}")
        print(f" * {result.path.relative_to(REPO_ROOT)} */")
        print(result.body, end="")
        printed = True
    return status


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="toyota decomp", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    status = sub.add_parser("status", help="print image and matched-function counts")
    status.set_defaults(func=cmd_status)
    source = sub.add_parser("source", help="show the effective reconstructed C and its source path")
    source.add_argument(
        "queries", nargs="+", metavar="QUERY",
        help="exact canonical function name, hexadecimal entry address, or contained PC",
    )
    source.set_defaults(func=cmd_source)
    corpus_parser = sub.add_parser("corpus", help="compile every decompiler body and rank the failures")
    corpus_parser.set_defaults(func=corpus.cmd_corpus)
    oracle = sub.add_parser(
        "oracle",
        help="compare converted leaves with original bytes and mark only agreements",
    )
    oracle.set_defaults(func=cmd_oracle)
    lift = sub.add_parser("lift", help="report, emit, or oracle-check instruction lifts")
    lift.add_argument("operation", choices=("report", "emit", "check"))
    lift.set_defaults(func=cmd_lift)
    symbols = sub.add_parser("symbols", help="check symbols.jsonl against the decompiler corpus")
    symbols.add_argument("--write", action="store_true", help="regenerate symbols.jsonl from the corpus")
    symbols.set_defaults(func=cmd_symbols)
    args = parser.parse_args(argv)
    return args.func(args)
