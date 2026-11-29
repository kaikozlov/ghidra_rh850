"""Generate and run target-neutral P1M-E request-signer scenarios."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from tools import REPO_ROOT
from tools.emulation.p1me_machine import run_many
from tools.project.analysis_target import target as resolve_target
from tools.targets.tss3.builders.build_tss3_request_signer import (
    CONFIG_BASE,
    CONFIG_FIELDS,
    RESOLVER_OUTPUT_BASE,
    STAGING_BASE,
)
from tsk.common.rh850_build import compile_asm, nm_symbol
from tsk.ram_runtime.tss3_request_signer import SAFE_APPLICATION, build_request
from tsk.ram_runtime.tss3_request_signer_contract import (
    HELPER_TRANSIT_BASE,
    LOOP_CALL_NAMES,
    RESIDENT_BASE,
)

SCHEMA = "rh850-p1me-machine-scenario-v2"
REPORT_SCHEMA = "tss3-request-signer-machine-verification-v1"
RETURN_ADDRESS = 0x00010000
STACK = 0xFEBE2000
LOCAL_RAM = 0xFEBE0000
LOCAL_RAM_SIZE = 0x20000
INPUT = 0xFEBE0100
INPUT_BLOCK = 0xFEBE0200
OUTPUT_BLOCK = 0xFEBE0300
DESCRIPTOR = 0xFEF01080
PAYLOAD = 0xFEF01100

# Resident scenarios: a LocalRAM stand-in for the stock foreground callees,
# its per-slot call counters, the request count it sees during a tick, and the
# stock profile-gate byte.
TICK_CALL_GADGET_BASE = 0xFEBE0500
TICK_CALL_COUNTERS = 0xFEBE0400
TICK_DISPATCH_REQUEST_COUNT = 0xFEBE0440
PROFILE_GATE_BYTE = 0xFEBE0430
LOOP_DISPATCH_RECORD = 1

RSCFD_TX_ENTRY = {
    "role": "exact-rscfd-classic-tx",
    "scope": "function",
    "shape_sha256": "25ee217918d820e07dd1c8775ed08d2c124aa6c0eb36bf2d23435fa4bfea7848",
    "instruction_count": 69,
    "body_size": 172,
    "offset": 0,
    "requirements": [],
}
ICUS_SUBMIT_ENTRY = {
    "role": "exact-icus-command-five-submit",
    "scope": "function",
    "shape_sha256": "1cc1f56fa2265e15d26f98fdf0315534f94478862c1cd3c5e9c427a015147a6f",
    "instruction_count": 95,
    "body_size": 274,
    "offset": 0,
    "requirements": [],
}
ICUS_INPUT_ENTRY = {
    "role": "exact-icus-command-five-callback",
    "scope": "instructions",
    "shape_sha256": "7a660c536ae6cd2deccfb515979f687bed74195f37383efdcf8d7c7ef087fd7f",
    "instruction_count": 26,
    "body_size": 82,
    "offset": 0,
    "requirements": [{"index": 2, "mnemonic": "mov", "operand": 0, "scalar": "1"}],
}
ICUS_OUTPUT_ENTRY = {
    "role": "exact-icus-command-five-output-callback",
    "scope": "instructions",
    "shape_sha256": "7a660c536ae6cd2deccfb515979f687bed74195f37383efdcf8d7c7ef087fd7f",
    "instruction_count": 26,
    "body_size": 82,
    "offset": 0,
    "requirements": [{"index": 2, "mnemonic": "mov", "operand": 0, "scalar": "2"}],
}


def _hx(value: int) -> str:
    return f"0x{value:08X}"


def _le(value: int, size: int) -> str:
    return value.to_bytes(size, "little").hex()


def _resolved(role: str, address: int) -> dict[str, Any]:
    return {"role": role, "scope": "resolved-address", "address": _hx(address)}


def _registers(contract: dict[str, Any], **extra: int) -> dict[str, str]:
    execution = contract["execution"]
    values = {
        "sp": STACK,
        "gp": execution["gp"],
        "tp": execution["tp"],
        "lp": RETURN_ADDRESS,
        "PSW": 0,
        "PMR": 0,
        **extra,
    }
    return {name: _hx(value) for name, value in values.items()}


def _scenario(
    *,
    name: str,
    entry: dict[str, Any],
    contract: dict[str, Any],
    max_instructions: int,
    memory: list[dict[str, Any]],
    checks: list[dict[str, Any]],
    registers: dict[str, int] | None = None,
    stop: int = RETURN_ADDRESS,
    events: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "schema": SCHEMA,
        "name": name,
        "entry": entry,
        "max_instructions": max_instructions,
        "stop_addresses": [_hx(stop)],
        "gpr_fill": "0",
        "registers": _registers(contract, **(registers or {})),
        "memory": memory,
        "artifacts": [],
        "checks": checks,
        "events": events or [],
    }


def _return_check(name: str = "firmware returns through caller link") -> dict[str, Any]:
    return {
        "name": name,
        "kind": "register",
        "register": "PC",
        "equals": _hx(RETURN_ADDRESS),
    }

def _shadow_copy_scenario(contract: dict[str, Any]) -> dict[str, Any]:
    shadow = contract["execution"]["startup_shadow_copy"]
    destination = shadow["destination"]
    end = destination + shadow["size"]
    resident_marker = bytes(range(1, 65))
    return _scenario(
        name="tss3-dynamic-startup-shadow-copy-boundary",
        entry=_resolved("dump-resolved-startup-shadow-copy", shadow["function"]),
        contract=contract,
        max_instructions=100000,
        memory=[
            {
                "address": _hx(LOCAL_RAM),
                "size": LOCAL_RAM_SIZE,
                "fill": 0xA5,
                "evidence": "scenario-owned nonzero LocalRAM baseline",
            },
            {
                "address": _hx(end),
                "hex": resident_marker.hex(),
                "evidence": "resident-boundary overwrite sentinel",
            },
        ],
        checks=[
            _return_check("startup shadow copy returns through caller link"),
            {
                "name": "startup shadow copy writes its first CodeFlash word",
                "kind": "memory",
                "address": _hx(destination),
                "size": 4,
                "equals_hex": shadow["source_first_word_hex"],
            },
            {
                "name": "startup shadow copy writes its final CodeFlash word",
                "kind": "memory",
                "address": _hx(end - 4),
                "size": 4,
                "equals_hex": shadow["source_last_word_hex"],
            },
            {
                "name": "startup shadow copy stops before the resident",
                "kind": "memory",
                "address": _hx(end),
                "size": len(resident_marker),
                "equals_hex": resident_marker.hex(),
            },
        ],
    )

def _freshness_scenario(contract: dict[str, Any]) -> dict[str, Any]:
    signer = contract["signer_abi"]
    descriptor = bytes.fromhex("1122334455667788") + bytes.fromhex("01000204")
    return _scenario(
        name="tss3-dynamic-freshness-encoder",
        entry=_resolved("tss3-freshness-encoder", signer["freshness_encode"]),
        contract=contract,
        max_instructions=200,
        registers={"r6": INPUT, "r7": INPUT_BLOCK, "r8": OUTPUT_BLOCK},
        memory=[
            {
                "address": _hx(INPUT),
                "hex": descriptor.hex(),
                "evidence": "scenario: four-bit freshness descriptor",
            },
            {
                "address": _hx(INPUT_BLOCK),
                "hex": "00",
                "evidence": "scenario: encoded freshness output",
            },
            {
                "address": _hx(OUTPUT_BLOCK),
                "hex": "08000000",
                "evidence": "scenario: available output length",
            },
        ],
        checks=[
            _return_check(),
            {
                "name": "firmware encodes the four-bit freshness value",
                "kind": "memory",
                "address": _hx(INPUT_BLOCK),
                "size": 1,
                "equals_hex": "60",
            },
            {
                "name": "firmware reports the encoded freshness length",
                "kind": "memory",
                "address": _hx(OUTPUT_BLOCK),
                "size": 4,
                "equals_hex": "04000000",
            },
        ],
    )


def _ring_scenario(contract: dict[str, Any]) -> dict[str, Any]:
    request = contract["request"]
    payload = bytes.fromhex("1122334455667788")
    descriptor = (
        request["request_id"].to_bytes(4, "little")
        + bytes.fromhex("08000008")
        + PAYLOAD.to_bytes(4, "little")
    )
    producer_header = 0x00080008
    record = (
        producer_header.to_bytes(4, "little")
        + ((~producer_header) & 0xFFFFFFFF).to_bytes(4, "little")
        + request["request_id"].to_bytes(4, "little")
        + payload
    )
    return _scenario(
        name="tss3-dynamic-request-ring-producer",
        entry=_resolved("tss3-request-ring-producer", request["producer_function"]),
        contract=contract,
        max_instructions=2000,
        registers={"r6": 0, "r7": DESCRIPTOR},
        memory=[
            {
                "address": _hx(LOCAL_RAM),
                "size": LOCAL_RAM_SIZE,
                "fill": 0,
                "evidence": "scenario-owned zero LocalRAM baseline",
            },
            {
                "address": _hx(DESCRIPTOR),
                "hex": descriptor.hex(),
                "evidence": "scenario: dynamically resolved request record",
            },
            {
                "address": _hx(PAYLOAD),
                "hex": payload.hex(),
                "evidence": "scenario: eight-byte request payload",
            },
        ],
        checks=[
            _return_check(),
            {
                "name": "software ring consumer advances one five-word record",
                "kind": "memory",
                "address": _hx(request["ring_producer"]),
                "size": 4,
                "equals_hex": "05000000",
            },
            {
                "name": "software ring producer advances one five-word record",
                "kind": "memory",
                "address": _hx(request["ring_producer"] + 4),
                "size": 4,
                "equals_hex": "05000000",
            },
            {
                "name": "firmware publishes the exact request record",
                "kind": "memory",
                "address": _hx(request["ring_base"]),
                "size": len(record),
                "equals_hex": record.hex(),
            },
            {
                "name": "ring publication executes SYNCP",
                "kind": "sync-count",
                "operation": "SYNCP",
                "equals": "2",
            },
        ],
    )


def _stock_receive_rows(contract: dict[str, Any]) -> list[dict[str, Any]]:
    """Inputs of the stock request-receive path: dump-resolved state gates,
    the level IRQ187 vector control, the masked TAUJ0 channel-3 tick source,
    and the RSCFD receive FIFO, over a zero LocalRAM baseline."""
    receive = contract["receive"]
    gate_rows = [
        {
            "address": _hx(row["address"]),
            "hex": _le(row["value"], row["size"]),
            "evidence": f"dump-resolved request {name} gate",
        }
        for name, row in receive["state_gates"].items()
    ]
    return [
        {
            "address": _hx(LOCAL_RAM),
            "size": LOCAL_RAM_SIZE,
            "fill": 0,
            "evidence": "scenario-owned zero LocalRAM baseline",
        },
        *gate_rows,
        {
            "address": _hx(receive["service_gate"]),
            "hex": "01fe",
            "evidence": "dump-resolved foreground communication-service gate",
        },
        {
            "address": "0xFFFFB176",
            "hex": "4880",
            "evidence": "modeled level IRQ187 table-vector configuration",
        },
        {
            "address": "0xFFFFB110",
            "hex": "cf00",
            "evidence": "masked TAUJ0 channel-3 request; the foreground polls its request flag",
        },
        {"address": "0xFFE50090", "hex": "0000", "evidence": "TAUJ0 undivided CK0"},
        {
            "address": "0xFFE5008C",
            "hex": "0000",
            "evidence": "TAUJ0 channel-3 software-triggered interval mode",
        },
        {
            "address": "0xFFE5000C",
            "hex": "7f1a0600",
            "evidence": "steady 400000-PCLK interval",
        },
        {
            "address": "0xFFE5001C",
            "hex": "7f1a0600",
            "evidence": "scenario-owned initial timer countdown",
        },
        {"address": "0xFFE50050", "hex": "08", "evidence": "running TAUJ0 channel 3"},
        {
            "address": "0xFFD20088",
            "hex": "00000000",
            "evidence": "RSCFD global operating mode",
        },
        {
            "address": "0xFFD2008C",
            "hex": "00000000",
            "evidence": "RSCFD global operating status",
        },
        {
            "address": "0xFFD20014",
            "hex": "00000000",
            "evidence": "CAN1 communication mode",
        },
        {
            "address": "0xFFD20018",
            "hex": "00000000",
            "evidence": "CAN1 communication status",
        },
        {
            "address": "0xFFD2012C",
            "hex": "03110000",
            "evidence": "common FIFO 5 receive configuration",
        },
    ]


def _receive_scenario(contract: dict[str, Any]) -> dict[str, Any]:
    execution = contract["execution"]
    request = contract["request"]
    receive = contract["receive"]
    payload = bytes.fromhex("0001020304050607")
    header = request["request_record_header"]
    record = (
        header.to_bytes(4, "little")
        + ((~header) & 0xFFFFFFFF).to_bytes(4, "little")
        + request["request_id"].to_bytes(4, "little")
        + payload
    )
    stop = receive["stop_before"]
    return _scenario(
        name="tss3-dynamic-request-receive-to-foreground",
        entry=_resolved("tss3-foreground-timer-poll", execution["foreground"]),
        contract=contract,
        max_instructions=50000,
        stop=stop,
        registers={"RBASE": 0, "INTBP": receive["intbp"], "CTPC": 0, "CTPSW": 0},
        memory=_stock_receive_rows(contract),
        events=[
            {
                "kind": "clock",
                "after_instructions": 3,
                "p_bus_cycles": 400000,
                "evidence": "one explicit steady TAUJ0 channel-3 period",
            },
            {
                "kind": "can-rx",
                "after_instructions": 3,
                "fifo": receive["fifo"],
                "boundary": "post-filter",
                "can_id": _hx(request["request_id"]),
                "data_hex": payload.hex(),
                "label": request["request_rule_label"],
                "evidence": "dump-resolved functional request after acceptance filtering",
            },
        ],
        checks=[
            {
                "name": "foreground reaches its native post-ring-drain boundary",
                "kind": "register",
                "register": "PC",
                "equals": _hx(stop),
            },
            {
                "name": "one hardware request frame is accepted",
                "kind": "event-count",
                "operation": "can-rx",
                "equals": "1",
            },
            {
                "name": "native ISR pops the hardware FIFO",
                "kind": "event-count",
                "operation": "can-rx-pop",
                "equals": "1",
            },
            {
                "name": "request receive interrupt enters exactly once",
                "kind": "event-count",
                "operation": "interrupt-enter",
                "equals": "1",
            },
            {
                "name": "native EIRET returns to interrupted foreground",
                "kind": "event-count",
                "operation": "interrupt-return",
                "equals": "1",
            },
            {
                "name": "automatic in-service priority clears on EIRET",
                "kind": "register",
                "register": "ISPR",
                "equals": "0",
            },
            {
                "name": "interrupt preserves the timer-poll return PC",
                "kind": "register",
                "register": "EIPC",
                "equals": _hx(execution["foreground"] + 4),
            },
            {
                "name": "foreground acknowledges the timer request",
                "kind": "memory",
                "address": "0xFFFFB110",
                "size": 2,
                "equals_hex": "cf00",
            },
            {
                "name": "native FIFO drain clears its level source",
                "kind": "memory",
                "address": "0xFFD2018C",
                "size": 4,
                "equals_hex": "01000000",
            },
            {
                "name": "software ring cursors advance one complete record",
                "kind": "memory",
                "address": _hx(request["ring_producer"]),
                "size": 6,
                "equals_hex": "050005000000",
            },
            {
                "name": "native ring preserves request identity and bytes",
                "kind": "memory",
                "address": _hx(request["ring_base"]),
                "size": len(record),
                "equals_hex": record.hex(),
            },
        ],
    )


def _rscfd_tx_scenario(contract: dict[str, Any]) -> dict[str, Any]:
    response_id = contract["request"]["response_id"]
    signer_abi = contract["signer_abi"]
    controller = signer_abi["response_controller"]
    resource = signer_abi["response_resource"]
    payload = bytes.fromhex("1122334455667788")
    descriptor = (
        PAYLOAD.to_bytes(4, "little")
        + response_id.to_bytes(4, "little")
        + bytes.fromhex("0000000008000000")
    )
    status_address = 0xFFD202D0 + controller * 0x10 + resource
    message_address = 0xFFD24000 + controller * 0x200 + resource * 0x20
    return _scenario(
        name="tss3-dynamic-response-rscfd-transmit",
        entry=RSCFD_TX_ENTRY,
        contract=contract,
        max_instructions=1000,
        registers={
            "r6": controller,
            "r7": resource,
            "r8": 2,
            "r9": DESCRIPTOR,
        },
        memory=[
            {
                "address": _hx(DESCRIPTOR),
                "hex": descriptor.hex(),
                "evidence": "scenario: dynamically resolved response descriptor",
            },
            {
                "address": _hx(PAYLOAD),
                "hex": payload.hex(),
                "evidence": "scenario: eight-byte response payload",
            },
        ],
        events=[{
            "kind": "can-tx-complete",
            "buffer": controller * 16 + resource,
            "after_instructions": 54,
            "evidence": (
                "External bus completion after the exact transmit helper requests "
                "the selected RSCFD mailbox"
            ),
        }],
        checks=[
            _return_check(),
            {
                "name": "firmware writes the response CAN identifier",
                "kind": "memory",
                "address": _hx(message_address),
                "size": 4,
                "equals_hex": _le(response_id, 4),
            },
            {
                "name": "firmware writes the response payload",
                "kind": "memory",
                "address": _hx(message_address + 0xC),
                "size": 8,
                "equals_hex": payload.hex(),
            },
            {
                "name": "RSCFD model records one transmit",
                "kind": "event-count",
                "operation": "can-tx",
                "equals": "1",
            },
            {
                "name": "RSCFD records successful transmit result",
                "kind": "memory",
                "address": _hx(status_address),
                "size": 1,
                "equals_hex": "04",
            },
        ],
    )


def _lower_can_response_scenario(contract: dict[str, Any]) -> dict[str, Any]:
    """Execute the helper-facing lower CanIf-style response wrapper end to end.

    This closes the target-specific hop that sits above the generic RSCFD Tx
    primitive: lower handle -> controller/resource route map, controller-online
    gate, classic-PDU parsing, and the selected hardware transmit resource.
    """
    response_id = contract["request"]["response_id"]
    signer_abi = contract["signer_abi"]
    controller = signer_abi["response_controller"]
    resource = signer_abi["response_resource"]
    handle = signer_abi["response_handle"]
    online = signer_abi["lower_online_state_base"] + controller * 2
    payload = bytes.fromhex("1122334455667788")
    # Exact PduInfo shape emitted by tss3_request_signer_helper.c:
    # software confirmation handle, length/reserved, CAN ID, payload pointer.
    pdu = (
        (0x00F0).to_bytes(2, "little")
        + bytes((8, 0))
        + response_id.to_bytes(4, "little")
        + PAYLOAD.to_bytes(4, "little")
    )
    message_address = 0xFFD24000 + controller * 0x200 + resource * 0x20
    return _scenario(
        name="tss3-dynamic-response-lower-can-wrapper",
        entry=_resolved("dump-resolved-lower-can-writer", signer_abi["lower_can_write"]),
        contract=contract,
        max_instructions=5000,
        registers={"r6": handle, "r7": DESCRIPTOR},
        memory=[
            {
                "address": _hx(LOCAL_RAM),
                "size": LOCAL_RAM_SIZE,
                "fill": 0,
                "evidence": "scenario: zeroed application LocalRAM baseline",
            },
            {
                "address": _hx(online),
                "hex": "a857",
                "evidence": "exact lower-wrapper controller-online gate value 0x57A8",
            },
            {
                "address": _hx(DESCRIPTOR),
                "hex": pdu.hex(),
                "evidence": "helper-shaped lower CAN response PDU",
            },
            {
                "address": _hx(PAYLOAD),
                "hex": payload.hex(),
                "evidence": "scenario: eight-byte request-signer response payload",
            },
        ],
        checks=[
            _return_check("lower CAN wrapper returns through caller link"),
            {
                "name": "lower CAN wrapper reports success",
                "kind": "register",
                "register": "r10",
                "equals": "0",
            },
            {
                "name": "lower CAN wrapper routes the response CAN identifier",
                "kind": "memory",
                "address": _hx(message_address),
                "size": 4,
                "equals_hex": _le(response_id, 4),
            },
            {
                "name": "lower CAN wrapper routes the response payload",
                "kind": "memory",
                "address": _hx(message_address + 0xC),
                "size": 8,
                "equals_hex": payload.hex(),
            },
            {
                "name": "lower CAN wrapper reaches one RSCFD transmit",
                "kind": "event-count",
                "operation": "can-tx",
                "equals": "1",
            },
        ],
    )



def _lower_can_completion_scenario(contract: dict[str, Any]) -> dict[str, Any]:
    """Dispatch the helper's private software handle through native Tx completion."""
    signer_abi = contract["signer_abi"]
    slot = signer_abi["response_confirmation_slot"]
    return _scenario(
        name="tss3-dynamic-response-lower-can-completion",
        entry=_resolved(
            "dump-resolved-lower-can-tx-completion",
            signer_abi["lower_tx_completion"],
        ),
        contract=contract,
        max_instructions=1000,
        registers={
            "r6": signer_abi["response_controller"],
            "r7": signer_abi["response_resource"],
        },
        memory=[
            {
                "address": _hx(LOCAL_RAM),
                "size": LOCAL_RAM_SIZE,
                "fill": 0,
                "evidence": "scenario: zeroed application LocalRAM baseline",
            },
            {
                "address": _hx(slot),
                "hex": _le(signer_abi["software_confirmation_handle"], 2),
                "evidence": "helper private software-confirmation handle pending",
            },
        ],
        checks=[
            _return_check("lower CAN completion returns through caller link"),
            {
                "name": "lower CAN completion consumes the private software handle",
                "kind": "memory",
                "address": _hx(slot),
                "size": 2,
                "equals_hex": "ffff",
            },
        ],
    )


