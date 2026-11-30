# Workflow: opening, verifying, and rebuilding the Ghidra project

This is the operating manual for the Ghidra side of the repository. For what
the firmware *is*, see [OVERVIEW.md](OVERVIEW.md).

## Prerequisites

- [Astral UV](https://docs.astral.sh/uv/) for the locked Python environment.
- Ghidra **12.2** and a full **JDK 25+**. `tools/project/resolve_ghidra_home.sh`
  finds Ghidra through `GHIDRA_HOME`, Homebrew's `ghidra` formula, then
  `${XDG_DATA_HOME:-~/.local/share}/ghidra/ghidra_12.2_PUBLIC` on Linux
  (unzip the `ghidra_12.2_PUBLIC_*.zip` release there).
- Rust `ghidra` CLI **0.2.1** (`ghidra doctor` must pass). The CLI source is
  **vendored in-tree** at `ghidra/ghidra-cli/` (fork of
  `akiselev/ghidra-cli`). Run `make ghidra-cli` to build it into
  `build/cache/ghidra-cli/` (needs a Rust/cargo toolchain; when the vendored
  binary is missing or stale, the tool wrappers rebuild it automatically when
  cargo is available); the repo's tool scripts automatically prefer the
  vendored build over any `ghidra` on `PATH`. See
  `ghidra/ghidra-cli/README.md` and `PROVENANCE.json`. Use
  `make test-ghidra-cli` for the complete portable CLI compile/unit gate.
- The Renesas v850/RH850 processor module, **vendored in-tree** at
  `ghidra/ghidra_v850/` (fork of `esaulenka/ghidra_v850` at commit
  `14c1b5be32b8ec741ee626c8bca9885c58f7a473`; see
  `ghidra/ghidra_v850/README.md` and `PROVENANCE.json`).
- Docker for target-native RH850 payload compilation/execution testing — only
  the `tools/rh850` workflows need it; read-only Ghidra analysis does not.
  The invoking user needs access to the Docker socket (on Linux, membership in
  the `docker` group).
  The single pinned GNU toolchain and compiled-in V850/RH850 GDB simulator are
  exposed through `tools/rh850`. On a clean machine run
  `tools/rh850 toolchain build`, then `tools/rh850 toolchain doctor` and
  `tools/rh850 toolchain self-test`. There is no compiler-profile selection or
  image override. See
  [RH850 build and execution testing](tooling/rh850-build-and-sim.md).
The release archive ships natives for `linux_x86_64` and `win_x86_64` only.
On macOS and Linux arm64, build the native components after installing or
upgrading Ghidra (uses the host C/C++ toolchain):

```bash
GHIDRA_HOME="$(tools/project/resolve_ghidra_home.sh)"
"$GHIDRA_HOME/support/gradle/gradlew" -p "$GHIDRA_HOME/support/gradle" buildNatives
```

This is Ghidra's supplied native build procedure; it installs the decompiler
under the installation's module `build/os/<platform>/` directories. The
repository's processor and Findcrypt extensions remain isolated below
`build/cache/`.

There is no separate processor install step. `tools/project/install_v850_extension.sh` (invoked
by `make verify-sleigh` and every project rebuild) compiles the vendored
`.slaspec` sources from a disposable copy under `build/cache/processor-extension-src/`
and installs into an isolated Ghidra user-home under `build/cache/ghidra-home/`,
selected with `-Duser.home` and `-Dapplication.settingsdir` so every host OS
loads the same `Library/ghidra/ghidra_12.2_PUBLIC/Extensions` layout. It does
**not** generate files in the vendored tree or mutate
`$GHIDRA_HOME/Ghidra/Extensions`.

The default compiler is **GHS MULTI** (`default`,
`data/languages/v850_ghs.cspec`): r6–r9 arguments, r10/r10:r11 scalar returns,
callee-saved r20–r29 and volatile r30/ep, plus `__interrupt`. The plugin also
provides old-V850 GCC (`gcc`) and CC-RH (`ccrh`) compiler specs. Compiler choice
is separate from architectural language and target-specific GP/TP context.
Processor evidence and implementation boundaries:
[tooling/processor-module-audit.md](tooling/processor-module-audit.md).

### Compiler and register-analysis policy

`V850RegisterAnalyzer` exposes `Fixed CTBP value`, `Fixed GP value`,
`Fixed TP value` and `Fixed EP value` in its analysis options. Empty values
preserve supplied context and permit instruction-flow recovery; a hexadecimal
value explicitly seeds function entries. Clearing a seed restores only the
analyzer-owned context.

`Callee-save policy registers` controls `{ep, gp, tp, r2}`. Empty keeps the
selected compiler ABI; `none` makes all four volatile; a comma/space-separated
subset preserves exactly those registers. Installation derives native compiler
variants such as `default-callee-ep_gp_tp`. These change both direct and
unresolved indirect-call contracts without changing argument/return placement.

`Recover CALLT targets` resolves CTBP-relative halfword tables from agreeing
dataflow observations, including zero offsets. The normal
`Trust values read from writable memory` option controls writable tables;
unproven conditional CTBP joins do not produce speculative functions or calls.

## Python tooling

Run `uv sync --locked` to install the checkout in editable mode with its locked
dependencies. Public commands under `tools/` select this environment themselves.
For implementation-level use, run modules from the repository:

```bash
uv run --locked python -m tools.project.analysis_target --list
```

Python modules import through `tools.<subsystem>` and use `tools.REPO_ROOT` for
repository-owned files. Command-line input/output paths remain relative to the
caller's working directory unless the command explicitly documents otherwise.
`tools/artifact regen` and `tools/toyota` capability dispatch retain their existing
repository-root working directory; pass absolute paths for inputs outside the checkout.

### Offline openpilot route decoding

Use this repository's locked Python environment. `--openpilot-root` selects
the Cereal schema from a local openpilot checkout; it does not select an
interpreter. The reader accepts local plain, zstd, and bzip2 rlog segments.

To see which events occurred and which fields the schema defines, run
`tools/toyota route inspect RLOG --openpilot-root CHECKOUT [--event EVENT [--field FIELD]]`.
A defined event can have zero occurrences. An undefined field is an error.

```bash
# 2026-09-30 VMC status corpus pipeline (paths below are the documented example)
UV="uv run --locked"
$UV python -m tools.targets.camry.analysis.extract_camry_20260930_vmc_corpus \
  --logs-root ~/dev/inspect/logs --openpilot-root ../kai-openpilot \
  --output-dir build/cache/camry_20260930_vmc_corpus
$UV python -m tools.targets.camry.analysis.join_camry_20260930_vmc_corpus \
  --corpus-dir build/cache/camry_20260930_vmc_corpus
$UV python -m tools.targets.camry.analysis.analyze_camry_20260930_vmc_status \
  --corpus-dir build/cache/camry_20260930_vmc_corpus \
  --output-dir data/generated/camry_20260930_vmc_status
# Optional rendering step (requires matplotlib)
$UV python -m tools.targets.camry.analysis.plot_camry_20260930_vmc_status \
  --corpus-dir build/cache/camry_20260930_vmc_corpus \
  --output-dir data/generated/camry_20260930_vmc_status
```

- Supply a checkout containing `cereal/log.capnp` or `openpilot/cereal/log.capnp`,
  including its opendbc schemas when the selected Cereal version imports them.
- Extraction/join intermediates are git-ignored caches under
  `build/cache/…`; only compact summaries under `data/generated/…` are
  committed. `--corpus-dir` explicitly accepts an existing extraction
  directory (for example `/tmp/tss3_vmc_corpus`) to reuse or analyze one
  extracted elsewhere.
- Joining and analysis use the repository's NumPy; they need no schema checkout.
- Modules accept narrowing flags such as `--routes`, `--primary`, `--missing`,
  and `--inventory` (see each module's `--help`) instead of any new wrapper
  script.

The F33 B6/gate reconciliation uses the same offline reader:

```bash
uv run --locked python \
  -m tools.targets.camry.analysis.analyze_camry_f33_b6_gate_log_reconciliation \
  --openpilot-root ../kai-openpilot
```

Supply `--log-root` when the retained corpus is elsewhere. Keep reader corruption
warnings with results: the decoder can return the valid prefix of a segment.

### Gear and READY evidence

Regenerate the controlled Camry selector evidence without external inputs:

```bash
tools/artifact regen camry_2026_ready_gear
tools/test plan camry_2026_engagement
tools/test camry_2026_engagement
```

With the installed GTS+ corpus, also check the original meter dictionary and
individual indicator bits against the observed Camry values:

```bash
tools/artifact regen camry_2026_ready_gear -- --check-gts
tools/gts did Meter_P5 0x2931 --json
```

`--check-gts` prints database identities and synthetic diagnostic decode results;
it does not add an external dependency to the tracked capture artifact.
Use `--gtsplus-root PATH` after `--` to select another installed corpus.
This check compares meanings; it does not equate diagnostic byte offsets with
CAN byte offsets or establish ECU runtime support.

The Corolla reducers use the same environment for the all-source gear/READY census:

```bash
uv run --locked python \
  -m tools.targets.corolla.extract.extract_corolla_2023_public_route_opendbc_evidence \
  --openpilot-root ../kai-openpilot \
  --rlog REFERENCE/public_route_corolla_2023_segment0_rlog.zst --gear-audit
uv run --locked python \
  -m tools.targets.corolla.extract.extract_span_2025_discord_rlog_opendbc_evidence \
  --openpilot-root ../kai-openpilot --gear-audit
```

These commands print identity-bound JSON without replacing the default route
artifacts. The census retains `can`/`sendcan`, original sources, DLCs, received
traffic versus echoes, and per-source denominators. It does not filter to the
port's configured bus or require an eight-byte payload to count an ID.
The public-route rlog is an explicitly external input; Span's rlog is tracked.
Neither source numbering nor `harnessStatus=flipped` establishes a physical repin.
Conclusions belong in the [Camry report](variants/camry-2026-live-baseline.md#83-generation-native-0x3bf-gear-indication)
and [Corolla report](variants/corolla-h-f-openpilot-state-bridge.md).

## Build workspace contract

`build/` is ignored **workspace state**. A
clean clone must be able to run `make verify` and `make verify-full` without any
pre-existing build files. If a deterministic/core verifier needs bytes or compact
facts, promote them to a tracked location (`community/`, `data/`, `tsk/.../audited/`, etc.)
and bind their provenance there instead of reading an ignored file.

Only five top-level namespaces are valid:

- `build/cache/` — expensive reproducible caches: vendored CLI binary, its Cargo
  target directory, isolated Ghidra home/extensions, and toolchain material. Safe
  to delete, expensive to rebuild. Vendored source trees remain source-only.
- `build/work/` — mutable persistent workspaces: live Ghidra projects, disposable
  target projects, and full decompiler corpora used while promoting compact evidence.
- `build/out/` — reproducible reviewable outputs that are not yet promoted: reports,
  manifests, rebuilt shellcode, pseudocode, inventories.
- `build/logs/` — execution logs.
- `build/tmp/` — short-lived intermediates.

Use `make build-status` to see category sizes and any legacy pre-layout
entries. `make clean-build` removes only `logs/` and `tmp/`; deleting `work/` or
`cache/` requires the explicit `tools/project/build_layout.py clean ... --force` path,
and destructive layout operations are restricted to this repository's own
`build/` root. `work/` and `cache/` cleanup refuse to run while an RH850 Ghidra
daemon is active.

Live-project assertions are `local` verification suites. Core verification uses
tracked firmware/evidence only; external proprietary/public source trees are
owned through explicit `requires_external` gates rather than `REFERENCE/` paths.

### Artifact, target, and repository-memory discovery

Use `tools/artifact list/show` to find declared producers and consumer references.
Preview the exact invocation with `tools/artifact regen ARTIFACT --dry-run`.
Regeneration requires a declared output or registered corpus; a reader cannot
be selected as a producer. Use `--producer` to choose between declared owners.

Use `tools/know QUERY` to locate an owning report, artifact, or verification suite. It searches maintained documentation, the artifact catalog, and the suite registry. Follow the returned report's evidence sources for the actual conclusion.

Use `tools/gtarget list` / `tools/gtarget show TARGET` before target-specific work. `data/analysis_targets.json` owns registered image identities, work/snapshot/corpus paths, function seeds, and target-specific rebuild stage scripts. The generic target rebuild/snapshot drivers consume those fields and intentionally contain no Camry-specific path/profile switch.

`AddDataFlash.java` and `AddExtendedUser.java` take
`<image-path> <baseHex> <sizeHex>` from the selected target's registry fields.
Image sizes are target-specific; DataFlash presence does not imply a 1 MiB
P1M-E CodeFlash image.

### External software corpus layout

Proprietary software distributions used as reverse-engineering inputs live only
under ignored `software/` corpus roots:

```text
software/Techstream/v18/       # Techstream V18 distribution
software/Techstream/gtsplus/   # current GTS+ distribution and local PE reconstructions
software/Techstream/cuw/       # Toyota CUW specimen corpus
software/Renesas/              # Renesas Flash Programmer distribution and CC-RH compiler docs
```

Tracked source identities/provenance live under `software/locks/`. Our analysis
products remain normal repository content under `tools/`, `tests/`, `docs/`, and
`data/generated/`. Never commit a vendor archive, DLL/EXE, calibration package,
or reconstructed near-copy of one simply to make a verifier portable. Portable
verification consumes the tracked derived evidence; `local` / `required-external`
verification rechecks it against the ignored source corpus.

For the diagnostic execution model's GTS+ continuity census, use a case-insensitive
view of the locked vendor files: the database uses `.Dll` spellings for vendor
`.dll` filenames.

## The durability trap (read this first)

The `ghidra` CLI runs a long-lived bridge (TCP server inside Ghidra) that keeps
the program **in memory**. Edits from `analyze` / `script run` are **not
durable on disk until the daemon shuts down cleanly**.

1. **Always `stop` before copying, staging, or committing the working project.**
   `ghidra ... stop` triggers the teardown commit that writes the durable
   snapshot. Copying or `git add` while a daemon runs captures an empty/stale
   DB. If a fresh daemon opens the project and reports 0 functions, this is
   why — `stop`, then re-copy.
2. **Ordinary repository commits may proceed while a daemon is running.** Live
   projects and their transient `.lock` / `*.lock~` / `tmp*` files are confined
   to git-ignored `build/` state. Before promoting a working project, stop that
   project's daemon and verify it is gone. Use the global
   `pgrep -f 'AnalyzeHeadless.*rh850'` check only when promoting multiple/default
   projects whose ownership is ambiguous.
3. **Opening compacts the DB** (`db.N.gbf` → `db.N+1`) on each clean stop.
   Harmless and expected; don't be alarmed the filename changes. It is also
   why the committed snapshot must never be daemon-opened.
4. **The `analyze` command's save is silently swallowed** by the bridge
   (the teardown commit races the JVM kill). Treat `stop` as the only reliable
   persist. For a guaranteed-durable rebuild, use a `tools/project/run_headless`
   `-process -commit` one-shot instead of the daemon.
   The persistent bridge itself owns an outer Ghidra transaction, so direct
   in-bridge `program save` is not an authoritative persistence boundary. Clean
   `stop` is authoritative. The vendored `script run --save` and compatibility
   `stop --save` spellings therefore persist by clean bridge teardown rather than
   calling `Program.save()` inside that transaction. One-shot headless jobs that
   need an explicit commit use `tools/project/run_headless ... -commit` instead.

## Working copy vs. committed snapshot

Every committed Ghidra snapshot lives in one namespace: `projects/<target>/`.
The snapshots store `.gpr.snapshot` / `.rep.snapshot` non-live names that raw
Ghidra cannot recognize, and `tools/g` / `run_headless` refuse the entire
committed `projects/` tree. All interactive work happens under registered,
gitignored `build/work/` paths. `data/analysis_targets.json` owns the target
priority and paths; the current default/primary target is the 2026 Camry F33.
Per-target analyzer choices are recorded in `data/analysis_targets.json` under `analyzer_options` and replayed by the deterministic rebuild before every analysis pass.

- `make work-project` — materialize the registry-default Camry working project;
  add `TARGET=<target>` to select another registered target.
- `make rebuild-project` — fresh from-scratch rebuild using the selected target's
  registered rebuild path. Sienna selects its specialized rebuild script.
- `make verify-project-parity` — export the selected live project and compare it
  byte-for-byte to that target's tracked normalized inventory baseline.
- `make generate-decompiler-corpus` — regenerate the selected target's canonical
  corpus only after live inventory parity succeeds.
- `make snapshot-project` — the **only** path that promotes the selected working
  project into its committed non-live snapshot. First staged-target promotions
  require `PARITY_PROJECT_DIR` from an independent rebuild; later promotions
  compare directly to the tracked target baseline.
- `make finalize-project` — orchestrated end-of-session promotion: stops the
  selected target daemon, then promotes. The legacy Sienna orchestration
  verifies the working project, invokes the snapshot path, and prints the
  staged project diff summary; staged targets invoke the snapshot path directly
  (registry baseline parity, or first-promotion two-build parity, followed by
  canonical corpus regeneration, snapshot pack/validate, and git staging).

Mutation markers are project-affine records under
`build/work/ghidra-session-dirty/`; each records the canonical working-project path.
`GHIDRA_PROJECT=/path/to/build-copy tools/g ...` therefore cannot mark or clear
another working project, and finalization propagates its `PROJECT_DIR` to the
daemon stop and snapshot steps. Markers warn about mutation-capable commands.

## Opening the working project

`tools/g` validates the cached processor extension, Java options, and fingerprint.
Concurrent callers share one rebuild when the cache is missing or stale. A
warm lookup takes no install lock. You do not need to source
`build/cache/ghidra-processor.env`.

```bash
# Default / primary Camry F33
make work-project
tools/g decompile 0x4e848
tools/pseudo 0x4e848

# Explicit legacy Sienna
make work-project TARGET=sienna-8965B4512000
tools/gtarget sienna-8965B4512000 decompile 0x8db22

# Generic explicit-target spelling
tools/gtarget camry-8965F3307000 x-ref to 0xfebe66a8
```

Analysis commands default to compact text, including through pipes. Request `--json`
when a script parses stdout, or `--pretty` for indented JSON. The built-in page
size is 50; saved `default_limit` values remain effective and
`GHIDRA_CLI_DEFAULT_LIMIT` overrides them. Use explicit `--limit 0` for a complete
list. Truncation notices go to stderr.

```bash
tools/g function list --filter 'name~secoc' --sort=-size --fields address,name --limit 20
tools/g function list --json --limit 0
tools/g stats --json
```

[Output and query options](../ghidra/ghidra-cli/docs/output-format.md) covers
formats, pagination, field selection, and configuration.

`tools/g script python 'print(currentProgram.getName())'` runs on the open
program using the repository's uv environment (`uv sync --locked`). New bridges
enable Python automatically; an existing Java-only bridge needs one clean
`tools/g stop` first. See [inline scripts](../ghidra/ghidra-cli/README.md#inline-ghidra-scripts).
Both Python and Java scripts can modify the program; `batch --read-only` rejects them.

`tools/pe import FILE` queues behind other imports into the same PE project.
Different `PE_PROJECT` names can import concurrently. A live bridge must
release the project first: run the `tools/pe stop` command printed by the
importer, then retry. Imports never stop a user's bridge.

Use `tools/g inspect ADDR` for the function and its call sites. Select other
sections explicitly, or request every section with `--all`.

```bash
# Both addresses are Camry F33 functions in the default working project; two or
# more targets return an ordered aggregate.
tools/g inspect 0x8549e 0x4e848 --decompile --callees --disasm 40

# Exact refs-to census, unique containing functions, and owner decompilations.
tools/g x-ref trace-to 0xfebe5504 --disasm 20

# No temporary batch file; every command is parsed and checked before command 1 runs.
printf 'stats\nquery functions --count\n' | tools/g batch --read-only -
```

`inspect` and `x-ref trace-to` accept at most 20 targets/source functions by
default; `batch` accepts 100 commands. Exceeding these scope bounds fails the
command. Raise them with `--max-targets`, `--max-functions`, or `--max-commands`.
Reference and call lists inside an inspection obey `--limit`; `--disasm N`
sets the instruction count. Reference tracing retains its complete reference/owner census. Multi-target inspection resolves every target
before decompiling any of them.

`batch` returns a JSON envelope and applies each command's query options.
`batch --read-only` preflights the complete batch and rejects mutation-capable
commands, nested batches, lifecycle operations, and executable scripts before
its first command. Ordinary batches can mutate the project, so `tools/g` marks
the working session potentially mutated.

If you re-run `analyze` or any `script run` and want to keep the result in the
working copy, run `tools/g stop` afterward. To promote a finished working copy
into the committed snapshot, run `make finalize-project` for the selected target
(daemon stop, target-specific verification, and snapshot promotion).

After editing a Java script used by a persistent bridge, cleanly stop the
relevant target bridge before verifying the changed behavior. A loaded script
can retain the previous implementation even after its source changes:
`tools/gtarget camry-8965F3307000 stop`. The next command starts a fresh runtime.
This reload is distinct from rebuilding or promoting the working database.

### Persistent mechanical annotations (legacy Sienna ledger)

Simple function renames, data labels, and listing comments for the legacy Sienna
image live in the tracked `data/annotations/annotation_ledger.jsonl` ledger and
are edited through `tools/annotations`; `apply` replays the ledger into the
registered Sienna working project (`build/work/project`), then cleanly stops and
persists:

```bash
tools/annotations add function 0x32d2 boot_memory_range_check_access --comment '...'
tools/annotations add label 0xfebef02a security_state
tools/annotations add comment 0x8db22 '...' --comment-type eol
tools/annotations apply              # replay into the registered Sienna work project, then cleanly stop/persist
```

The legacy Sienna rebuild validates and applies the complete ledger during its
annotate stage. The applier preflights the complete ledger before mutation and fails on missing
functions, symbol collisions, unmapped addresses, or malformed operations. Registered
first-class targets replay their own purpose-built seed/annotation scripts instead;
function discovery, signatures, types, overlays, and semantic recovery are never
ledger operations. See
[tooling/annotation-ledger.md](tooling/annotation-ledger.md).

## Persistent whole-image pseudocode

Every registered target has a tracked decompiler corpus at its registry
`decompiler_corpus` path. `tools/pseudo` reads the selected target's corpus and
defaults to the registry primary — the Camry F33 corpus at
`data/generated/camry-8965F3307000/decompilations.jsonl`; the legacy Sienna
corpus remains at `data/generated/decompilations.jsonl`. A corpus contains one
record for every recovered
function, including entry address, name, signature, calling convention, body
size, decompiler status, SHA-256 of the rendered C, the complete decompiled C,
and the canonical non-flow instruction/data references exported by Ghidra. The
reference graph is deliberately stored separately from the rendered C so a RAM
byte remains discoverable even when the decompiler spells it as a structured
interior field (`DAT_base._n_m_`) or a base-relative expression (`LAB_base +
offset`). Its metadata pins the exact canonical project-inventory hash,
Ghidra/program identity, and the exporter/generator source hashes.

The Corolla-H compact SecOC and nested-steering producers use
`data/targets/corolla-8965H1202000/retained_decompiler_evidence.json`.
This input retains 44 SecOC functions and 14 nested-steering functions from the
earlier compact artifacts. Each source record identifies the original artifact
and disposable corpus by path and SHA-256. Each function retains its original C,
C hash, body size, and body hash. The producer checks those hashes against
`firmware/corolla-8965H1202000/CodeFlash.bin`
(`0b47bdc1217835c839e3543e52eab40eb793650a9c159e46f6a9b365ea41a67f`).
These 58 retained functions are a subset, not either original whole-image corpus.

The supervisor external-ingress census uses the registered H corpus at
`data/generated/corolla-8965H1202000/decompilations.jsonl`.
Its parser resolves GP-relative typed pointers with their declared element sizes.
The census also consumes persisted data references independently of C rendering.
Regenerate the three compact reports and two derived SecOC reports with:

```bash
python3 -m tools.targets.corolla.extract.extract_corolla_h_b6_secoc_verification_evidence
python3 -m tools.targets.corolla.extract.extract_corolla_h_evidence extract steering-nested
python3 -m tools.targets.corolla.extract.extract_corolla_h_supervisor_external_ingress_census
python3 -m tools.targets.corolla.builders.build_corolla_h_b6_secoc_verification
python3 -m tools.targets.corolla.builders.build_corolla_h_sienna_secoc_structural_comparison
```

The current census preserves all 35 earlier references and adds nine references
from the canonical reference graph. It reports 44 references, 27 distinct signals,
and four consumers of the sole changed command-sized field, B6 signal255.
Its 101 scalar calls, 90 staging cells, 34 snapshot cells, and 303 cone functions
remain unchanged.

The H/F command-5 carrier evidence uses the same registered H corpus. Regenerate
it with:

```bash
uv run --locked python -m tools.targets.corolla.extract.extract_corolla_hf_command5_runtime_carrier_evidence
```

Use the registered corpus for broad static-analysis searches. Address
lookup accepts either a function entry or any address inside an exact body range
from the provenance-matched project inventory:

```bash
# Default target: Camry F33
tools/pseudo 0x4e848                     # function entry (did_1c05_1c0c_asic_state_information) -> pseudocode
tools/pseudo 0x4e850                     # interior address -> containing function pseudocode
tools/pseudo steering_angle --list       # search function names
tools/pseudo rdbi_0103 --all             # emit all matching pseudocode
tools/pseudo --data-ref 0xfebef02a       # canonical function-owned RAM refs despite text aliases
tools/pseudo --data-ref 0xfebe8001 --list
tools/pseudo --target sienna-8965B4512000 0x6fec   # explicit legacy-Sienna corpus lookup
# IMPORTANT: --data-ref queries references owned by recovered functions.
# References at addresses outside Ghidra's current Function.body can be absent even when the
# decompiler follows that code (the legacy-Sienna boot send-key 0x54DC is a known example).
# For exhaustive security-state writer closure, confirm with `tools/g x-ref to <address>` in a
# disposable/live project and raw disassembly.
make pseudocode                          # rebuild the ignored build/out/pseudocode/*.c view for the selected target
rg 'ICUSCMD' build/out/pseudocode
rg 'rdbi' build/out/pseudocode
```

Pass multiple names or addresses to `tools/pseudo` in the order you want them
returned. For reference lookups, repeat `--data-ref ADDRESS`. Add `--json` for
ordered `results` with a `query`, `matches`, and `error` for each input. A miss
leaves the other results intact and sets the process exit status to 1.

Use `tools/gtarget show TARGET` to find the tracked `decompiler_corpus`. For a
per-function C file, run `tools/pseudo --target TARGET --materialize`, then
`tools/pseudo --target TARGET --path QUERY`. The latter returns the verified
path from the view index; it does not construct a filename from the symbol.
Use the same `--view-dir` under `build/out/` for both commands to keep
separate target views.

### Cross-variant structural fingerprints

The Sienna/H/F structural matcher consumes tracked complete fingerprint exports:
`data/function_structural_fingerprints.jsonl` for Sienna and
`data/targets/<target>/function_structural_fingerprints.jsonl` for each Corolla.
Each JSONL starts with the actual Ghidra version, program name, executable
SHA-256, language and compiler identity, followed by every recovered function.
Schema 3 records ordered `direct_call_sites`, including repeated targets.
For schema 2 inputs, the context matcher counts one vote per distinct
`direct_call_targets` entry.
Function records include exact `body_ranges` as ordered `{space, min, max}`
objects with inclusive hexadecimal bounds. The decompiler corpora contain references and
rendered C, but lack these complete instruction and call-site records.

Export from disposable materializations of the registered snapshots without
opening working projects or touching live daemons. First inspect the registry:

```bash
tools/gtarget show sienna-8965B4512000
tools/gtarget show corolla-8965H1202000
tools/gtarget show corolla-8965F1208000
```

Run from the repository root. The disposable directory must be new; materializing
into an occupied project is rejected. Export sequentially so the wrapper's shared
processor-environment bootstrap has one owner.

```bash
set -e
mkdir -p build/work
export_root=$(mktemp -d "$PWD/build/work/structural-evidence.XXXXXX")
for spec in \
  'sienna-8965B4512000 rh850_p1me_mapped RH850_P1M-E_CodeFlash.bin data/function_structural_fingerprints.jsonl data/ghidra_project_inventory.baseline.jsonl' \
  'corolla-8965H1202000 corolla_8965H1202000 CodeFlash.bin data/targets/corolla-8965H1202000/function_structural_fingerprints.jsonl data/targets/corolla-8965H1202000/ghidra_project_inventory.baseline.jsonl' \
  'corolla-8965F1208000 corolla_8965F1208000 CodeFlash.bin data/targets/corolla-8965F1208000/function_structural_fingerprints.jsonl data/targets/corolla-8965F1208000/ghidra_project_inventory.baseline.jsonl'
do
  read -r target project program output baseline <<< "$spec"
  uv run --locked python -m tools.project.project_layout materialize \
    --snapshot-dir "projects/$target" --project-dir "$export_root/$target" \
    --project-name "$project"
  tools/project/run_headless --project-dir "$export_root/$target" \
    --project "$project" --label "structural-$target" -- \
    -process "$program" -noanalysis -readOnly \
    -postScript ExportProjectInventory.java "$export_root/$target-inventory.jsonl" \
    -postScript ExportFunctionStructuralFingerprints.java "$PWD/$output"
  uv run --locked python - "$export_root/$target-inventory.jsonl" "$baseline" <<'PY'
import json
import sys
from pathlib import Path
def graph(path):
    return [row for line in Path(path).read_text().splitlines()
            if (row := json.loads(line))["record"] not in ("bookmark", "totals")]
if graph(sys.argv[1]) != graph(sys.argv[2]):
    raise SystemExit("snapshot graph differs from registered baseline")
PY
done
for software in 8965H1202000 8965F1208000
do
  uv run --locked python -m tools.variants.match_variant_function_structure \
    --reference data/function_structural_fingerprints.jsonl \
    --target "data/targets/corolla-$software/function_structural_fingerprints.jsonl" \
    --output "data/generated/corolla_${software}_structural_function_transfer.json"
done
```

All exported non-bookmark/non-total inventory records exactly matched the
registered baselines. The snapshot exports contain 4/4/5 fewer Error bookmarks
for Sienna/H/F respectively; function identities, body ranges, memory blocks,
symbols and comments match. No analysis or project save was performed.

The Sienna export has 7,090 functions / 194,093 instructions and SHA-256
`3ca3033ab6dd711ad1aa7dca50c31d17954c58abef3128a6f3e167428d45a6fc`.
H and F each have 6,934 functions / 194,369 instructions. Their function records
are identical, but complete-file SHA-256 values differ because their executable
identities differ: H
`e7fc32a0ffa53ea4fc3a6678ff6deb5b595575c5cbd458994180dcb7ca5686a5`,
F `720339bea51973f946d82f5d32302976e3bbfa294d887caedd9b14de01a583cc`.
Each Sienna/Corolla report has 2,865 unique-shape pairs with at least eight
instructions, including 318 named pairs. The context round keeps the unique
pairs fixed; its acceptance rules and results are in the
[variant comparison](variants/toyota-eps-variant-comparison.md#libmatch-context-round).

## Task-oriented tooling discovery

Before writing a new one-file-per-surface script, check the consolidated
entry points below — several earlier one-off extractors and export wrappers are
now profiles or subcommands behind them, and new variants of the same operation
belong there rather than in a new top-level file:

| Operation | Entry point |
|---|---|
| Corolla target workflow discovery | `tools/toyota target list corolla` |
| Read-only exports from the selected working project (signals/consumers/producers/coverage/inventory) | `tools/project/export_ghidra_project.sh list` |
| Cross-variant image-bound evidence | `tools/toyota variant list` |
| Interactive GTS+ diagnostic / recorder schemas, OEM vocabulary and implementation routes | `tools/gts` |
| Maintained reports, artifacts, and verification suites | `tools/know QUERY` |

The three evidence/export runners expose a `list` discovery command. The
Corolla-H runner reports its profile inputs and tracked outputs; the
argument-driven variant runner reports mode purpose/input/selection semantics;
the exporter lists its profile names. `tools/gts` instead exposes task-shaped
subcommands such as `ecu`, `did`, `recorder`, `category` and `command`.
Start with the [schema-first workflow](tooling/gts-query-cli.md#schema-first-workflow)
to select the Data List or PCS recorder namespace before searching strings.
Use it to discover schema entries. Target tests are split into behavioral
domains and selected through stable `tools/test` suite names.
Implementation locations and capability boundaries are documented in
[tooling/README.md](tooling/README.md#task-oriented-entry-points).

### RAM-resident TSS3 build and kit workflow

`data/analysis_targets.json` registers which exact firmware targets support a
maintained RAM payload. Discover that matrix instead of selecting a
vehicle-named builder:

```bash
tools/toyota ram list
tools/toyota ram list corolla
```

The maintained payload is `tss3-request-signer`. One self-selecting payload
binary implements the four-frame classic-CAN contract for every registered
Camry, Crown, and Corolla H/F target and for the unregistered Sienna
`8965B4512000` dump. Target builds retain separate metadata
for host bus/F181 binding, but their default payload SHA-256 is identical.

The maintained helper and foreground scheduler are freestanding C:
[`tss3_request_signer_helper.c`](../tsk/ram_runtime/request_signer/tss3_request_signer_helper.c),
[`tss3_request_signer_core.h`](../tsk/ram_runtime/request_signer/tss3_request_signer_core.h),
and [`tss3_request_signer_resident.c`](../tsk/ram_runtime/request_signer/tss3_request_signer_resident.c).
The small resident `.S` entry installs the stock CPU context before any C
prologue; interrupt enable and atomic tick-bit clear remain CPU instructions.
The generated boot staging/copy shell also remains assembly.

The builder uses the pinned GCC's native byte swaps, byte bit tests, and
non-returning-frame optimization, and reserves the firmware application registers
with `-mno-app-regs`. Only `helper_entry` carries `__attribute__((long_call))`:
its GlobalRAM call uses native six-byte JARL, while nearby calls remain four bytes.
There is no global `-mlong-calls` or linker-relaxation dependency. The helper
disables loop-invariant motion: reloading constants trades four code bytes for
twelve fewer stack bytes.
It links readonly constants into the copied
code, rejects writable globals and relocations, checks C layouts against the
host config, and enforces both code-plus-fetch-guard budgets and Corolla's
reclaimed entry prefix. It also rejects missing/unbounded compiler stack reports
or summed own C frames above **0 bytes for the resident / 24 bytes for the helper
/ 288 bytes for the staging resolver**.
Metadata `stack_frames` reports bytes per C function.
Onboarding checks the resident's actual
SP at helper entry through both fallback and idle paths.
See [compiler frame handling](tooling/rh850-build-and-sim.md#non-returning-c-functions)
and [far calls](tooling/rh850-build-and-sim.md#per-callee-far-calls) for the
required toolchain rebuild and call-placement contract.

Builds retain `<stem>_debug/` with the resident/helper ELFs (DWARF source
locations, types, and CFI), disassembly, symbol/relocation listings, linker
scripts, generated config header, and raw `.su` reports. Metadata `debug`
indexes those files and the exact compiler commands; `toolchain` records the
image tag and image ID. These are offline developer artifacts: only `.text`
is extracted into the uploaded binaries. See
[source-level debugging](tooling/rh850-build-and-sim.md#c-frame-unwinding).
The poll marker aliases a compiler-owned C label once outside the loop. The
CodeFlash suite exercises fallback and idle-fast behavior using the canonical
`-Os` resident build.

The shared resident services a pending private-ring record immediately while
the foreground flag is clear; it rechecks the flag before helper entry. The
complete stock foreground schedule and tick update remain unchanged, followed
by the ordinary signer call as the fallback. The builder proves the foreground
machine shape in every registered CodeFlash image.

For a newly acquired 1-MiB EPS CodeFlash dump, use the dump-driven onboarding
command before adding registry metadata:

```bash
tools/toyota ram onboard path/to/CodeFlash.bin
```

The command resolves and reports `geometry`, selector identity, boot transition,
scheduler, RX ring and functional acceptance rule, native receive/foreground
path, signer ABI, private-memory layout, and MPU transit permission directly
from that dump. Components are reported independently as `resolved`,
`missing-or-ambiguous`, or `blocked`.

It then builds one target-independent 4-KiB authenticated payload. The staging
code scans the active 1-MiB CodeFlash for unique boot, startup, foreground, RX,
freshness, command-five, lower-CAN, diagnostic-Tx/class/resource, and
memory-layout roles and writes the resolved 33-word boot/config handoff to
retained RAM. When a role is missing or ambiguous it installs nothing and
returns to the stock boot entry it recovered; with no unique stock entry it
stays in its fail loop. No software ID, image hash, vehicle name,
controller/resource pair, lower handle, or precomputed firmware offset enters
the payload. The host resolver remains the stricter onboarding gate and records
the exact dump contract, including lower route-map and completion-path validation.

The compiled simulator ELF is reused for separate clean-process fallback and
idle executions against the supplied image. For an exact
registered target, onboarding also generates the target-neutral P1M-E scenarios
from the resolved contract and executes the staging stage itself (resolution,
install, stock return, and stranded fail loop), freshness, request
publication, native `0x777` receive→foreground, response transmit, and ICU-S
submit/input/output behavior. An otherwise compatible unregistered image
reports `not-run-unregistered-analysis-target` until exact MCU/project metadata
is registered.

The retained result contains `report.json`, the resolved contract and build
artifacts under `build/`, GNU simulator outputs under `simulation/`, and, where
registered, generated scenarios plus one P1M-E report each under `machine/`.
Commands print a short human summary by default; pass `--json` to any `ram`
subcommand for the previous full-JSON stdout (the complete report is always on
disk regardless).
These checks do not establish Panda logical-bus routing, provisioned ICU-S
cryptography, cache publication, silicon MPU enforcement, cycle timing, or
vehicle behavior; those remain registry/bench/vehicle qualification inputs.

```bash
# Build one target. Without --out, output is under build/out/ram-runtime/TARGET/.
tools/toyota ram build camry-8965F3307000
tools/toyota ram build crown-8965F3012000 --out build/out/crown-request-signer

# Package one target, or compile once and bind target metadata for every kit.
tools/toyota ram kit corolla-8965H1202000 --out EMPTY_KIT_DIRECTORY
tools/toyota ram kit all --out EMPTY_KIT_SET_DIRECTORY
```

Explicit onboarding and kit output directories must be empty. Each kit contains
the shared authenticated payload, target metadata, the common host runtime,
peer recovery, and `./tss3-request-signer`. The bundle also retains the build's
debug directory and compiler metadata; none of it is uploaded. Kits do not
contain the historical direct-B6 runtime.
`doctor` is the explicit offline integrity/environment check; no live command
runs it implicitly. `recover-peers` keeps the kit's EPS identity exact and
binds each peer restart to the F181 observed at its topology-defined address
before reset; it does not impose Camry peer part numbers. The diagnostic bus
comes from the repinned kit metadata. Every kit also carries the UI bringup
backend (`ui-bringup`, `ui-resume`, `ui-worker`, `ui-resume-warm`) and the
startup race behind one target-neutral status protocol. Runtime buses are the
shared repinned topology (Panda bus 0) for every target; kit metadata binds
per-vehicle identity, and the registry's stock bus observations stay
provenance. The manual-arm race requires the exact `06 50 03 00 32 01 F4 00` frame constructed by every registered target's bootloader.

`install` records the application F181 once before helper activation, then
waits for a successful signer request/response. It emits its result JSON and
exits with status 0 on a successful probe or 2 on a reported installation failure.
`status`, `self-test`, and the benchmarks use that request/response path directly;
post-activation EPS F181 or SID23 availability is not required.

The install JSON's `signer_session` records Panda firmware identity, safety-mode
readback, TX receipts, and `source_checkouts`. The latter records `path`, checked-out
`branch`, and full `commit` for `/data/openpilot` and its `opendbc_repo` and `panda`
submodules; `TSS3_OPENPILOT_ROOT` overrides that root. Detached HEADs have
`branch: null` and retain their commit. Missing/uninitialized checkouts or Git
failures record an `error` with null branch/commit without failing the signer
probe. An uninitialized submodule never inherits the parent repository's identity.


```bash
# signer build, metadata consumer, and host protocol
tools/test tss3_request_signer

# request signer on exact CodeFlash in the P1M-E machine: stock and staged
# boot bases, equal device activity, a tick-end request held through the
# tick's dataflash program and then signed, and an idle-window request
tools/test tss3_request_signer_lifecycle

# retained RH850 regressions: compiler ABI, device model, source-to-result
# payload tests, CodeFlash simulation, and dynamically resolved signer scenarios
# on every registered target
tools/test rh850

# ram_exec boot-identity transitions (transient F181, exact-boot handoff)
tools/test ram_exec_boot_transitions

# TSS3 startup-catch bringup (race matching, cancellation, native marker)
tools/test tss3_startup_bringup
```

Historical C7/B6 builders and the old Camry/Corolla packagers live only under
target `research/` namespaces. They are not alternate current build surfaces.

The `.c` tree is intentionally ignored; it can be reproduced from the tracked
JSONL without opening Ghidra. The JSONL is generated in one read-only headless
Ghidra pass rather than thousands of individual CLI calls.

Refresh the corpus only from a fresh rebuilt/disposable project whose exported
inventory is byte-for-byte equal to that target's tracked inventory baseline
(the registry `inventory_baseline`: e.g.
`data/targets/camry-8965F3307000/ghidra_project_inventory.baseline.jsonl` for
the default Camry, `data/ghidra_project_inventory.baseline.jsonl` for the legacy
Sienna). A project merely materialized
from the committed snapshot may carry Ghidra version-control state that
`analyzeHeadless -process` reports as hijacked, so use a fresh rebuild output:

```bash
make rebuild-project PROJECT_DIR="$PWD/build/work/corpus-rebuild"
make generate-decompiler-corpus PROJECT_DIR="$PWD/build/work/corpus-rebuild"
tools/test decompiler_corpus
```

The generator stops the selected project's daemon, exports and compares its
live inventory first, then performs the decompiler pass. Any missing function,
identity drift, timeout, failed decompilation, or empty C aborts the refresh
instead of silently publishing a partial corpus.

The evidence boundary is deliberate: **pseudocode for understanding ->
canonical persisted xrefs/dataflow for tracing -> disassembly/firmware bytes for
proof**. `--data-ref` is the preferred persisted-xref entry point for RAM state;
it avoids treating decompiler alias spelling as an address census. Decompiled C
and the exported reference graph are generated evidence.

Expected memory map after the common P1M-E device profile is applied:

```text
CodeFlash          00000000..000fffff  rx       imported user area
Extended user      01000000..01007fff  rx       architectural; unmapped when absent from dump
LocalRAM           febe0000..febfffff  rwx      PE1 view used by firmware
LocalRAM_self      fede0000..fedfffff  rwx      byte alias of LocalRAM
GlobalRAM_A        feef8000..feefffff  rwx
GlobalRAM_B        fef00000..fef07fff  rwx
DataFlash          ff200000..ff207fff  rw
SFR_FACI_ID        ffa08000..ffa0801f  rw volatile
SFR_FACI           ffa10000..ffa101ff  rw volatile
SFR_FACI_COMMAND   ffa20000..ffa20003  rw volatile
SFR_FACI_CONFIG    ffc59000..ffc590ff  rw volatile
SFR_ICUS           ffc5d000..ffc5dfff  rw volatile
SFR_CODEFLASH_ECC  ffc62000..ffc624ff  rw volatile
SFR_STAC           fff81000..fff81fff  rw volatile
SFR_RSCFD          ffd20000..ffd2ffff  rw volatile
SFR_ECM_*          ffd60000..ffd630ff  rw volatile, four mapped windows
SFR_TAUJ           ffe50000..ffe52fff  rw volatile
SFR_EIC0_31        fffeea00..fffeea3f  rw volatile
SFR_EIC            ffffb000..ffffbfff  rw volatile
```

The self Local-RAM range aliases the same physical Local RAM.
Executable flags describe architectural fetch capability; recovered MPU
permissions remain the authority for a particular runtime context. The full
high peripheral range `0xFF600000..0xFFFFFFFF` remains volatile in
`v850.pspec`, while FACI and other lower verified peripheral blocks are marked
volatile explicitly. Only evidence-backed windows are mapped: mapping every
possible SFR address makes CodeFlash immediates look like pointers and
collapses disassembly.

## Verification

Run the relevant named suite when changing executable behavior or a binary
invariant. Documentation and research notes do not need a test run.

```bash
uv sync --locked                  # one-time
tools/test                        # runs nothing; prints explicit-use guidance
tools/test <suite-or-prefix>      # run the smallest relevant suite
tools/test @exploit               # deliberate multi-suite bundle
tools/test list [query]           # discover suites
tools/test plan <selector> [...]  # preview the same deduplicated suites as a run
tools/test core                   # repository mechanics
tools/test full                   # explicit portable sweep
tools/test local                  # explicit external/live-project sweep
make verify                       # alias for core
make verify-sleigh                # SLEIGH compile + isolated install
make verify-processor             # processor fixtures + firmware-machine gate + working-project audits
make verify-project-parity        # exact working-project inventory vs baseline
```

Exercise the PCS ADU constructor interpreter and decoded field geometry with the
recovered viewer assembly:

```bash
uv run --locked python tests/techstream/verify_gtsplus_pcs_data_viewer_adu_semantics.py \
  --assembly "software/Techstream/gtsplus/gts-aux-unprotected/PCS Data Viewer/PCS Data Viewer.exe"
```

The processor fixtures cover all four language profiles. Their optional
whole-program audits remain legacy-Sienna checks:

```bash
make verify-processor TARGET=sienna-8965B4512000 PROJECT_DIR="$PWD/build/work/sienna-rebuild"
```

Camry `8965F3307000` decompilation lives in
[decomp/camry-8965F3307000](../decomp/camry-8965F3307000/README.md).
Use `tools/toyota decomp --help` to discover the reconstruction workflow.
`tools/toyota decomp status` validates the original image and symbol ranges;
it is not a C-to-RH850 byte-match check. `source NAME_OR_ADDRESS` prints canonical
reconstructed C and its owning path without requiring generated candidates.
`corpus`, `oracle`, and `lift report|emit|check` use the same dispatcher. Matched C,
source precedence, and retained-bank rollback use `tools/test camry_decomp`;
this is a local suite because uncached event timing requires Ghidra replay.

The reconstruction guide distinguishes canonical C and declarations from ignored
candidate/lift output under `build/out/targets/camry-8965F3307000/decomp/`.
Retained original-byte scenarios remain inputs. Tooling and
the reusable native runtime live in `tools/targets/camry/decomp/`; test entry
points live in `tests/targets/camry/`. Keep small source changes separate from
expensive corpus/project snapshot promotions, and promote snapshots at deliberate
reproducible checkpoints through the lifecycle below.

Semantic coverage and outside-function discovery remain the legacy Sienna CSV
pipeline. Those two generators are pinned to the Sienna work project:

```bash
make generate-semantic-coverage
make generate-function-discovery
make verify-semantic-coverage-live TARGET=sienna-8965B4512000 PROJECT_DIR="$PWD/build/work/project"
```

Both generators use the same recognizer revision during a rebuild. Each summary
records that revision and the SHA-256 of its CSV. `tools/test recognizer_revision`
checks both values for bound ledgers and prints the regeneration command on
failure. If both fields are `unbound`, the test warns without verifying
freshness.

`verification.toml` lists suites and external prerequisites. It does not
assign tests to changed files. Broad sweeps and Ghidra rebuilds are release or
diagnostic tools.

A permanent test needs a plausible failure: wrong decoding, lost data,
incorrect state transitions, malformed-input handling, or a critical binary
invariant. Assertions about prose, source spelling, copied constants, incidental
counts, or a generator's own hash do not establish those properties.

## Rebuilding the complete project from firmware

The committed split images are the only firmware inputs. Every rebuild driver
checks the selected target's registered identity — `codeflash_sha256`,
`dataflash_sha256`, sizes, and bases from `data/analysis_targets.json` — and
aborts on drift before touching a project. The hashes below are the legacy
Sienna reference pair (registry target `sienna-8965B4512000`); every first-class
target carries its own committed identities in the same registry:

```text
Sienna DataFlash  81d87b678784bb2a07b1fdcb3d43dd40767d4f5ca1b56867b6575cd652a9ecb8
Sienna CodeFlash  21140bbd65e530a9e518a3e84e20e5d85679675bc09cc724cb177bb7c76bafde
Sienna Combined   0bba74d0e443f9dd3da33e3a28c3511ec31e35e8303acef7e0117fbdc91d5a86
```

The Sienna CodeFlash input is preserved exactly as published. SECOC-044
(Sienna-scoped) recovers a
unique one-bit inconsistency at VA `0xBB1C4` (`0xA2→0x82`) whose analysis-only
reconstruction restores the existing region-1 boot CRC and repairs the local
RH850 store semantics; reconstructed CodeFlash SHA-256 is
`b6f510662c324261dac6fc1504ec77c217d2055dc099096375a91f3fcf7e9916`.
Do **not** silently patch any committed firmware input or rebuild a canonical
project from a reconstructed derivative; use reconstructions only for
explicit CRC/semantic experiments.

```bash
make rebuild-project                                  # registry-default Camry work path
make rebuild-project PROJECT_DIR="$PWD/build/work/parity-project"  # disposable alternate
make rebuild-project TARGET=sienna-8965B4512000       # legacy Sienna, specialized script
```

Rebuild destinations are deliberately constrained to dedicated directories
below `build/work/`; this keeps `--force` incapable of deleting committed or
unrelated trees. The legacy Sienna keeps its mature specialized rebuild script;
direct invocation
`tools/project/rebuild_project.sh --project-dir "$PWD/build/work/project" --force`
is the `make rebuild-project TARGET=sienna-8965B4512000` path plus forced
replacement of an existing project. Never point any rebuild at committed
`projects/`; promote only with `make snapshot-project`.

The legacy Sienna rebuild consumes the tracked diagnostic-vocabulary artifact
by default; an ignored local Techstream tree is never an implicit input. To
deliberately refresh that artifact first, pass `--refresh-diagnostic-vocabulary`
and review its tracked diff before promotion. Registered first-class target
rebuilds do not consume the vocabulary artifact.

All repository one-shot Ghidra jobs go through `tools/project/run_headless`. It owns
the isolated environment, canonical project-path guard, canonical script path,
CPU/time limits, logs, and `REPORT SCRIPT ERROR` detection. Do not duplicate a
raw `analyzeHeadless` command in another script. The canonical script path
deliberately excludes `ghidra/scripts/investigate`: including that directory was
measured to change the recovered graph by 194 functions. Deterministic exporters
used by tooling live under `ghidra/scripts/verify` instead.

### The staged rebuild analyses (do not collapse)

The legacy Sienna rebuild script uses four staged durable analysis commits plus
a separate `-noanalysis` calling-convention finalizer. Staging matters: injecting every
seed before the first analysis pass produces a different graph and does not
reproduce the committed statistics.

1. Import CodeFlash without analysis, map DataFlash with `AddDataFlash.java`,
   apply `ApplyP1MDeviceProfile.java` (LocalRAM/SFR windows, GP/TP, SFR labels
   from `data/p1m_sfr_labels.csv`), `ApplyP1MSfrTypes.java` (EIC/RSCFD/ICU-S
   overlays), `ApplyRamTypes.java` (LocalRAM payload/SecOC/DID/checkpoint
   overlays from `data/checkpoint_payload_map.csv`).

Registered first-class rebuilds run the same common import — `AddDataFlash`,
the P1M-E device profile, and `ApplyP1MSfrTypes` — plus the target's registered
context script (`device_profile_script`, e.g. `ApplyCamryF33DeviceProfile.java`),
then stage their registered seed scripts (`entry_seed_script`,
`diagnostic_seed_script`, `recovered_seed_script`, plus the target's
`function_seeds` CSV) as their own durable analysis commits. Camry's recovered
seed only repairs structural code and data boundaries. Function names and C
are owned by `decomp/camry-8965F3307000/`. All first-class targets end with the
same `-noanalysis` `ApplyCallingConventions` finalizer. Exact-target scripts do
not maintain a second hardware map.

2. Run `SeedEntries.java`, then the base auto-analysis.
3. Run `SeedUdsServiceTable.java`, re-run analysis.
4. Seed remaining missed functions (`SeedCanTransportFunctions`,
   `SeedPayloadVerificationFunctions`, `SeedSecocNvmFunctions`,
   `SeedSecocApplicationFunctions`, `SeedDataFlashSemanticsFunctions`,
   `SeedApplicationDiagnosticFunctions`, `SeedDidCallbacks`,
   `SeedBootloaderDiagnosticFunctions`, `SeedArchitectureFunctions`,
   `SeedApplicationTransmitFunctions`, `SeedApplicationReceiveFunctions`,
   `SeedRecoveredCallbackTables`, `SeedDispatchProvenFunctionTables`,
   `SeedBoundedPointerWrappers`, `SeedDirectCallTargets`), re-run
   analysis, apply every annotation script (`AnnotateBootloaderSecrets`,
   `AnnotatePayloadGate`, `AnnotateSecocNvmCorrection`,
   `AnnotateSecocApplication`, `AnnotateDataFlashLayout`, `AnnotateDidModel`,
   `AnnotateCanTransport`, `AnnotateApplicationDiagnostics`,
   `ApplyDiagnosticVocabulary`/`AssertDiagnosticVocabulary` when a tracked
   vocabulary artifact exists, `AnnotateControlPartition`,
   `AnnotateBootloaderDiagnostics`, `RecoverVectorHandlers`,
   `RecoverSwitchTables`, `AnnotateArchitecture`,
   `AnnotateApplicationTransmit`, `AnnotateApplicationReceive`,
   `AnnotateLargeFunctions`, `ApplyCallingConventions`), then replay the
   tracked mechanical annotation ledger with `ApplyAnnotationLedger`.
5. `-noanalysis` convention finalizer: re-run `ApplyCallingConventions.java`.
   After the annotate-stage reopen, Ghidra surfaces two additional non-ISR
   bodies (`0x3b0be`, `0x6f0d0`) that stage 4 never saw; without the finalizer
   they stay `unknown`. The finalizer also covers explicitly seeded functions
   added by later subsystem work.
6. Open the result through the CLI, record statistics, cleanly stop the daemon.
7. Record the processor build used and check the recovered memory map.
8. Export canonical compact JSONL and compare every semantic record with that
   target's tracked baseline — for the legacy Sienna rebuild,
   `build/out/ghidra_project_inventory.jsonl` against
   `data/ghidra_project_inventory.baseline.jsonl`; for a first-class target,
   `build/out/targets/<target>/project_inventory.jsonl` against the registry
   `inventory_baseline`. The path-free inventory
   covers tool/program identity, memory mappings, complete function bodies and
   signatures/storage, user symbols, comments, bookmarks, and aggregate maps;
   it catches equal-count substitutions and annotation drift that floors miss.

When a deliberate seed/annotation change alters the inventory, run
`make update-project-baseline TARGET=camry-8965F3307000 PROJECT_DIR_A=/abs/rebuild-a
PROJECT_DIR_B=/abs/rebuild-b` (select the actual target). The update fails unless two independent fresh
rebuilds produce byte-identical canonical inventories. Review the tracked diff,
then rerun `make verify-project-parity`. Ordinary verification never updates the
baseline.

Run fresh A/B rebuilds sequentially when sharing the default isolated Ghidra
home: each rebuild reinstalls the shared `GhidraFindcrypt` extension directory.
Independent reproduction requires separate fresh project imports.

The whole-image corpus is Ghidra output for reading a function; use
`tools/pseudo --target TARGET`. Camry understanding that is being recompiled
lives in `decomp/camry-8965F3307000/src/`. The legacy `semantic_reviews` CSV
still owns curated conclusions for Sienna, and `function_discovery_reviews`
owns adjudicated outside-function clusters. Exporters regenerate the
corresponding summaries. Structural coverage/ranking provides navigation.

For Camry `camry-8965F3307000`, the E1/E2 computed-store censuses depend on both
the canonical corpus and the firmware hash. After promoting a changed
corpus, run `ghidra/scripts/investigate/AuditComputedStoreTargets.java` through
`tools/gtarget camry-8965F3307000 script run` against the matching rebuilt working
project. Supply each census artifact's `targets` list after `--`, separately for
`camry_8965F3307000_computed_store_target_census.json` and
`camry_8965F3307000_dmac_destination_computed_store_census.json` in
`data/generated/`. Retain each script's stdout, or add `--json` to retain its
single-result wrapper, then run
`uv run python -m tools.targets.camry.builders.build_camry_8965F3307000_hidden_ingress_residuals
--refresh-e1-output E1_OUTPUT --refresh-e2-output E2_OUTPUT`.
The producer binds the refreshed censuses to the corpus hash and rejects stale
inputs. Do not relabel old audit output or repin aggregate totals to bypass that
dependency; changed candidate families require analysis before closure.

## CI

Normal push/PR CI runs the small `make verify` core suite. The exhaustive
portable `make verify-full` sweep is scheduled/manual. Processor-path PRs run
SLEIGH, synthetic fixtures, and committed-project audits on macOS with pinned
Ghidra 12.2 / vendored ghidra CLI 0.2.1 with JDK 25. CI builds the native
components before running Ghidra. The processor/rebuild/CLI jobs also remain
available on scheduled/manual runs. Ordinary source, evidence, and documentation
commits do not trigger the four-stage Ghidra rebuild.

The 12.2 migration produced byte-identical independent rebuild inventories for
all six registered targets. Function counts and bodies were unchanged. The
fresh P1M-E projects also incorporate existing SFR-map additions; Crown, both
Corollas, and Sienna acquire four existing `__v850_copy_words` conventions.
Camry's function records are unchanged; Venza's inventory changes only its
Ghidra-version metadata. See
[processor compatibility](tooling/processor-module-audit.md#ghidra-122-compatibility)
for the helper-return correction.
