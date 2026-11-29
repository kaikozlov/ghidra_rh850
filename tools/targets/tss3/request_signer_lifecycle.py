"""Request-signer lifecycle on exact CodeFlash in the P1M-E machine.

One power-on reset derives two bases. ``normal-operation`` is the stock
application foreground, with ``boot-select`` checkpointed where the stock boot
is about to select the application. ``staged-operation`` restarts from
``boot-select`` with the built payload in RAM: the stage resolves CodeFlash,
runs the five stock boot calls, installs the resident and helper, and the
resident replays the application startup into its live loop.

Scenarios start from either base with ``{"kind": "restore", "checkpoint": ...}``.

The machine has no ICU-S engine model, so the stock application's first SecOC
job leaves its crypto manager busy for good. Requests therefore run from the
staged base before that job, against the scripted command-five engine.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from tools import REPO_ROOT
from tools.emulation.p1me_machine import capture_many
from tools.project.analysis_target import target as resolve_target
from tools.targets.camry.research import replay_camry_f33_capture_machine as replay
from tools.targets.tss3.builders.build_tss3_request_signer import (
    CONFIG_BASE,
    CONFIG_FIELDS,
    RESOLVER_OUTPUT_BASE,
    STAGING_BASE,
    build_request_signer,
)
from tools.targets.tss3.request_signer_machine import LOOP_DISPATCH_RECORD
from tsk.common.payload_package import inspect_payload
from tsk.common.ram_exec import TOYOTA_P1ME_PAYLOAD_BUILD_SECRET
from tsk.ram_runtime.tss3_request_signer import SAFE_APPLICATION, build_request
from tsk.ram_runtime.tss3_request_signer_contract import (
    HELPER_TRANSIT_BASE,
    RESIDENT_BASE,
    STATE_SIZE,
    _direct_calls,
    resolve_request_signer_contract,
)

TARGET = replay.TARGET
SCHEMA = "tss3-request-signer-lifecycle-v1"
STOCK_BASE = "normal-operation"
BOOT_SELECT = "boot-select"
STAGED_LOADED = "staged-loaded"
STAGED_BASE = "staged-operation"
# The stock base is foreground tick 26: the bootstrap cycle and 25 readiness
# cycles. The resident's live loop reaches the same tick at its 27th entry.
SETTLE_TICKS = 27
WINDOW_TICKS = 100
# One foreground tick is about 400,000 instructions under the stock
# interrupt load.
TICK_INSTRUCTIONS = 400_000
# Device activity the stock foreground and the resident's live loop must
# drive at the same per-tick rate.
ACTIVITY_KINDS = (
    "interrupt-enter", "dma-transfer", "csih-tx", "rsent-spc-start",
    "tauj-clock", "faci-command", "can-tx",
)
ACTIVITY_CAPTURE = tuple(dict.fromkeys((*ACTIVITY_KINDS, *replay.REPLAY_EVENT_KINDS)))
REQUEST_CAPTURE = ("can-rx", "can-rx-pop", "can-tx", "icus-command")
# The tick issues a dataflash program that outlasts the tick's remaining work.
# Request frames this many instructions after the tick's end reach the helper
# through the idle poll once that program has completed.
REQUEST_IDLE_DELAY = 100_000
REQUEST_FRAME_GAP = 1_000
# FSTATR bit 15 is the flash ready flag. Device words are checked as values.
FSTATR = 0xFFA10080
FLASH_READY = bytes.fromhex("00800000")
# Request trials whose transmitted frames the summary reports.
REQUEST_TRIALS = ("staged-held-request-signs", "staged-request-signs")
# The scripted command-five engine raises one request per feed block, the drain,
# and the completion, each this many HSB cycles after the preceding hand-off.
# The latency is scenario data; the MAC is test data.
TAG_STEP_CYCLES = 2_000
TAG_ENGINE = {
    "evidence": (
        "scripted command-five engine: EIC292 requests for the feed blocks and "
        "the drain, EIC293 for completion; the MAC is test data"
    ),
    "step_hsb_cycles": TAG_STEP_CYCLES,
    "output_hex": "112233445566778899aabbccddeeff00",
}
# The stock command-5 wrapper clears its completion byte, then submits
# through its first direct call and polls that byte.
WRAPPER_SCAN = 0x60


def _hx(value: int) -> str:
    return f"0x{value:08X}"


def _memory(name: str, address: int, size: int, expected: bytes) -> dict[str, Any]:
    return {
        "name": name, "kind": "memory", "address": _hx(address),
        "size": size, "equals_hex": expected.hex(),
    }


def _trial(
    name: str, *, max_instructions: int,
    arrivals: tuple[dict[str, Any], ...] = (), stops: tuple[str, ...] = (),
    events: tuple[dict[str, Any], ...] = (), checks: tuple[dict[str, Any], ...] = (),
    capture: tuple[str, ...] | None = None,
) -> dict[str, Any]:
    trial: dict[str, Any] = {
        "kind": "trial", "name": name, "max_instructions": max_instructions,
        "stop_addresses": list(stops), "stop_after_arrivals": list(arrivals),
        "events": list(events), "checks": list(checks),
    }
    if capture is not None:
        trial["capture_event_kinds"] = list(capture)
    return trial


def _arrival(address: int | str, count: int = 1) -> dict[str, Any]:
    return {"address": address if isinstance(address, str) else _hx(address), "count": count}


def _config_bytes(contract: dict[str, Any]) -> bytes:
    return b"".join(
        int(contract["runtime_config"][name]).to_bytes(4, "little") for name in CONFIG_FIELDS
    )


# The stock base holds the readiness modes with every operation inactive.
SETTLED_CHECKS = (
    *(check for check in replay.BOOT_CHECKS if "mode" not in check["name"]),
    *replay.READINESS_MODE_CHECKS,
)

@dataclass(frozen=True)
class Lifecycle:
    """One built request signer and its contract on one CodeFlash image."""

    meta: dict[str, Any]
    contract: dict[str, Any]
    image: bytes
    build_dir: Path
    stock_stops: tuple[str, ...]

    @classmethod
    def build(cls, *, target: str = TARGET, build_dir: Path) -> Lifecycle:
        meta = build_request_signer(target=target, output_dir=build_dir)
        _, spec = resolve_target(target)
        image = (REPO_ROOT / spec["codeflash"]).read_bytes()
        contract = resolve_request_signer_contract(image)
        return cls(
            meta=meta, contract=contract, image=image, build_dir=build_dir.resolve(),
            stock_stops=(hex(replay.BOOT_TRANSFER), "0x619be"),
        )

    def _read(self, unit: str, key: str = "path") -> bytes:
        return (self.build_dir / self.meta[unit][key]).read_bytes()

    @property
    def tick(self) -> str:
        """Entry of the stock record-dispatch call: the first call of every foreground tick."""
        return _hx(int(self.contract["execution"]["foreground_calls"][LOOP_DISPATCH_RECORD]))

    @property
    def bad_stops(self) -> tuple[str, ...]:
        """Stage exits that abandon the application: stock handoff, fail loop, boot transfer, terminal."""
        staging = self.meta["staging"]
        return (staging["stock_handoff"], staging["fail_loop"], *self.stock_stops)

    def command_submitted(self) -> str:
        """First instruction after the stock command-5 wrapper's submit call returns."""
        wrapper = int(self.contract["runtime_config"]["command5_sync"])
        sites = _direct_calls(self.image, wrapper, WRAPPER_SCAN)
        if not sites:
            raise RuntimeError("command-5 wrapper has no direct call")
        return _hx(sites[0][0] + 4)

    def stock_steps(self) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        """Capture-replay prefix with the stock application-select entry checkpointed.

        The first trial is split where the stock boot is about to run its five
        application calls, so the staged base restarts from that state.
        """
        empty = replay.CapturePeriod(0, (), ())
        board = replay.build_replay_scenario(
            {"kind": "tss3-request-signer-lifecycle", "normal_ram_sha256": replay.SNAPSHOT_SHA256},
            (empty,), "tss3-request-signer-lifecycle",
            include_completions=False, foreground_ticks=False,
        )
        steps = board["steps"][:replay.REPLAY_PREFIX_STEPS]
        first = steps[1]
        if first["name"] != "ordinary-power-on-to-foreground":
            raise RuntimeError("capture-replay prefix shape drifted")
        if tuple(first["stop_addresses"]) != self.stock_stops:
            raise RuntimeError("capture-replay boot-transfer stops drifted")
        boot_select = self.contract["boot"]["boot_application_handoff"]
        steps[1:2] = (
            {**first, "name": "power-on-to-boot-select",
             "stop_after_arrivals": [_arrival(boot_select)]},
            {"kind": "checkpoint", "name": BOOT_SELECT},
            {**first, "name": "boot-select-to-foreground"},
        )
        return board, steps

    def idle_steps(self, base: str, name: str) -> list[dict[str, Any]]:
        """Run WINDOW_TICKS foreground ticks from a base, recording device activity."""
        return [
            {"kind": "restore", "checkpoint": base},
            _trial(
                name, max_instructions=TICK_INSTRUCTIONS * (WINDOW_TICKS + 10),
                arrivals=(_arrival(self.tick, WINDOW_TICKS),), stops=self.bad_stops,
                capture=ACTIVITY_CAPTURE,
            ),
        ]

    def ram_image(self) -> bytes:
        """The decrypted 4 KiB payload as the authenticated download leaves it in RAM."""
        inspection = inspect_payload(
            self._read("authenticated_payload"), secret=TOYOTA_P1ME_PAYLOAD_BUILD_SECRET,
        )
        if not inspection.cmac_valid or inspection.callback_address != STAGING_BASE:
            raise RuntimeError("built payload does not authenticate or call its own base")
        return inspection.plaintext

    def staged_steps(self) -> list[dict[str, Any]]:
        contract = self.contract
        staging = self.meta["staging"]
        resident = self._read("resident")
        helper = self._read("helper")
        payload = self.ram_image()
        state_base = int(contract["memory"]["state_base"])
        return [
            {"kind": "restore", "checkpoint": BOOT_SELECT},
            {
                "kind": "enter", "address": _hx(STAGING_BASE), "registers": {},
                "memory": [{
                    "address": _hx(STAGING_BASE), "hex": payload.hex(),
                    "evidence": (
                        "decrypted built request-signer payload as the authenticated "
                        "download leaves it in RAM"
                    ),
                }],
            },
            {"kind": "checkpoint", "name": STAGED_LOADED},
            _trial(
                "stage-resolves-and-runs-boot-calls", max_instructions=60_000_000,
                arrivals=(_arrival(staging["install"]),), stops=self.bad_stops,
                checks=(
                    _memory(
                        "on-device resolver writes the five stock boot targets",
                        RESOLVER_OUTPUT_BASE, 20,
                        b"".join(int(t).to_bytes(4, "little") for t in contract["boot_calls"]),
                    ),
                    _memory(
                        "on-device resolver writes the host-resolved runtime config",
                        CONFIG_BASE, len(_config_bytes(contract)), _config_bytes(contract),
                    ),
                ),
            ),
            _trial(
                "stage-installs", max_instructions=20_000,
                arrivals=(_arrival(RESIDENT_BASE),), stops=self.bad_stops,
            ),
            _trial(
                "resident-startup", max_instructions=60_000_000,
                arrivals=(_arrival(self.meta["resident"]["tick_wait"]),), stops=self.bad_stops,
            ),
            _trial(
                "resident-settles", max_instructions=TICK_INSTRUCTIONS * (SETTLE_TICKS + 10),
                arrivals=(_arrival(self.tick, SETTLE_TICKS),), stops=self.bad_stops,
                checks=(
                    *SETTLED_CHECKS,
                    _memory(
                        "startup reclaims the resident entry prefix as initialized state",
                        state_base, 20, b"A8CL" + bytes((3, 1, 0, 0)) + bytes(12),
                    ),
                    _memory(
                        "resident code beyond the state prefix is the built artifact",
                        RESIDENT_BASE + STATE_SIZE, len(resident) - STATE_SIZE,
                        resident[STATE_SIZE:],
                    ),
                    _memory(
                        "GlobalRAM helper is the built artifact",
                        HELPER_TRANSIT_BASE, len(helper), helper,
                    ),
                    _memory(
                        "on-device resolver wrote the host-resolved runtime config",
                        CONFIG_BASE, len(_config_bytes(contract)), _config_bytes(contract),
                    ),
                ),
            ),
            {"kind": "checkpoint", "name": STAGED_BASE},
        ]

    def request_steps(self, *, sequence: int = 1) -> list[dict[str, Any]]:
        """One request at the tick's end, then the same request in the idle window.

        The stock command-5 wrapper suspends the dataflash before it starts
        the ICU-S command, and the stock NVM service grants that only once
        the tick's dataflash program has finished (``FSTATR.FRDY``). A request
        completing at the tick's end is held by the helper and signed from the
        idle poll when the flag is set. Frames delivered after that program are
        signed immediately. The scripted engine answers both commands through
        the stock ICU-S interrupt service.
        """
        contract = self.contract
        request = contract["request"]
        signer_abi = contract["signer_abi"]
        state_base = int(contract["memory"]["state_base"])
        message_address = (
            0xFFD24000 + signer_abi["response_controller"] * 0x200
            + signer_abi["response_resource"] * 0x20
        )

        def frames(delay: int) -> tuple[dict[str, Any], ...]:
            return tuple(
                {
                    "kind": "can-rx", "after_instructions": delay + REQUEST_FRAME_GAP * index,
                    "fifo": contract["receive"]["fifo"], "boundary": "post-filter",
                    "can_id": _hx(request["request_id"]), "data_hex": frame.hex(),
                    "label": request["request_rule_label"],
                    "evidence": "contract-resolved functional request after acceptance filtering",
                }
                for index, frame in enumerate(build_request(SAFE_APPLICATION, sequence))
            )

        received = (
            {"name": "four request frames are accepted", "kind": "event-count",
             "operation": "can-rx", "equals": "4"},
            {"name": "stock receive ISR drains the hardware FIFO", "kind": "event-count",
             "operation": "can-rx-pop", "equals": "4"},
        )
        answer = bytes((0xC9, sequence, 0, sequence ^ 0xFF))
        submitted = (
            {"name": "stock wrapper submits command five", "kind": "event-count",
             "operation": "icus-command", "equals": "1"},
            {"name": "stock wrapper's submit call accepts the job", "kind": "register",
             "register": "r10", "equals": _hx(0)},
            _memory("flash is ready at the submission", FSTATR, 4, FLASH_READY),
            _memory("native engine holds command five with selector four",
                    0xFFC5D000, 4, bytes.fromhex("05000400")),
        )
        signed = (
            {"name": "one signed response is transmitted", "kind": "event-count",
             "operation": "can-tx", "equals": "1"},
            _memory(
                "resident counts one assembled, signed, and answered request",
                state_base + 8, 12, bytes.fromhex("01000000") * 3,
            ),
            _memory(
                "helper records wrapper success, completion, status zero, "
                "and sixteen output bytes",
                state_base + 20, 4, bytes.fromhex("00010010"),
            ),
            _memory(
                "first request opens the authenticated epoch at message one",
                state_base + 30, 2, bytes.fromhex("0101"),
            ),
            _memory(
                "lower CAN writer routes the response CAN identifier",
                message_address, 4, int(request["response_id"]).to_bytes(4, "little"),
            ),
            _memory(
                "response carries magic, sequence, success, and complement",
                message_address + 0xC, 4, answer,
            ),
        )
        return [
            {"kind": "restore", "checkpoint": STAGED_BASE},
            _trial(
                "staged-request-at-tick-end-is-held", max_instructions=TICK_INSTRUCTIONS * 4,
                arrivals=(_arrival(HELPER_TRANSIT_BASE, 2),), stops=self.bad_stops,
                events=frames(200), capture=REQUEST_CAPTURE,
                checks=(
                    *received,
                    {"name": "no command is submitted while the flash is busy",
                     "kind": "event-count", "operation": "icus-command", "equals": "0"},
                    {"name": "nothing is transmitted while the transaction is held",
                     "kind": "event-count", "operation": "can-tx", "equals": "0"},
                    _memory(
                        "helper counts one assembled request and no answer",
                        state_base + 8, 12, bytes.fromhex("010000000000000000000000"),
                    ),
                    _memory("no wrapper result is recorded while held",
                            state_base + 20, 4, bytes(4)),
                    _memory("held flag is set", state_base + 35, 1, b"\x01"),
                ),
            ),
            {"kind": "restore", "checkpoint": STAGED_BASE},
            _trial(
                "staged-held-tick-end", max_instructions=TICK_INSTRUCTIONS,
                arrivals=(_arrival(HELPER_TRANSIT_BASE),), stops=self.bad_stops,
            ),
            _trial(
                "staged-held-request-submits-command-five", max_instructions=5_000_000,
                arrivals=(_arrival(self.command_submitted()),), stops=self.bad_stops,
                events=frames(200), capture=REQUEST_CAPTURE,
                checks=(
                    *received, *submitted,
                    _memory("held flag clears before signing", state_base + 35, 1, b"\x00"),
                ),
            ),
            _trial(
                "staged-held-request-signs", max_instructions=TICK_INSTRUCTIONS * 4,
                arrivals=(_arrival(HELPER_TRANSIT_BASE),), stops=self.bad_stops,
                events=(), capture=REQUEST_CAPTURE,
                checks=signed,
            ),
            {"kind": "restore", "checkpoint": STAGED_BASE},
            _trial(
                "staged-tick-end", max_instructions=TICK_INSTRUCTIONS,
                arrivals=(_arrival(HELPER_TRANSIT_BASE),), stops=self.bad_stops,
            ),
            _trial(
                "staged-request-submits-command-five", max_instructions=5_000_000,
                arrivals=(_arrival(self.command_submitted()),), stops=self.bad_stops,
                events=frames(REQUEST_IDLE_DELAY), capture=REQUEST_CAPTURE,
                checks=(*received, *submitted),
            ),
            _trial(
                "staged-request-signs", max_instructions=TICK_INSTRUCTIONS * 4,
                arrivals=(_arrival(HELPER_TRANSIT_BASE),), stops=self.bad_stops,
                events=(), capture=REQUEST_CAPTURE,
                checks=signed,
            ),
        ]

    def scenario(
        self, name: str, *, after: tuple[dict[str, Any], ...] = (),
    ) -> dict[str, Any]:
        board, steps = self.stock_steps()
        board["icus_tag_stub"] = TAG_ENGINE
        board["steps"] = [
            *steps,
            *self.idle_steps(STOCK_BASE, "stock-idle-ticks"),
            *self.staged_steps(),
            *self.request_steps(),
            *self.idle_steps(STAGED_BASE, "staged-idle-ticks"),
            *after,
        ]
        board["name"] = name
        board["max_instructions"] = 2_000_000_000
        for step in board["steps"]:
            if step["kind"] == "trial":
                step.pop("capture_rows", None)
                step.setdefault("capture_event_kinds", list(replay.REPLAY_EVENT_KINDS))
        return board