def _command_five_rows(
    contract: dict[str, Any], *, nvm_granted: bool = True,
) -> list[dict[str, Any]]:
    """Signer state beyond the ring: authenticated epoch, idle stock command
    router and ICU-S engine, NVM suspension state, and the online lower CAN
    controller."""
    signer_abi = contract["signer_abi"]
    command5_globals = signer_abi["command5_globals"]
    online_state = (
        signer_abi["lower_online_state_base"] + signer_abi["response_controller"] * 2
    )
    return [
        {
            "address": _hx(signer_abi["auth_trip"]),
            "hex": "01000000",
            "evidence": "scenario authenticated trip epoch",
        },
        {
            "address": _hx(signer_abi["auth_reset"]),
            "hex": "01000000",
            "evidence": "scenario authenticated reset epoch",
        },
        {
            "address": _hx(command5_globals - 0x34),
            "hex": "e1",
            "evidence": "dump-relative ICU-S idle state",
        },
        {
            "address": _hx(command5_globals - 0x28),
            "hex": "e100d2",
            "evidence": "dump-relative command-router idle and available-lock state",
        },
        {
            "address": _hx(command5_globals - 0x210),
            "hex": "c3" if nvm_granted else "e1",
            "evidence": (
                "native crypto manager: NVM suspension already granted"
                if nvm_granted else
                "native crypto manager idle; zeroed NVM service guards defer its grant"
            ),
        },
        {
            "address": _hx(command5_globals - 0x234),
            "hex": "d2",
            "evidence": "dump-relative cryptographic manager available-lock state",
        },
        {
            "address": "0xFFC5D00C",
            "hex": "00000000",
            "evidence": "ICU-S not-busy status",
        },
        {
            "address": "0xFFC5D014",
            "hex": "00000000",
            "evidence": "ICU-S companion ready status",
        },
        {
            "address": _hx(online_state),
            "hex": "a857",
            "evidence": "target lower CAN controller online state",
        },
    ]


