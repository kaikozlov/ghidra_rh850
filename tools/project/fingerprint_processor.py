#!/usr/bin/env python3
"""Fingerprint the vendored Renesas_v850 languages and processor analyzers."""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections.abc import Iterable
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
VENDOR = ROOT / "ghidra" / "ghidra_v850"
LANG = VENDOR / "data" / "languages"
PATTERNS = VENDOR / "data" / "patterns"

SOURCE_GROUPS = (
    (LANG, (
        "*.slaspec",
        "*.sinc",
        "*.cspec",
        "*.pspec",
        "*.ldefs",
        "*.opinion",
        "*.dwarf",
        "*.xml",
    )),
    (PATTERNS, ("*.xml",)),
    (VENDOR / "data" / "manuals", ("*.idx",)),
    (VENDOR / "data" / "arithmetic", ("*.json",)),
    (VENDOR / "src" / "main" / "java", ("**/*.java",)),
)
META_FILES = (
    VENDOR / "extension.properties",
    VENDOR / "Module.manifest",
    VENDOR / "PROVENANCE.json",
    ROOT / "tools" / "project" / "build_compiler_policy_specs.py",
    ROOT / "tools" / "testing" / "processor" / "build_v850_arithmetic_reference_templates.py",
)

# Hash the runtime sources as concatenated bytes, in this order. The installer
# publishes this digest; warm cache checks must use exactly the same inputs.
P1ME_RUNTIME_SOURCES = (
    "ghidra/runtime-patches/build_coherent_slab.sh",
    "ghidra/runtime-patches/ghidra-12.2-coherent-slab.patch",
    "ghidra/runtime-patches/build_windowgraph_runner.sh",
    "ghidra/runtime-patches/windowgraph/windowgraph-abi.h",
    "ghidra/runtime-patches/windowgraph/windowgraph-runner.c",
    "tools/lib/ghidra_p1me_runtime.sh",
)


def _sha256_joined(paths: Iterable[Path]) -> str:
    digest = hashlib.sha256()
    for path in paths:
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1 << 20), b""):
                digest.update(chunk)
    return digest.hexdigest()


def sha256_file(path: Path) -> str:
    return _sha256_joined((path,))


def _p1me_runtime_source_sha256() -> str:
    return _sha256_joined(ROOT / relative for relative in P1ME_RUNTIME_SOURCES)


def _check_cached_runtime(
    application_properties: str,
    symbols_source_sha: str,
    symbols_class: str,
    symbols_class_sha: str,
    slab_class: str,
    slab_class_sha: str,
    runtime_source_sha: str,
) -> bool:
    # Match the installer's exact `awk -F=` application.version field.
    versions = []
    for line in Path(application_properties).read_bytes().split(b"\n"):
        key, _, value = line.partition(b"=")
        if key == b"application.version":
            versions.append(value.partition(b"=")[0])
    if b"\n".join(versions).rstrip(b"\n") != b"12.2":
        return False
    files = (
        (ROOT / "ghidra/runtime-patches/src/ghidra/pcode/exec/SymbolsCache.java", symbols_source_sha),
        (Path(symbols_class), symbols_class_sha),
        (Path(slab_class), slab_class_sha),
    )
    return (
        all(sha256_file(path) == expected for path, expected in files)
        and _p1me_runtime_source_sha256() == runtime_source_sha
    )


def collect_sources() -> dict[str, str]:
    files: dict[str, str] = {}
    for directory, patterns in SOURCE_GROUPS:
        for pattern in patterns:
            for path in sorted(directory.glob(pattern)):
                rel = path.relative_to(ROOT).as_posix()
                files[rel] = sha256_file(path)
    for path in META_FILES:
        if path.is_file():
            rel = path.relative_to(ROOT).as_posix()
            files[rel] = sha256_file(path)
    return files