def trial_map(report: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {row["name"]: row for row in replay.trial_rows(report)}

def tick_activity(report: dict[str, Any]) -> dict[str, dict[str, float]]:
    """Per-tick device activity of the stock and staged idle windows."""
    trials = trial_map(report)
    out: dict[str, dict[str, float]] = {}
    for label, name in (("stock", "stock-idle-ticks"), ("staged", "staged-idle-ticks")):
        counts = trials[name]["event_kind_counts"]
        out[label] = {kind: counts.get(kind, 0) / WINDOW_TICKS for kind in ACTIVITY_KINDS}
    return out


def activity_differences(activity: dict[str, dict[str, float]]) -> list[dict[str, Any]]:
    """Activity whose per-tick rate differs by more than two percent."""
    rows = []
    for key in sorted(set(activity["stock"]) | set(activity["staged"])):
        stock, staged = activity["stock"].get(key, 0.0), activity["staged"].get(key, 0.0)
        if abs(stock - staged) > 0.02 * max(stock, staged, 1.0):
            rows.append({"activity": key, "stock_per_tick": stock, "staged_per_tick": staged})
    return rows


def response_frames(report: dict[str, Any], trial: str) -> list[bytes]:
    """Frames the ECU transmitted in one request trial."""
    return [
        bytes.fromhex(event["data_hex"])
        for event in trial_map(report)[trial].get("event_rows", ())
        if event["kind"] == "can-tx"
    ]


def lifecycle_summary(lifecycle: Lifecycle, report: dict[str, Any]) -> dict[str, Any]:
    trials = trial_map(report)
    failures = [
        {"trial": name, "termination": row.get("termination_reason"),
         "final_pc": row.get("final_pc"), "fault": row.get("fault"),
         "checks": [check for check in row.get("checks", []) if not check.get("passed")]}
        for name, row in trials.items() if not row.get("passed")
    ]
    activity = tick_activity(report)
    differences = activity_differences(activity)
    if differences:
        failures.append({"activity_differences": differences})
    return {
        "schema": SCHEMA,
        "target": lifecycle.meta["target"]["name"],
        "status": "verified" if not failures else "failed",
        "codeflash_sha256": lifecycle.contract["codeflash_sha256"],
        "payload_sha256": lifecycle.meta["authenticated_payload"]["sha256"],
        "checkpoints": {
            row["name"]: row["instruction"]
            for row in report.get("checkpointing", {}).get("checkpoints", [])
        },
        "instruction_counts": {
            name: row["instruction_count"] for name, row in trials.items()
            if name in (
                "power-on-to-boot-select", "stage-resolves-and-runs-boot-calls",
                "stage-installs", "resident-startup", "resident-settles",
                "staged-request-at-tick-end-is-held", "staged-held-tick-end",
                "staged-held-request-submits-command-five", "staged-held-request-signs",
                "staged-tick-end",
                "staged-request-submits-command-five", "staged-request-signs",
            )
        },
        "responses": {
            name: [frame.hex() for frame in response_frames(report, name)]
            for name in REQUEST_TRIALS
        },
        "per_tick_activity": activity,
        "failures": failures,
    }


def run_lifecycle(out: Path, *, target: str = TARGET) -> dict[str, Any]:
    out = out.resolve()
    lifecycle = Lifecycle.build(target=target, build_dir=out / "build")
    name = "tss3_request_signer_lifecycle"
    scenario = lifecycle.scenario(name)
    path = out / "scenario" / f"{name}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    replay.write_scenario(path, scenario)
    report = capture_many(target, [path], out / "reports")[0]
    summary = lifecycle_summary(lifecycle, report)
    (out / "lifecycle.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return summary