def command_completion_events(contract: dict[str, Any], at: int) -> list[dict[str, Any]]:
    """Supplied ICU-S output and wrapper completion at one instruction count.

    Native interrupt completion and NVM release are not executed.
    """
    signer_abi = contract["signer_abi"]
    return [
        {
            "kind": "memory-write",
            "after_instructions": at,
            "evidence": (
                "supplied output at the wrapper boundary after command-five submission; "
                "output bytes supply scenario data"
            ),
            "address": _hx(contract["memory"]["scratch_base"] + 52),
            "data_hex": "112233445566778899aabbccddeeff00",
        },
        {
            "kind": "memory-write",
            "after_instructions": at,
            "evidence": (
                "injected wrapper completion after command-five submission; "
                "native interrupt completion and NVM release are not executed"
            ),
            "address": _hx(signer_abi["command5_globals"] + 0xC),
            "data_hex": "10000000" + "00" * 12 + "0100",
        },
    ]


def _whole_helper_scenario(
    contract: dict[str, Any], *, helper_path: Path, trampoline: int,
    command_completed: bool, nvm_granted: bool = True,
) -> dict[str, Any]:
    """Execute the compiled universal helper across one complete request.

    With NVM suspension already granted, the timeout case leaves the native
    ICU-S command in flight. The success case supplies wrapper completion state
    after submission; native interrupt completion and provisioned key material
    are not modeled. The deferred-grant case must not submit an ICU-S command.
    """
    if command_completed and not nvm_granted:
        raise ValueError("cannot inject completion without an NVM suspension grant")
    request = contract["request"]
    signer_abi = contract["signer_abi"]
    state_base = contract["memory"]["state_base"]
    runtime_config = contract["runtime_config"]
    command5_globals = signer_abi["command5_globals"]

    helper_path = helper_path.resolve()
    helper = helper_path.read_bytes()
    helper_sha = hashlib.sha256(helper).hexdigest()
    config = b"".join(int(runtime_config[name]).to_bytes(4, "little") for name in CONFIG_FIELDS)

    state = bytearray(0x24)
    state[0:4] = (0x4C433841).to_bytes(4, "little")
    state[4] = 3
    state[5] = 1
    state[32:34] = (0).to_bytes(2, "little")

    request_frames = build_request(SAFE_APPLICATION, 1)
    header = request["request_record_header"]
    ring = b"".join(
        header.to_bytes(4, "little")
        + ((~header) & 0xFFFFFFFF).to_bytes(4, "little")
        + request["request_id"].to_bytes(4, "little")
        + frame
        for frame in request_frames
    )
    # Every classic eight-byte 0x777 record occupies five ring words.
    producer_index = 5 * len(request_frames)
    message_address = (
        0xFFD24000
        + signer_abi["response_controller"] * 0x200
        + signer_abi["response_resource"] * 0x20
    )


    scenario = _scenario(
        name=(
            "tss3-dynamic-whole-request-signer-helper-success"
            if command_completed
            else (
                "tss3-dynamic-whole-request-signer-helper-timeout"
                if nvm_granted
                else "tss3-dynamic-whole-request-signer-nvm-deferred"
            )
        ),
        entry=_resolved("exact-codeflash-indirect-call-trampoline", trampoline),
        contract=contract,
        max_instructions=200000,
        stop=trampoline + 4,
        registers={
            "r12": HELPER_TRANSIT_BASE,
            **{f"r{reg}": 0x5A000000 | reg for reg in (2, *range(20, 30))},
        },
        memory=[
            {
                "address": _hx(LOCAL_RAM),
                "size": LOCAL_RAM_SIZE,
                "fill": 0,
                "evidence": "scenario: zeroed application LocalRAM baseline",
            },
            {
                "address": _hx(CONFIG_BASE),
                "hex": config.hex(),
                "evidence": "exact dump-resolved universal runtime config",
            },
            {
                "address": _hx(state_base),
                "hex": bytes(state).hex(),
                "evidence": "resident-initialized request-signer state",
            },
            {
                "address": _hx(request["ring_producer"]),
                "hex": producer_index.to_bytes(2, "little").hex() + "000000000000",
                "evidence": "four complete request records pending at the producer",
            },
            {
                "address": _hx(request["ring_base"]),
                "hex": ring.hex(),
                "evidence": "four exact classic 0x777 request records",
            },
            *_command_five_rows(contract, nvm_granted=nvm_granted),
        ],
        checks=[
            {
                "name": "NVM grant determines actual ICU-S submission",
                "kind": "event-count",
                "operation": "icus-command",
                "equals": "1" if nvm_granted else "0",
            },
            {
                "name": "native engine state distinguishes submitted from deferred work",
                "kind": "memory",
                "address": _hx(command5_globals - 0x34),
                "size": 1,
                "equals_hex": "d2" if nvm_granted else "e1",
            },
            {
                "name": "whole helper returns through exact indirect-call trampoline",
                "kind": "register",
                "register": "PC",
                "equals": _hx(trampoline + 4),
            },
            {
                "name": "whole helper assembles one four-frame request",
                "kind": "memory",
                "address": _hx(state_base + 8),
                "size": 4,
                "equals_hex": "01000000",
            },
            {
                "name": "whole helper counts one lower response transmit",
                "kind": "memory",
                "address": _hx(state_base + 16),
                "size": 4,
                "equals_hex": "01000000",
            },
            {
                "name": "whole helper emits one modeled CAN response",
                "kind": "event-count",
                "operation": "can-tx",
                "equals": "1",
            },
            {
                "name": "whole helper routes the response CAN identifier",
                "kind": "memory",
                "address": _hx(message_address),
                "size": 4,
                "equals_hex": _le(request["response_id"], 4),
            },
            {
                "name": "whole helper packs private response magic",
                "kind": "memory",
                "address": _hx(message_address + 0xC),
                "size": 1,
                "equals_hex": "c9",
            },
        ],
    )
    expected_response = "c90100fe51122334" if command_completed else "c90102fe00000000"
    scenario["checks"].extend([
        {
            "name": "whole helper exposes the command result",
            "kind": "memory",
            "address": _hx(state_base + 20),
            "size": 4,
            "equals_hex": "00010010" if command_completed else "02000110",
        },
        {
            "name": "whole helper packs the complete response status",
            "kind": "memory",
            "address": _hx(message_address + 0xC),
            "size": 8,
            "equals_hex": expected_response,
        },
    ])
    if nvm_granted:
        scenario["checks"].extend([
            {
                "name": "native engine submits command five with selector four",
                "kind": "memory",
                "address": "0xFFC5D000",
                "size": 4,
                "equals_hex": "05000400",
            },
            {
                "name": "native engine retains its own complete authentication input",
                "kind": "memory",
                "address": _hx(command5_globals - 0x17C),
                "size": 36,
                "equals_hex": (b"\x00\x8a" + SAFE_APPLICATION).hex() + "000100001014",
            },
        ])
    for register, expected in {
        "sp": STACK, "gp": contract["execution"]["gp"], "tp": contract["execution"]["tp"],
        **{f"r{reg}": 0x5A000000 | reg for reg in (2, *range(20, 30))},
    }.items():
        scenario["checks"].append({
            "name": f"whole helper preserves caller {register}",
            "kind": "register",
            "register": register,
            "equals": _hx(expected),
        })
    if command_completed:
        scenario["checks"].append({
            "name": "whole helper counts one successful signature",
            "kind": "memory",
            "address": _hx(state_base + 12),
            "size": 4,
            "equals_hex": "01000000",
        })
        scenario["events"] = command_completion_events(contract, 2000)
    scenario["artifacts"] = [
        {
            "address": _hx(HELPER_TRANSIT_BASE),
            "path": str(helper_path),
            "sha256": helper_sha,
            "executable": True,
            "evidence": "current built universal request-signer helper",
        }
    ]
    return scenario