def collect_compiled(sla: Path) -> dict[str, str]:
    extension = sla.parent.parent.parent
    artifacts = [
        extension / "data" / "languages" / f"{source.stem}.sla"
        for source in sorted(LANG.glob("*.slaspec"))
    ]
    if any((VENDOR / "src" / "main" / "java").rglob("*.java")):
        artifacts.append(extension / "lib" / "Renesas_v850.jar")
    for pattern in ("*.cspec", "*.ldefs", "*.pspec", "*.opinion", "*.dwarf", "*.xml"):
        artifacts.extend(sorted((extension / "data" / "languages").glob(pattern)))
    artifacts.extend(sorted((extension / "data" / "patterns").glob("*.xml")))
    artifacts.extend(sorted((extension / "data" / "manuals").glob("*.idx")))
    artifacts.extend(sorted((extension / "data" / "arithmetic").glob("*.json")))
    return {
        path.relative_to(extension).as_posix(): sha256_file(path)
        for path in artifacts
    }


def build_manifest(
    *,
    ghidra_version: str | None = None,
    cli_version: str | None = None,
    compiled_files: dict[str, str] | None = None,
) -> dict[str, object]:
    files = collect_sources()
    ordered = sorted(files.items())
    aggregate = hashlib.sha256()
    for rel, digest in ordered:
        aggregate.update(rel.encode())
        aggregate.update(b"\0")
        aggregate.update(digest.encode())
        aggregate.update(b"\0")
    return {
        "schema_version": 2,
        "language_id": "v850e3:LE:32:default",
        "source_fingerprint": aggregate.hexdigest(),
        "files": dict(ordered),
        "ghidra_version": ghidra_version,
        "ghidra_cli_version": cli_version,
        "compiled_files": compiled_files,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", type=Path, help="Write manifest JSON to this path")
    parser.add_argument("--expect", type=Path, help="Compare against an existing manifest")
    parser.add_argument(
        "--source-only",
        action="store_true",
        help="With --expect, compare source files only (for Ghidra-free work-project checks)",
    )
    parser.add_argument("--ghidra-version")
    parser.add_argument("--cli-version")
    parser.add_argument("--sla", type=Path, help="Compiled v850e3.sla in the built extension to fingerprint")
    parser.add_argument("--p1me-runtime-source-sha256", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--check-cached-runtime", nargs=7, help=argparse.SUPPRESS)
    args = parser.parse_args()

    if args.source_only and not args.expect:
        parser.error("--source-only requires --expect")

    if args.p1me_runtime_source_sha256:
        print(_p1me_runtime_source_sha256())
        return 0

    if args.check_cached_runtime is not None:
        try:
            current = _check_cached_runtime(*args.check_cached_runtime)
        except OSError as exc:
            print(f"ERROR: cannot read Ghidra runtime cache inputs: {exc}", file=sys.stderr)
            return 1
        if not current:
            print("ERROR: installed Ghidra runtime does not match processor cache", file=sys.stderr)
            return 1
        if not args.expect:
            return 0

    manifest = build_manifest(
        ghidra_version=args.ghidra_version,
        cli_version=args.cli_version,
        compiled_files=collect_compiled(args.sla) if args.sla else None,
    )

    if args.expect:
        expected = json.loads(args.expect.read_text())
        fields = ["schema_version", "language_id", "source_fingerprint", "files"]
        if not args.source_only:
            missing = []
            if args.sla is None:
                missing.append("--sla")
            if args.ghidra_version is None:
                missing.append("--ghidra-version")
            if args.cli_version is None:
                missing.append("--cli-version")
            if missing:
                print(
                    "ERROR: full manifest verification requires " + ", ".join(missing),
                    file=sys.stderr,
                )
                return 2
            fields.extend(["ghidra_version", "ghidra_cli_version", "compiled_files"])

        mismatches = [
            field for field in fields if expected.get(field) != manifest.get(field)
        ]
        if mismatches:
            print("ERROR: processor manifest mismatch", file=sys.stderr)
            for field in mismatches:
                print(
                    f"  {field}: expected={expected.get(field)!r} "
                    f"actual={manifest.get(field)!r}",
                    file=sys.stderr,
                )
            return 1
        mode = "source" if args.source_only else "full"
        print(
            f"[PASS] {mode} processor manifest == {manifest['source_fingerprint']}"
        )

    if args.write or not args.expect:
        text = json.dumps(manifest, indent=2, sort_keys=True) + "\n"
        if args.write:
            args.write.parent.mkdir(parents=True, exist_ok=True)
            args.write.write_text(text)
            print(f"Wrote {args.write}")
        else:
            sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