def _timeout_input_lifetime_scenario(
    contract: dict[str, Any], *, helper_path: Path, trampoline: int,
) -> dict[str, Any]:
    """A later request must not alter an earlier command's native input copy."""
    scenario = _whole_helper_scenario(
        contract, helper_path=helper_path, trampoline=trampoline, command_completed=False,
    )
    scenario["name"] = "tss3-dynamic-whole-helper-timeout-input-lifetime"
    request = contract["request"]
    header = request["request_record_header"]
    second_application = bytes(range(28))
    records = b"".join(
        header.to_bytes(4, "little")
        + (header ^ 0xFFFFFFFF).to_bytes(4, "little")
        + request["request_id"].to_bytes(4, "little")
        + frame
        for frame in build_request(second_application, 2)
    )
    scenario["memory"].extend([
        {
            "address": _hx(request["ring_base"] + 80),
            "hex": records.hex(),
            "evidence": "second complete request with a different authentication input",
        },
        {
            "address": _hx(request["ring_producer"]),
            "hex": _le(40, 2),
            "evidence": "both transactions are pending before the helper starts",
        },
    ])
    state = contract["memory"]["state_base"]
    # Adapt the one-request postconditions; retain the command-count, native
    # input-copy, ABI, and timeout checks from the underlying scenario.
    for check in scenario["checks"]:
        if check.get("address") == _hx(state + 8):
            check["equals_hex"] = _le(2, 4)
            check["name"] = check["name"].replace("one", "two")
    # Complete the first timeout response after its mailbox request and before
    # the second request reaches the same mailbox.
    scenario["events"] = [{
        "kind": "can-tx-complete",
        "buffer": (
            contract["signer_abi"]["response_controller"] * 16
            + contract["signer_abi"]["response_resource"]
        ),
        "after_instructions": 23_000,
        "evidence": (
            "External bus completion between the first timeout response and "
            "the second request's response"
        ),
    }]
    scenario["checks"].extend([
        {
            "name": "second request replaces helper scratch while native input stays intact",
            "kind": "memory",
            "address": _hx(contract["memory"]["scratch_base"] + 18),
            "size": 28,
            "equals_hex": second_application.hex(),
        },
        {
            "name": "in-flight engine points to native storage",
            "kind": "memory",
            "address": _hx(contract["signer_abi"]["command5_globals"] - 0x60),
            "size": 4,
            "equals_hex": _le(contract["signer_abi"]["command5_globals"] - 0x17C, 4),
        },
    ])
    return scenario


def _producer_reload_scenario(
    contract: dict[str, Any], *, helper_path: Path, trampoline: int,
) -> dict[str, Any]:
    """Publish another record while the synchronous command is still running."""
    scenario = _whole_helper_scenario(
        contract, helper_path=helper_path, trampoline=trampoline, command_completed=True,
    )
    scenario["name"] = "tss3-dynamic-whole-helper-producer-reload"
    request = contract["request"]
    header = request["request_record_header"]
    record = (
        _le(header, 4) + _le(header ^ 0xFFFFFFFF, 4)
        + _le(request["request_id"] + 1, 4) + "00" * 8
    )
    scenario["events"].extend([
        {
            "kind": "memory-write",
            "after_instructions": 2000,
            "address": _hx(request["ring_base"] + 20 * 4),
            "data_hex": record,
            "evidence": "scenario: unrelated classic record arrives during command-five wait",
        },
        {
            "kind": "memory-write",
            "after_instructions": 2000,
            "address": _hx(request["ring_producer"]),
            "data_hex": _le(25, 2),
            "evidence": "scenario: producer publishes the new record before helper returns",
        },
    ])
    scenario["checks"].append({
        "name": "helper reloads producer after signing and consumes the arriving record",
        "kind": "memory",
        "address": _hx(contract["memory"]["state_base"] + 32),
        "size": 2,
        "equals_hex": _le(25, 2),
    })
    return scenario


def _lapped_cursor_scenario(
    contract: dict[str, Any], *, helper_path: Path, trampoline: int,
) -> dict[str, Any]:
    """A private cursor the producer lapped onto a record's middle skips to the producer."""
    scenario = _whole_helper_scenario(
        contract, helper_path=helper_path, trampoline=trampoline, command_completed=True,
    )
    scenario["name"] = "tss3-dynamic-whole-helper-lapped-cursor"
    state = contract["memory"]["state_base"]
    producer = bytes.fromhex(next(
        row["hex"] for row in scenario["memory"]
        if row["address"] == _hx(contract["request"]["ring_producer"])
    ))[:2]
    state_row = next(row for row in scenario["memory"] if row["address"] == _hx(state))
    state_bytes = bytearray(bytes.fromhex(state_row["hex"]))
    state_bytes[7] = 2  # a partial assembly from before the lap
    state_bytes[32:34] = (2).to_bytes(2, "little")  # the first record's CAN ID word
    state_row["hex"] = state_bytes.hex()
    state_row["evidence"] = "private cursor lapped into the first record with a partial assembly"
    scenario["events"] = []
    scenario["checks"] = [check for check in scenario["checks"] if check["kind"] == "register"]
    scenario["checks"].extend([
        {"name": "lapped cursor submits no command", "kind": "event-count",
         "operation": "icus-command", "equals": "0"},
        {"name": "lapped cursor transmits nothing", "kind": "event-count",
         "operation": "can-tx", "equals": "0"},
        {"name": "helper counts no request", "kind": "memory",
         "address": _hx(state + 8), "size": 4, "equals_hex": "00000000"},
        {"name": "helper resyncs the private cursor to the producer", "kind": "memory",
         "address": _hx(state + 32), "size": 2, "equals_hex": producer.hex()},
        {"name": "helper drops the partial assembly", "kind": "memory",
         "address": _hx(state + 7), "size": 1, "equals_hex": "00"},
        {"name": "helper holds no transaction", "kind": "memory",
         "address": _hx(state + 35), "size": 1, "equals_hex": "00"},
    ])
    return scenario


def _icus_scenarios(contract: dict[str, Any]) -> list[dict[str, Any]]:
    base = contract["signer_abi"]["command5_globals"]
    submit = _scenario(
        name="tss3-dynamic-icus-command-five-submit",
        entry=ICUS_SUBMIT_ENTRY,
        contract=contract,
        max_instructions=500,
        registers={"r6": INPUT},
        memory=[
            {
                "address": _hx(INPUT),
                "hex": "2001befe4001befe",
                "evidence": "scenario: command descriptor and key pointers",
            },
            {
                "address": _hx(INPUT + 0x20),
                "hex": "443322118000000003000000",
                "evidence": "scenario: message, length, and selector",
            },
            {
                "address": _hx(INPUT + 0x40),
                "hex": "88776655",
                "evidence": "scenario: nonzero key input",
            },
            {
                "address": _hx(base - 0x34),
                "hex": "e1",
                "evidence": "dump-relative ICU-S idle state",
            },
            {
                "address": "0xFFC5D00C",
                "hex": "00000000",
                "evidence": "ICU-S not-busy status",
            },
            {
                "address": "0xFFC5D014",
                "hex": "00000000",
                "evidence": "ICU-S companion ready status",
            },
        ],
        checks=[
            {
                "name": "command-five engine returns success",
                "kind": "register",
                "register": "r10",
                "equals": "0",
            },
            _return_check("command-five engine returns through caller link"),
            {
                "name": "firmware submits one ICU-S command",
                "kind": "event-count",
                "operation": "icus-command",
                "equals": "1",
            },
            {
                "name": "command engine retains message input",
                "kind": "memory",
                "address": _hx(base - 0x60),
                "size": 4,
                "equals_hex": "44332211",
            },
            {
                "name": "command engine retains key input",
                "kind": "memory",
                "address": _hx(base - 0x5C),
                "size": 4,
                "equals_hex": "88776655",
            },
            {
                "name": "command engine enters command-five in-flight state",
                "kind": "memory",
                "address": _hx(base - 0x34),
                "size": 1,
                "equals_hex": "d2",
            },
        ],
    )
    input_callback = _scenario(
        name="tss3-dynamic-icus-command-five-input-callback",
        entry=ICUS_INPUT_ENTRY,
        contract=contract,
        max_instructions=200,
        memory=[
            {
                "address": _hx(base - 0x74),
                "hex": "0100000000000000",
                "evidence": "dump-relative input block count and cursor",
            },
            {
                "address": _hx(base - 0x60),
                "hex": "0002befe",
                "evidence": "dump-relative input pointer",
            },
            {
                "address": _hx(base - 0x50),
                "hex": "fffd4101",
                "evidence": "dump-relative inverted input pointer",
            },
            {
                "address": _hx(INPUT_BLOCK),
                "hex": "112233445566778899aabbccddeeff00",
                "evidence": "scenario: authenticated input block",
            },
        ],
        checks=[
            {
                "name": "command-five input callback returns success",
                "kind": "register",
                "register": "r10",
                "equals": "0",
            },
            _return_check("command-five input callback returns through caller link"),
            {
                "name": "native callback feeds the fourth input word",
                "kind": "memory",
                "address": "0xFFC5D004",
                "size": 4,
                "equals_hex": "ddeeff00",
            },
            {
                "name": "native callback advances input pointer",
                "kind": "memory",
                "address": _hx(base - 0x60),
                "size": 4,
                "equals_hex": "1002befe",
            },
            {
                "name": "native callback advances input cursor",
                "kind": "memory",
                "address": _hx(base - 0x70),
                "size": 4,
                "equals_hex": "01000000",
            },
            {
                "name": "native input callback acknowledges ICU-S",
                "kind": "memory",
                "address": "0xFFC5D024",
                "size": 4,
                "equals_hex": "01000000",
            },
        ],
    )
    output_callback = _scenario(
        name="tss3-dynamic-icus-command-five-output-callback",
        entry=ICUS_OUTPUT_ENTRY,
        contract=contract,
        max_instructions=200,
        memory=[
            {
                "address": _hx(base - 0x6C),
                "hex": "0100000000000000",
                "evidence": "dump-relative output block count and cursor",
            },
            {
                "address": _hx(base - 0x5C),
                "hex": "0003befe",
                "evidence": "dump-relative output pointer",
            },
            {
                "address": _hx(base - 0x4C),
                "hex": "fffc4101",
                "evidence": "dump-relative inverted output pointer",
            },
            {
                "address": _hx(OUTPUT_BLOCK),
                "hex": "00" * 16,
                "evidence": "scenario: command-five output block",
            },
            {
                "address": "0xFFC5D008",
                "hex": "11223344",
                "evidence": "scenario: supplied ICU-S output word",
            },
        ],
        checks=[
            {
                "name": "command-five output callback returns success",
                "kind": "register",
                "register": "r10",
                "equals": "0",
            },
            _return_check("command-five output callback returns through caller link"),
            {
                "name": "native callback copies four ICU-S output words",
                "kind": "memory",
                "address": _hx(OUTPUT_BLOCK),
                "size": 16,
                "equals_hex": "11223344" * 4,
            },
            {
                "name": "native callback advances output pointer",
                "kind": "memory",
                "address": _hx(base - 0x5C),
                "size": 4,
                "equals_hex": "1003befe",
            },
            {
                "name": "native callback advances output cursor",
                "kind": "memory",
                "address": _hx(base - 0x68),
                "size": 4,
                "equals_hex": "01000000",
            },
            {
                "name": "native output callback acknowledges ICU-S",
                "kind": "memory",
                "address": "0xFFC5D024",
                "size": 4,
                "equals_hex": "02000000",
            },
        ],
    )
    return [submit, input_callback, output_callback]


def _stage_scenarios(
    contract: dict[str, Any], *, staging_path: Path, staging: dict[str, Any],
    resident_path: Path, helper_path: Path,
) -> list[dict[str, Any]]:
    """Execute the built self-resolving stage on exact CodeFlash.

    The stage scans CodeFlash, writes the boot/config handoff, runs the stock
    boot calls, and copies the resident and helper. The stock boot callees and
    the resident entry are stop addresses; _resident_scenarios continues from
    that entry.
    """
    staging_path = staging_path.resolve()
    artifact = {
        "address": _hx(STAGING_BASE),
        "path": str(staging_path),
        "sha256": hashlib.sha256(staging_path.read_bytes()).hexdigest(),
        "executable": True,
        "evidence": "current built self-resolving stage",
    }
    config = b"".join(
        int(contract["runtime_config"][name]).to_bytes(4, "little") for name in CONFIG_FIELDS
    )
    boot_calls = contract["boot_calls"]
    stock_boot = int(contract["boot"]["boot_application_handoff"], 16)
    install = int(staging["install"], 16)
    handoff = int(staging["resident_handoff"], 16)
    stock_handoff = int(staging["stock_handoff"], 16)
    fail_loop = int(staging["fail_loop"], 16)
    baseline = {
        "address": _hx(LOCAL_RAM),
        "size": LOCAL_RAM_SIZE,
        "fill": 0xA5,
        "evidence": "scenario-owned nonzero LocalRAM baseline",
    }
    preserved = (23, *range(25, 30))

    resolver = _scenario(
        name="tss3-dynamic-stage-resolves-boot-handoff",
        entry=_resolved("built-self-resolving-stage", STAGING_BASE),
        contract=contract,
        max_instructions=60_000_000,
        stop=boot_calls[0],
        registers={"r10": 0x5A00000A, **{f"r{reg}": 0x5A000000 | reg for reg in preserved}},
        memory=[baseline],
        checks=[
            {
                "name": "stage reaches the first stock boot call",
                "kind": "register",
                "register": "PC",
                "equals": _hx(boot_calls[0]),
            },
            {
                "name": "on-device resolver reports success",
                "kind": "register",
                "register": "r10",
                "equals": "0",
            },
            {
                "name": "stage loads the first boot target",
                "kind": "register",
                "register": "r12",
                "equals": _hx(boot_calls[0]),
            },
            {
                "name": "stage walks the five boot targets from their first word",
                "kind": "register",
                "register": "r20",
                "equals": _hx(RESOLVER_OUTPUT_BASE),
            },
            {
                "name": "stage runs five boot calls",
                "kind": "register",
                "register": "r21",
                "equals": "5",
            },
            {
                "name": "stage releases its resolver stack word",
                "kind": "register",
                "register": "sp",
                "equals": _hx(STACK),
            },
            {
                "name": "resolver reports the stock boot handoff through the stack word",
                "kind": "memory",
                "address": _hx(STACK - 8),
                "size": 4,
                "equals_hex": _le(stock_boot, 4),
            },
            {
                "name": "on-device resolver writes the five boot targets",
                "kind": "memory",
                "address": _hx(RESOLVER_OUTPUT_BASE),
                "size": 20,
                "equals_hex": "".join(_le(target, 4) for target in boot_calls),
            },
            {
                "name": "on-device resolver writes the host-resolved runtime config",
                "kind": "memory",
                "address": _hx(CONFIG_BASE),
                "size": len(config),
                "equals_hex": config.hex(),
            },
            *(
                {
                    "name": f"resolver preserves caller r{reg}",
                    "kind": "register",
                    "register": f"r{reg}",
                    "equals": _hx(0x5A000000 | reg),
                }
                for reg in preserved
            ),
        ],
    )
    resident = resident_path.read_bytes()
    helper = helper_path.read_bytes()
    copies = _scenario(
        name="tss3-dynamic-stage-installs-resident-and-helper",
        entry=_resolved("built-stage-install", install),
        contract=contract,
        max_instructions=20000,
        stop=handoff,
        registers={"r10": 0},
        memory=[baseline],
        checks=[
            {
                "name": "install hands control to the resident entry",
                "kind": "register",
                "register": "PC",
                "equals": _hx(handoff),
            },
            {
                "name": "install keeps the validity result",
                "kind": "register",
                "register": "r10",
                "equals": "0",
            },
            {
                "name": "install keeps the stack",
                "kind": "register",
                "register": "sp",
                "equals": _hx(STACK),
            },
            {
                "name": "install copies the resident with its fetch guard",
                "kind": "memory",
                "address": _hx(contract["memory"]["state_base"]),
                "size": len(resident),
                "equals_hex": resident.hex(),
            },
            {
                "name": "install copies the GlobalRAM helper with its fetch guard",
                "kind": "memory",
                "address": _hx(HELPER_TRANSIT_BASE),
                "size": len(helper),
                "equals_hex": helper.hex(),
            },
            {
                "name": "install publishes the resident",
                "kind": "sync-count",
                "operation": "SYNCP",
                "equals": "2",
            },
            {
                "name": "install publishes the helper",
                "kind": "sync-count",
                "operation": "SYNCI",
                "equals": "2",
            },
        ],
    )
    handoff_jump = _scenario(
        name="tss3-dynamic-stage-returns-to-stock-boot",
        entry=_resolved("built-stage-stock-handoff", stock_handoff),
        contract=contract,
        max_instructions=100,
        stop=boot_calls[0],
        registers={"r22": stock_boot, "r10": 0x5A00000A},
        memory=[],
        checks=[
            {
                "name": "stock handoff reaches the stock boot calls",
                "kind": "register",
                "register": "PC",
                "equals": _hx(boot_calls[0]),
            },
            {
                # The stock entry's `prepare {r29, lp}, 1` owns the next 12 bytes.
                "name": "stock handoff leaves the stack to the stock prologue",
                "kind": "register",
                "register": "sp",
                "equals": _hx(STACK - 12),
            },
            {
                "name": "stock handoff preserves r10",
                "kind": "register",
                "register": "r10",
                "equals": "0x5A00000A",
            },
        ],
    )
    stranded = _scenario(
        name="tss3-dynamic-stage-stays-put-without-stock-boot",
        entry=_resolved("built-stage-stock-handoff", stock_handoff),
        contract=contract,
        max_instructions=64,
        stop=boot_calls[0],
        registers={"r22": 0xFFFFFFFF},
        memory=[],
        checks=[{
            "name": "stage without a stock entry stays in its fail loop",
            "kind": "register",
            "register": "PC",
            "equals": _hx(fail_loop),
        }],
    )
    stranded["expected_termination"] = "instruction-budget"
    for scenario in (resolver, copies, handoff_jump, stranded):
        scenario["artifacts"] = [artifact]
    return [resolver, copies, handoff_jump, stranded]


def _tick_call_gadget(work: Path, *, request_count: int) -> dict[str, Any]:
    """Assemble the resident scenarios' stand-ins for the stock foreground callees.

    Each of the ten stock loop-call slots gets an entry that counts its calls
    in TICK_CALL_COUNTERS[index] and returns through lp. The record-dispatch
    slot also copies the resident's request count to
    TICK_DISPATCH_REQUEST_COUNT. `return` is the plain return standing in for
    the stock context initializer and startup-final call. Only r10 and r11 are
    clobbered, as any stock callee may.
    """
    work.mkdir(parents=True, exist_ok=True)
    source = work / "tick_calls.S"
    source.write_text(
        "/* Scenario stand-ins for the stock foreground callees. */\n"
        "    .section .text\n"
        + "".join(
            f"    .global tick_call_{index}\ntick_call_{index}:\n"
            + (
                f"    mov 0x{request_count:08X}, r10\n"
                "    ld.w 0[r10], r11\n"
                f"    mov 0x{TICK_DISPATCH_REQUEST_COUNT:08X}, r10\n"
                "    st.w r11, 0[r10]\n"
                if index == LOOP_DISPATCH_RECORD else ""
            )
            + f"    mov 0x{TICK_CALL_COUNTERS + 4 * index:08X}, r10\n"
            "    ld.w 0[r10], r11\n"
            "    add 1, r11\n"
            "    st.w r11, 0[r10]\n"
            "    jmp [lp]\n"
            for index in range(len(LOOP_CALL_NAMES))
        )
        + "    .global tick_call_return\ntick_call_return:\n"
        "    jmp [lp]\n",
        encoding="utf-8",
    )
    compiled = compile_asm(
        work=work, source=source.name, stem="tick_calls",
        vma=TICK_CALL_GADGET_BASE, symbols={}, source_in_repo=False,
    )
    nm = str(compiled["nm"])
    slots = [nm_symbol(nm, f"tick_call_{index}") for index in range(len(LOOP_CALL_NAMES))]
    entry = nm_symbol(nm, "tick_call_return")
    if any(slot is None for slot in slots) or entry is None:
        raise RuntimeError("tick-call stand-in symbols missing")
    blob = work / "tick_calls.bin"
    return {
        "path": blob,
        "sha256": hashlib.sha256(blob.read_bytes()).hexdigest(),
        "slots": slots,
        "return": entry,
    }


def _resident_stage(
    contract: dict[str, Any], name: str, *, helper_path: Path, resident_path: Path,
    tick_calls: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, int]]:
    """Cold-start the built resident from its entry on exact CodeFlash.

    Returns the scenario skeleton and its runtime config. The stock context
    initializer and startup-final call resolve to the plain-return stand-in and
    the startup span is empty; the GNU lifecycle run walks the real walker and
    its exact shadow copy.
    The ten stock foreground loop calls resolve to the counting stand-ins. The
    stock foreground leaves the TAUJ0 channel-3 interrupt masked and polls its
    request flag as the tick; the resident's `clr1` acknowledges it.
    """
    helper_path = helper_path.resolve()
    resident_path = resident_path.resolve()
    resident = resident_path.read_bytes()
    helper = helper_path.read_bytes()
    config = dict(contract["runtime_config"])
    config.update(
        context_init=tick_calls["return"],
        startup_first=config["startup_after"],
        startup_final=tick_calls["return"],
        profile_gate=PROFILE_GATE_BYTE,
    )
    config.update(zip(LOOP_CALL_NAMES, tick_calls["slots"], strict=True))
    scenario = _scenario(
        name=name,
        entry=_resolved("built-resident-entry", RESIDENT_BASE),
        contract=contract,
        max_instructions=0,
        registers={"RBASE": 0, "INTBP": contract["receive"]["intbp"], "CTPC": 0, "CTPSW": 0},
        memory=[
            *_stock_receive_rows(contract),
            *_command_five_rows(contract),
            {
                "address": _hx(CONFIG_BASE),
                "hex": b"".join(
                    int(config[field]).to_bytes(4, "little") for field in CONFIG_FIELDS
                ).hex(),
                "evidence": "runtime config with the scenario stand-ins for the stock callees",
            },
        ],
        checks=[],
    )
    scenario["artifacts"] = [
        {
            "address": _hx(RESIDENT_BASE),
            "path": str(resident_path),
            "sha256": hashlib.sha256(resident).hexdigest(),
            "executable": True,
            "evidence": "current built resident, entered at its architectural entry",
        },
        {
            "address": _hx(HELPER_TRANSIT_BASE),
            "path": str(helper_path),
            "sha256": hashlib.sha256(helper).hexdigest(),
            "executable": True,
            "evidence": "current built universal request-signer helper",
        },
        {
            "address": _hx(TICK_CALL_GADGET_BASE),
            "path": str(tick_calls["path"]),
            "sha256": tick_calls["sha256"],
            "executable": True,
            "evidence": "scenario: counting stand-ins for the stock foreground callees",
        },
    ]
    return scenario, config


def _resident_scenarios(
    contract: dict[str, Any], *, helper_path: Path, resident_path: Path,
    tick_calls: dict[str, Any],
) -> list[dict[str, Any]]:
    """Drive the built resident's live loop through complete requests.

    Four `0x777` frames arrive through the stock receive interrupt, command-5
    completion is injected inside the stock wrapper's poll, and the signed
    response must reach the lower-CAN mailbox. The idle scenario services the
    frames from the idle poll, then takes an unpaired and a paired tick. The
    tick scenario raises the frames two instructions after the tick request:
    the stock ISR returns them to the ring before the resident's next poll,
    and that poll tests the tick flag before the producer, so the end-of-tick
    fallback call signs them; the record-dispatch stand-in records the request
    count each tick observes. On every registered target the wrapper's poll
    runs from about 700 to 23000 instructions after the frames arrive on the
    idle path and from about 1900 to 24000 on the tick path; the injected
    completion lands about 6000 instructions into either window.
    """
    request = contract["request"]
    signer_abi = contract["signer_abi"]
    state_base = contract["memory"]["state_base"]
    message_address = (
        0xFFD24000
        + signer_abi["response_controller"] * 0x200
        + signer_abi["response_resource"] * 0x20
    )

    def clock(at: int) -> dict[str, Any]:
        return {
            "kind": "clock",
            "after_instructions": at,
            "p_bus_cycles": 400000,
            "evidence": "one TAUJ0 channel-3 underflow raises the polled tick",
        }

    def frames(sequence: int, at: Callable[[int], int]) -> list[dict[str, Any]]:
        return [
            {
                "kind": "can-rx",
                "after_instructions": at(index),
                "fifo": contract["receive"]["fifo"],
                "boundary": "post-filter",
                "can_id": _hx(request["request_id"]),
                "data_hex": frame.hex(),
                "label": request["request_rule_label"],
                "evidence": "dump-resolved functional request after acceptance filtering",
            }
            for index, frame in enumerate(build_request(SAFE_APPLICATION, sequence))
        ]

    def memory_check(name: str, address: int, size: int, expected: bytes) -> dict[str, Any]:
        return {
            "name": name, "kind": "memory", "address": _hx(address),
            "size": size, "equals_hex": expected.hex(),
        }

    def signed_request(sequence: int) -> list[dict[str, Any]]:
        """Postconditions of one request assembled, signed, and answered."""
        header = request["request_record_header"]
        records = b"".join(
            header.to_bytes(4, "little")
            + (header ^ 0xFFFFFFFF).to_bytes(4, "little")
            + request["request_id"].to_bytes(4, "little")
            + frame
            for frame in build_request(SAFE_APPLICATION, sequence)
        )
        return [
            memory_check(
                "startup reclaims the resident entry prefix as state",
                state_base, 8, b"A8CL" + bytes((3, 1, sequence, 0)),
            ),
            memory_check(
                "resident counts one assembled, signed, and answered request",
                state_base + 8, 12, bytes.fromhex("01000000") * 3,
            ),
            memory_check(
                "helper records wrapper success, completion, status zero, and sixteen output bytes",
                state_base + 20, 4, bytes.fromhex("00010010"),
            ),
            memory_check(
                "first authenticated epoch starts at message one with the private cursor at twenty words",
                state_base + 24, 12, bytes.fromhex("010000000100010114000500"),
            ),
            memory_check(
                "stock receive ISR publishes four records",
                request["ring_producer"], 2, (20).to_bytes(2, "little"),
            ),
            memory_check(
                "private cursor leaves the stock consumer cursor at zero",
                request["ring_producer"] + 2, 2, bytes(2),
            ),
            memory_check(
                "stock receive ISR preserves request identity and bytes",
                request["ring_base"], len(records), records,
            ),
            {
                "name": "four hardware request frames are accepted",
                "kind": "event-count", "operation": "can-rx", "equals": "4",
            },
            {
                "name": "native ISR drains the hardware FIFO",
                "kind": "event-count", "operation": "can-rx-pop", "equals": "4",
            },
            {
                "name": "native engine submits command five with selector four",
                "kind": "event-count", "operation": "icus-command", "equals": "1",
            },
            {
                "name": "one modeled CAN response is transmitted",
                "kind": "event-count", "operation": "can-tx", "equals": "1",
            },
            memory_check(
                "lower CAN writer routes the response CAN identifier",
                message_address, 4, request["response_id"].to_bytes(4, "little"),
            ),
            memory_check(
                "response carries magic, sequence, success, complement, and the supplied CMAC prefix",
                message_address + 0xC, 8,
                bytes((0xC9, sequence, 0, sequence ^ 0xFF, 0x51, 0x12, 0x23, 0x34)),
            ),
            memory_check(
                "response leaves its software confirmation handle for native Tx completion",
                signer_abi["response_confirmation_slot"], 2, (0x00F0).to_bytes(2, "little"),
            ),
            {
                "name": "foreground acknowledges the timer request",
                "kind": "memory", "address": "0xFFFFB110", "size": 2, "equals_hex": "cf00",
            },
            {
                "name": "resident returns to its poll with the entry stack",
                "kind": "register", "register": "sp", "equals": _hx(STACK),
            },
            {
                "name": "every interrupt has returned",
                "kind": "register", "register": "ISPR", "equals": "0",
            },
        ]

    def ticks(
        config: dict[str, int], count: int, profile_calls: int,
        request_count: int, gate: int | None = None,
    ) -> list[dict[str, Any]]:
        """Postconditions of the resident's tick branch after `count` ticks."""
        calls = (profile_calls, *([count] * 8), profile_calls)
        checks = [
            memory_check(
                "stock tick counter advances once per tick",
                config["tick_counter"], 1, bytes((count,)),
            ),
            memory_check(
                "every tick replays the eight unconditional stock calls; the profile pair only while the gate is 0x5A",
                TICK_CALL_COUNTERS, 40,
                b"".join(call.to_bytes(4, "little") for call in calls),
            ),
            memory_check(
                "record dispatch observes the request count left by the path that serviced the frames",
                TICK_DISPATCH_REQUEST_COUNT, 4, request_count.to_bytes(4, "little"),
            ),
        ]
        if gate is not None:
            checks.append(memory_check(
                "profile gate byte holds the scenario value", PROFILE_GATE_BYTE, 1, bytes((gate,)),
            ))
        return checks

    def staged(name: str) -> tuple[dict[str, Any], dict[str, int]]:
        return _resident_stage(
            contract, name, helper_path=helper_path, resident_path=resident_path,
            tick_calls=tick_calls,
        )

    idle, config = staged("tss3-dynamic-resident-idle-request")
    unpaired_tick, paired_tick = 30_000, 50_000
    idle["max_instructions"] = paired_tick + 1_000
    idle["expected_termination"] = "instruction-budget"
    idle["events"] = [
        *frames(1, lambda index: 200 + 1000 * index),
        *command_completion_events(contract, 10_000),
        clock(unpaired_tick),
        {
            "kind": "memory-write",
            "after_instructions": 45_000,
            "address": _hx(PROFILE_GATE_BYTE),
            "data_hex": "5a",
            "evidence": "stock profile gate value pairs the begin and end calls",
        },
        clock(paired_tick),
    ]
    idle["checks"] = [
        *signed_request(1),
        *ticks(config, count=2, profile_calls=1, request_count=1, gate=0x5A),
    ]

    during_tick, config = staged("tss3-dynamic-resident-tick-request")
    tick = 1_000
    during_tick["max_instructions"] = tick + 13_000
    during_tick["expected_termination"] = "instruction-budget"
    during_tick["events"] = [
        clock(tick),
        *frames(2, lambda index: tick + 2),
        *command_completion_events(contract, 9_000),
    ]
    during_tick["checks"] = [
        *signed_request(2),
        *ticks(config, count=1, profile_calls=0, request_count=0),
    ]
    return [idle, during_tick]


def request_signer_machine_scenarios(
    contract: dict[str, Any], *, helper_path: Path, trampoline: int,
    staging_path: Path, staging: dict[str, Any], resident_path: Path,
    tick_calls: dict[str, Any],
) -> list[dict[str, Any]]:
    return [
        *_stage_scenarios(
            contract, staging_path=staging_path, staging=staging,
            resident_path=resident_path, helper_path=helper_path,
        ),
        *_resident_scenarios(
            contract, helper_path=helper_path, resident_path=resident_path,
            tick_calls=tick_calls,
        ),
        _shadow_copy_scenario(contract),
        _freshness_scenario(contract),
        _ring_scenario(contract),
        _receive_scenario(contract),
        _rscfd_tx_scenario(contract),
        _lower_can_response_scenario(contract),
        _lower_can_completion_scenario(contract),
        _whole_helper_scenario(
            contract, helper_path=helper_path, trampoline=trampoline, command_completed=False,
        ),
        _whole_helper_scenario(
            contract, helper_path=helper_path, trampoline=trampoline, command_completed=True,
        ),
        _whole_helper_scenario(
            contract, helper_path=helper_path, trampoline=trampoline,
            command_completed=False, nvm_granted=False,
        ),
        _timeout_input_lifetime_scenario(
            contract, helper_path=helper_path, trampoline=trampoline,
        ),
        _producer_reload_scenario(contract, helper_path=helper_path, trampoline=trampoline),
        _lapped_cursor_scenario(contract, helper_path=helper_path, trampoline=trampoline),
        *_icus_scenarios(contract),
    ]


def _helper_trampoline(target_name: str, expected_sha256: str) -> int:
    resolved_name, target = resolve_target(target_name)
    codeflash = REPO_ROOT / target["codeflash"]
    image = codeflash.read_bytes()
    if hashlib.sha256(image).hexdigest() != expected_sha256:
        raise RuntimeError(f"{resolved_name}: request-signer machine CodeFlash identity drift")
    # Any exact-CodeFlash `jarl [r12], lp` is sufficient as a model-only
    # trampoline into the executable RAM artifact. Choose the first aligned
    # instance deterministically and stop at its return address.
    pattern = bytes.fromhex("ecc760f9")
    hits = [
        offset for offset in range(0, len(image) - len(pattern) + 1, 2)
        if image[offset:offset + len(pattern)] == pattern
    ]
    if not hits:
        raise RuntimeError(f"{resolved_name}: no exact indirect-call trampoline")
    return hits[0]


def verify_request_signer_target(
    *,
    target: str,
    contract: dict[str, Any],
    helper_path: Path,
    staging_path: Path,
    staging: dict[str, Any],
    resident_path: Path,
    output_dir: Path,
) -> dict[str, Any]:
    output_dir = output_dir.resolve()
    scenario_dir = output_dir / "scenarios"
    report_dir = output_dir / "reports"
    scenario_dir.mkdir(parents=True, exist_ok=True)
    trampoline = _helper_trampoline(target, contract["codeflash_sha256"])
    tick_calls = _tick_call_gadget(
        output_dir / "tick-calls", request_count=contract["memory"]["state_base"] + 8,
    )
    scenarios = request_signer_machine_scenarios(
        contract, helper_path=helper_path, trampoline=trampoline,
        staging_path=staging_path, staging=staging, resident_path=resident_path,
        tick_calls=tick_calls,
    )
    paths: list[Path] = []
    for scenario in scenarios:
        path = scenario_dir / f"{scenario['name']}.json"
        path.write_text(
            json.dumps(scenario, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        paths.append(path)
    reports = run_many(target, paths, report_dir)
    result = {
        "schema": REPORT_SCHEMA,
        "status": "verified-local-execution",
        "target": target,
        "codeflash_sha256": contract["codeflash_sha256"],
        "scenario_count": len(reports),
        "scenarios": [
            {
                "name": report["scenario"],
                "status": report["status"],
                "instruction_count": report["instruction_count"],
                "entry_resolution": report["entry_resolution"],
                "report": report["report_path"],
            }
            for report in reports
        ],
        "evidence_boundary": (
            "exact registered firmware plus dump-resolved contract and P1M-E functional model; "
            "no silicon, timing, vehicle, or provisioned-key claim"
        ),
    }
    (output_dir / "report.json").write_text(
        json.dumps(result, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return result
