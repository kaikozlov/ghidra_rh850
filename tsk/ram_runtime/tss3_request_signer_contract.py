"""Resolve the TSS3 request-signer firmware contract from raw CodeFlash bytes."""
from __future__ import annotations

import hashlib
import struct
from typing import Any

from tools.firmware.p1me_codeflash import validate_codeflash_geometry
from tools.firmware.rh850_instructions import is_jarl22, jarl22_target
from tools.security.build_ephemeral_runtime_manifest import (
    recover_application_gp,
    recover_application_tp,
    recover_boot_handoff,
)

REQUEST_CAN_ID = 0x777
RESPONSE_CAN_ID = 0x7A9
REQUEST_LEN = 8
REQUEST_CALLBACK_MASK = 0x04
STATE_SIZE = 0x24
RESIDENT_BASE = 0xFEBFF9F0
RESIDENT_LIMIT = 0x20C
HELPER_TRANSIT_BASE = 0xFEF07C00
HELPER_TRANSIT_LIMIT = 0x400
HELPER_CODE_LIMIT = 0x398
TAUJ0CNT3 = 0xFFE5001C
TAUJ0_CH3_COUNT_HZ = 80_000_000
TAUJ0_CH3_STEADY_COUNTS = 400_000
IDLE_FAST_MIN_COUNTS = 240_000
REQUEST_RECEIVE_FIFO = 5
REQUEST_INTERRUPT_CHANNEL = 187
REQUEST_INTBP = 0x00020200
FOREGROUND_CALL_OFFSETS = (0x1E, 0x26, 0x2A, 0x2E, 0x32, 0x36, 0x3A, 0x3E, 0x42, 0x4C)
LOOP_CALL_NAMES = tuple(f"loop_call_{index}" for index in range(len(FOREGROUND_CALL_OFFSETS)))
TICK_FLAG_BIT = 4
# Byte ranges the resolver decodes or checks structurally, outside the shape.
FOREGROUND_VARIABLE_RANGES = ((0x04, 0x0E), (0x10, 0x12), (0x14, 0x16), (0x52, 0x54))
FOREGROUND_SHAPE_SHA256 = "d796bce4dd80ee6eb542bffe47c3137d6c2b9dcd686bf9163343408e982af026"
FRESHNESS_ENCODER_SIGNATURE = bytes.fromhex("06f06b08889f0100f309eb35")
COMMAND5_SYNC_SIGNATURE = bytes.fromhex("860761000990c600070808e892004407")
LOWER_CAN_WRITE_SIGNATURE = bytes.fromhex("8607e1f006c8d90007e0250f")
SLOT4_CONFIG_SIGNATURE = bytes.fromhex(
    "0100000004000000000000000000000000000000000000000000cc000f000000"
)
RX_PRODUCER_SHAPE_SIZE = 48
RX_PRODUCER_VARIABLE_BYTES = (7, 13, 31, 33, 43, 44, 45)
RX_PRODUCER_SHAPE_SHA256 = "07374e023aa30c6249c744e41396da47f86a37ade4cabeb0dbd4f7dafc1ad919"
RX_CLASS_BLOCK_MOVEA = bytes.fromhex("3dee")  # movea disp16, r29, r29
RX_PRODUCER_PREFIX = bytes.fromhex("8007e1f18600")
MPU_TABLE_PREFIX = struct.pack(
    "<8I",
    0x00000000,
    0xFEBDFFFC,
    0xFEBF7C00,
    0xFEBFFBFC,
    0xFEBE0000,
    0xFEBE1FFC,
    0xFEBE2000,
    0xFEBE37FC,
)
STARTUP_SHADOW_COPY_SIGNATURE = bytes.fromhex(
    "3e06007cbffe210600000100e505219f0100440a019d44f23306f07d0100f309f1f57f00"
)
STARTUP_SHADOW_SOURCE = 0x00010000
STARTUP_SHADOW_SIZE = 0x7DF0
STARTUP_SHADOW_DESTINATION = 0xFEBF7C00


class ContractError(RuntimeError):
    """The supplied image does not expose one supported signer contract."""


def _need(condition: bool, message: str) -> None:
    if not condition:
        raise ContractError(message)


def _u16(image: bytes, offset: int) -> int:
    return struct.unpack_from("<H", image, offset)[0]


def _u32(image: bytes, offset: int) -> int:
    return struct.unpack_from("<I", image, offset)[0]


def _s16(image: bytes, offset: int) -> int:
    return struct.unpack_from("<h", image, offset)[0]


def _all_occurrences(image: bytes, signature: bytes) -> list[int]:
    hits: list[int] = []
    start = 0
    while True:
        offset = image.find(signature, start)
        if offset < 0:
            return hits
        hits.append(offset)
        start = offset + 1


def _unique_signature(image: bytes, signature: bytes, name: str, *, alignment: int = 2) -> int:
    hits = [offset for offset in _all_occurrences(image, signature) if offset % alignment == 0]
    _need(len(hits) == 1, f"expected one {name} machine signature, found {len(hits)}")
    return hits[0]


def _f181_record(image: bytes, address: int) -> tuple[bytes, str]:
    _need(0 <= address <= len(image) - 16, "application F181 record leaves CodeFlash")
    record = image[address:address + 16]
    text = record.rstrip(b"\0")
    _need(
        bool(text)
        and record == text.ljust(16, b"\0")
        and all(0x30 <= byte <= 0x39 or 0x41 <= byte <= 0x5A for byte in text),
        f"application F181 record at 0x{address:X} is not a padded software ID",
    )
    return record, text.decode("ascii")


def resolve_identity(image: bytes) -> dict[str, Any]:
    candidates: list[tuple[int, list[int]]] = []
    for offset in range(0, len(image) - 0x26, 2):
        body = image[offset:offset + 0x26]
        if (
            body[:10] == bytes.fromhex("06f0010a800b000a4096")
            and body[12:20] == bytes.fromhex("0198c191c6999297")
            and body[22:] == bytes.fromhex("410a0106f0ff53970100c6f500527f00")
        ):
            source = (_u16(body, 10) << 16) + (_u16(body, 20) & ~1)
            candidates.append((offset, [source]))

    for offset in range(0, len(image) - 0x56, 2):
        body = image[offset:offset + 0x56]
        if (
            body[:12] == bytes.fromhex("8007610006e8020a460f0000")
            and is_jarl22(image, offset + 12)
            and body[16:24] == bytes.fromhex("000ae051ca15409e")
            and body[26:34] == bytes.fromhex("01f0c199ddf1939f")
            and body[36:40] == bytes.fromhex("819b409e")
            and body[42:46] == bytes.fromhex("c199939f")
            and body[48:] == bytes.fromhex(
                "410a0106f0ff919bf6edb50d01f0ddf1209e2100410a819b"
                "0106f0ff919bf6f5005240067f00"
            )
        ):
            sources = [
                (_u16(body, 24) << 16) + (_u16(body, 34) & ~1),
                (_u16(body, 40) << 16) + (_u16(body, 46) & ~1),
            ]
            candidates.append((offset, sources))

    _need(
        len(candidates) == 1,
        f"expected one application F181 callback shape, found {len(candidates)}",
    )
    callback, addresses = candidates[0]
    decoded = [_f181_record(image, address) for address in addresses]
    records = [record for record, _ in decoded]
    software_ids = [software_id for _, software_id in decoded]
    f181 = bytes((len(records),)) + b"".join(records)
    return {
        "runtime_software_id": software_ids[0],
        "runtime_software_id_address": addresses[0],
        "firmware_software_id": software_ids[0],
        "firmware_software_id_address": addresses[0],
        "secondary_software_id": software_ids[1] if len(software_ids) > 1 else None,
        "secondary_software_id_address": addresses[1] if len(addresses) > 1 else None,
        "f181_callback": callback,
        "f181_records": software_ids,
        "application_f181_hex": f181.hex(),
    }


def resolve_idle_fast_contract(image: bytes) -> dict[str, Any]:
    timer_tables = []
    for offset in range(0, len(image) - 32 + 1, 4):
        terms = struct.unpack_from("<8I", image, offset)
        if (terms[0], terms[2], terms[4], terms[6]) == (
            16_000, 32_000, 80_000, TAUJ0_CH3_STEADY_COUNTS,
        ):
            timer_tables.append((offset, terms))
    _need(len(timer_tables) == 1, f"expected one TAUJ0 interval table, found {len(timer_tables)}")
    timer_table, terms = timer_tables[0]

    encoded_disp = ((timer_table + 6 * 4) & 0xFFFF) + 1
    reload_pattern = (
        bytes.fromhex("400e0300210f")
        + struct.pack("<H", encoded_disp & 0xFFFF)
        + bytes.fromhex("5f0a070d")
    )
    reload_sites = [
        offset for offset in range(0, len(image) - len(reload_pattern) + 1, 2)
        if image[offset:offset + len(reload_pattern)] == reload_pattern
        and bytes.fromhex("40f6e5ff") in image[max(0, offset - 40):offset]
    ]
    _need(len(reload_sites) == 2, f"expected two TAUJ0 channel-3 reload stores, found {len(reload_sites)}")

    mode_prefix = bytes.fromhex("40f6e5ff000ac804")
    mode_sites = [
        offset for offset in range(0, len(image) - 0x26 + 1, 2)
        if image[offset:offset + len(mode_prefix)] == mode_prefix
        and image[offset + 0x12:offset + 0x14] == bytes.fromhex("c004")
        and image[offset + 0x18:offset + 0x1A] == bytes.fromhex("c204")
        and image[offset + 0x1A:offset + 0x1C] == bytes.fromhex("c404")
        and image[offset + 0x24:offset + 0x26] == bytes.fromhex("c604")
    ]
    _need(len(mode_sites) == 1, f"expected one TAUJ0 mode initializer, found {len(mode_sites)}")

    return {
        "timer": "TAUJ0 channel 3",
        "counter": "TAUJ0CNT3",
        "counter_address": TAUJ0CNT3,
        "count_hz": TAUJ0_CH3_COUNT_HZ,
        "steady_counts": terms[6],
        "steady_period_us": terms[6] * 1_000_000 // TAUJ0_CH3_COUNT_HZ,
        "direction": "down",
        "minimum_remaining_counts": IDLE_FAST_MIN_COUNTS,
        "minimum_remaining_us": IDLE_FAST_MIN_COUNTS * 1_000_000 // TAUJ0_CH3_COUNT_HZ,
        "timer_table": timer_table,
        "reload_stores": reload_sites,
        "mode_initializer": mode_sites[0],
    }


def resolve_execution_contract(image: bytes) -> dict[str, Any]:
    candidates: list[tuple[int, int, list[int], int, int]] = []
    for base in range(0, len(image) - 0x80, 2):
        if image[base:base + 4] != bytes.fromhex("80072100"):
            continue
        pc = base + 4
        calls: list[int] = []
        while is_jarl22(image, pc):
            calls.append(jarl22_target(image, pc))
            pc += 4
        if not 9 <= len(calls) <= 65:
            continue
        if not (
            image[pc:pc + 2] == bytes.fromhex("0032")
            and is_jarl22(image, pc + 2)
            and image[pc + 6:pc + 10] == bytes.fromhex("e0876001")
            and is_jarl22(image, pc + 10)
            and image[pc + 14:pc + 18] == bytes.fromhex("40063f00")
        ):
            continue
        candidates.append((
            base,
            pc,
            calls,
            jarl22_target(image, pc + 2),
            jarl22_target(image, pc + 10),
        ))
    _need(len(candidates) == 1, f"expected one startup/foreground coordinator, found {len(candidates)}")
    coordinator, startup_after, calls, startup_final, foreground = candidates[0]
    startup_calls = calls[1:]
    shadow_calls = [
        address
        for address in startup_calls
        if image[address:address + len(STARTUP_SHADOW_COPY_SIGNATURE)]
        == STARTUP_SHADOW_COPY_SIGNATURE
    ]
    _need(
        len(shadow_calls) == 1,
        f"expected one exact startup shadow-copy call, found {len(shadow_calls)}",
    )
    shadow_copy = {
        "function": shadow_calls[0],
        "source": STARTUP_SHADOW_SOURCE,
        "destination": STARTUP_SHADOW_DESTINATION,
        "size": STARTUP_SHADOW_SIZE,
        "source_first_word_hex": image[
            STARTUP_SHADOW_SOURCE:STARTUP_SHADOW_SOURCE + 4
        ].hex(),
        "source_last_word_hex": image[
            STARTUP_SHADOW_SOURCE + STARTUP_SHADOW_SIZE - 4:
            STARTUP_SHADOW_SOURCE + STARTUP_SHADOW_SIZE
        ].hex(),
    }
    _need(
        STARTUP_SHADOW_DESTINATION + STARTUP_SHADOW_SIZE == RESIDENT_BASE,
        "startup shadow-copy boundary no longer ends immediately before the resident",
    )

    loop = image[foreground:foreground + 92]
    _need(len(loop) == 92, "foreground loop is truncated")
    normalized = bytearray(loop)
    for offset in FOREGROUND_CALL_OFFSETS:
        _need(is_jarl22(image, foreground + offset), f"foreground call missing at +0x{offset:X}")
        normalized[offset:offset + 4] = b"\0" * 4
    for start, end in FOREGROUND_VARIABLE_RANGES:
        normalized[start:end] = b"\0" * (end - start)
    _need(
        hashlib.sha256(bytes(normalized)).hexdigest() == FOREGROUND_SHAPE_SHA256,
        "foreground machine shape is unsupported",
    )

    test, clear = _u16(loop, 0x04), _u16(loop, 0x0A)
    _need(
        (test & 0xFF8F) == 0xE780
        and (clear & 0xFF8F) == 0xA780
        and (test & 0x70) == (clear & 0x70) == (TICK_FLAG_BIT << 4)
        and _u16(loop, 0x06) == _u16(loop, 0x0C),
        "foreground tick test/clear shape is unsupported",
    )
    foreground_flag = _s16(loop, 0x06) & 0xFFFFFFFF
    gp = recover_application_gp(image, calls[0])
    tp = recover_application_tp(image, calls[0])
    # Stock gates its paired profile begin/end calls on this byte equaling 0x5A.
    profile_gate = ((_u16(loop, 0x10) << 16) + (_s16(loop, 0x14) & ~1)) & 0xFFFFFFFF
    tick_counter = (gp + _s16(loop, 0x52)) & 0xFFFFFFFF
    foreground_calls = [jarl22_target(image, foreground + offset) for offset in FOREGROUND_CALL_OFFSETS]
    idle_fast = resolve_idle_fast_contract(image)
    idle_fast.update({
        "foreground_flag": f"{foreground_flag:08X} bit{TICK_FLAG_BIT}",
        "foreground_flag_address": foreground_flag,
        "foreground_flag_bit": TICK_FLAG_BIT,
    })

    return {
        "coordinator": coordinator,
        "context_init": calls[0],
        "startup_first": coordinator + 8,
        "startup_after": startup_after,
        "startup_count": len(calls) - 1,
        "startup_calls": startup_calls,
        "startup_shadow_copy": shadow_copy,
        "startup_final": startup_final,
        "foreground": foreground,
        "foreground_size": len(loop),
        "foreground_shape_sha256": FOREGROUND_SHAPE_SHA256,
        "foreground_flag": foreground_flag,
        "profile_gate": profile_gate,
        "tick_counter": tick_counter,
        "foreground_calls": foreground_calls,
        "gp": gp,
        "tp": tp,
        "idle_fast": idle_fast,
    }


def _resolve_rx_producer(image: bytes) -> int:
    hits: list[int] = []
    start = 0
    while True:
        offset = image.find(RX_PRODUCER_PREFIX, start)
        if offset < 0:
            break
        start = offset + 1
        if offset % 2:
            continue
        normalized = bytearray(image[offset:offset + RX_PRODUCER_SHAPE_SIZE])
        if len(normalized) != RX_PRODUCER_SHAPE_SIZE:
            continue
        for index in RX_PRODUCER_VARIABLE_BYTES:
            normalized[index] = 0
        if hashlib.sha256(bytes(normalized)).hexdigest() == RX_PRODUCER_SHAPE_SHA256:
            hits.append(offset)
    _need(len(hits) == 1, f"expected one software RX producer machine shape, found {len(hits)}")
    return hits[0]


def _resolve_request_path(image: bytes, *, gp: int, tp: int) -> dict[str, Any]:
    producer_function = _resolve_rx_producer(image)
    capacity_table = (tp + (_s16(image, producer_function + 44) & ~1)) & 0xFFFFFFFF
    _need(capacity_table + 2 <= len(image), "RX capacity table is outside CodeFlash")
    # The capacity is firmware-owned geometry: resolve it from the firmware's
    # own table instead of pinning a literal, so a different ring size is a
    # resolved contract rather than a source change. The unique ring-pointer
    # join below validates the capacity against the LocalRAM producer gap.
    ring_words = _u16(image, capacity_table)

    # The producer forms r29 = gp + 6 * class, calls, then materializes the
    # class control block with one `movea disp16, r29, r29`; class 0 owns the
    # request ring.
    block_sites = [
        offset
        for offset in range(producer_function + 0x34, producer_function + 0x4D, 2)
        if image[offset:offset + 2] == RX_CLASS_BLOCK_MOVEA
    ]
    _need(len(block_sites) == 1,
          f"expected one RX class control block address, found {len(block_sites)}")
    ring_producer = (gp + _s16(image, block_sites[0] + 2)) & 0xFFFFFFFF
    ring_bytes = ring_words * 4
    ring_candidates: list[tuple[int, int]] = []
    for offset in range(max(0, capacity_table - 0x100), capacity_table, 2):
        value = _u32(image, offset)
        gap = ring_producer - value
        if 0xFEBE0000 <= value < 0xFEC00000 and 0 <= gap - ring_bytes <= 0x40:
            ring_candidates.append((offset, value))
    _need(len(ring_candidates) == 1, f"expected one RX ring pointer near its capacity table, found {len(ring_candidates)}")
    ring_pointer_entry, ring_base = ring_candidates[0]

    rule_candidates: list[tuple[int, tuple[int, int, int, int]]] = []
    for offset in range(0, len(image) - 16, 4):
        words = struct.unpack_from("<4I", image, offset)
        if (
            words[0] == REQUEST_CAN_ID
            and words[2:] == (0x00002000, 0)
            and words[1] & 0xFFFF == 0
            and 0 < words[1] >> 16 < 0x100
        ):
            rule_candidates.append((offset, words))
    _need(len(rule_candidates) == 1, f"expected one functional 0x777 acceptance rule, found {len(rule_candidates)}")
    request_rule, request_rule_words = rule_candidates[0]

    return {
        "request_id": REQUEST_CAN_ID,
        "response_id": RESPONSE_CAN_ID,
        "ring_words": ring_words,
        "ring_base": ring_base,
        "ring_producer": ring_producer,
        "producer_function": producer_function,
        "capacity_table": capacity_table,
        "ring_pointer_entry": ring_pointer_entry,
        "request_rule": request_rule,
        "request_rule_label": request_rule_words[1] >> 16,
        "request_record_header": (REQUEST_CALLBACK_MASK << 8) | REQUEST_LEN,
    }

def _direct_calls(image: bytes, start: int, size: int) -> list[tuple[int, int]]:
    end = min(len(image) - 4, start + size)
    return [
        (offset, jarl22_target(image, offset))
        for offset in range(start, end + 1, 2)
        if is_jarl22(image, offset)
    ]


def _direct_call_sites(image: bytes, targets: dict[str, int]) -> dict[str, list[int]]:
    sites: dict[int, list[int]] = {target: [] for target in targets.values()}
    for offset in range(0, len(image) - 4, 2):
        if is_jarl22(image, offset):
            target = jarl22_target(image, offset)
            if target in sites:
                sites[target].append(offset)
    return {name: sites[address] for name, address in targets.items()}


def _request_state_gates(
    image: bytes, *, producer_function: int, gp: int,
    producer_sites: list[int] | None = None,
) -> dict[str, dict[str, int]]:
    call_sites = (
        producer_sites
        if producer_sites is not None
        else _direct_call_sites(image, {"producer_function": producer_function})["producer_function"]
    )
    candidates: list[dict[str, dict[str, int]]] = []
    for site in call_sites:
        if site < 48:
            continue
        if (
            image[site - 48:site - 42] == bytes.fromhex("1d08c10ac409")
            and image[site - 42:site - 40] == bytes.fromhex("e19f")
            and image[site - 38:site - 36] == bytes.fromhex("e10f")
            and image[site - 34:site - 30] == bytes.fromhex("010658a8")
        ):
            started_disp = _s16(image, site - 40) & ~1
            online_disp = _s16(image, site - 36) & ~1
            candidates.append({
                "online": {
                    "address": (gp + online_disp) & 0xFFFFFFFF,
                    "size": 2,
                    "value": 0x57A8,
                },
                "started": {
                    "address": (gp + started_disp) & 0xFFFFFFFF,
                    "size": 2,
                    "value": 0x5555,
                },
            })
        elif (
            image[site - 48:site - 46] == bytes.fromhex("9e0f")
            and image[site - 38:site - 36] == bytes.fromhex("fe9f")
            and image[site - 34:site - 30] == bytes.fromhex("130658a8")
        ):
            started_disp = _s16(image, site - 46) & ~1
            online_disp = _s16(image, site - 36) & ~1
            candidates.append({
                "online": {
                    "address": (gp + online_disp) & 0xFFFFFFFF,
                    "size": 2,
                    "value": 0x57A8,
                },
                "started": {
                    "address": (gp + started_disp) & 0xFFFFFFFF,
                    "size": 1,
                    "value": 0x55,
                },
            })
    _need(
        len(candidates) == 1,
        f"expected one request online/started gate shape, found {len(candidates)}",
    )
    for name, row in candidates[0].items():
        _need(
            0xFEBE0000 <= row["address"] < 0xFEC00000,
            f"request {name} gate leaves LocalRAM",
        )
    return candidates[0]


def _resolve_receive_path(
    image: bytes, *, execution: dict[str, Any], request: dict[str, Any],
    producer_sites: list[int] | None = None,
) -> dict[str, Any]:
    service_caller = execution["foreground_calls"][5]
    caller_calls = _direct_calls(image, service_caller, 0x20)
    _need(
        len(caller_calls) >= 2,
        f"foreground communication service exposes only {len(caller_calls)} direct calls",
    )
    service_dispatch = caller_calls[1][1]
    _need(
        image[service_dispatch:service_dispatch + 4] == bytes.fromhex("80072100"),
        "request service dispatcher prologue drift",
    )
    _need(
        image[service_dispatch + 4:service_dispatch + 6] == bytes.fromhex("e40f"),
        "request service dispatcher gate load drift",
    )
    gate_disp = _s16(image, service_dispatch + 6) & ~1
    service_gate = (execution["gp"] + gate_disp) & 0xFFFFFFFF

    dispatch_calls = _direct_calls(image, service_dispatch, 0x80)
    _need(
        len(dispatch_calls) >= 5,
        f"request service dispatcher exposes only {len(dispatch_calls)} direct calls",
    )
    stop_before = dispatch_calls[4][0]

    vector_slot = REQUEST_INTBP + REQUEST_INTERRUPT_CHANNEL * 4
    interrupt_entry = _u32(image, vector_slot)
    _need(
        interrupt_entry % 2 == 0
        and interrupt_entry + 4 <= len(image)
        and image[interrupt_entry:interrupt_entry + 4] == bytes.fromhex("031e94ff"),
        "request receive interrupt vector shape drift",
    )
    return {
        "fifo": REQUEST_RECEIVE_FIFO,
        "interrupt_channel": REQUEST_INTERRUPT_CHANNEL,
        "intbp": REQUEST_INTBP,
        "interrupt_entry": interrupt_entry,
        "service_caller": service_caller,
        "service_dispatch": service_dispatch,
        "service_gate": service_gate,
        "ring_drain": dispatch_calls[3][1],
        "stop_before": stop_before,
        "state_gates": _request_state_gates(
            image,
            producer_function=request["producer_function"],
            producer_sites=producer_sites,
            gp=execution["gp"],
        ),
    }


def _resolve_response_handle(image: bytes, *, lower_can_write: int, gp: int, tp: int) -> dict[str, Any]:
    tables: list[tuple[int, list[tuple[int, int, int, int, int]], int]] = []
    for offset in range(0, len(image) - 50, 2):
        rows = [struct.unpack_from("<5H", image, offset + 10 * index) for index in range(5)]
        row0, row1, row2, row3, row4 = rows
        if not (
            0 < row0[0] <= 0xFF and row0[1:3] == (258, 0) and row0[4] == 0
            and row1[:3] == (7, 258, 3) and row1[4] == 1
            and row2[:2] == (7, 2) and row2[2] < 0x100 and row2[4] == 2
            and row3[:2] == (7, 2) and row3[2] == row2[2] + 1 and row3[4] == 3
            and row1[3] == row0[3] + 3
            and row3[3] == row2[3] + 1
        ):
            continue
        has_fifth_resource = (
            row4[:2] == (102, 258) and row4[2] == row2[2] + 2
            and row4[4] == 4 and row4[3] == row2[3] + 2
        )
        tables.append((offset, rows, 5 if has_fifth_resource else 4))
    _need(len(tables) == 1, f"expected one application transmit-resource table, found {len(tables)}")
    table, rows, row_count = tables[0]

    # Resolve the primary diagnostic response HTH from the exact generated
    # CanIf tables instead of inferring it from how many hardware resources the
    # calibration happens to contain. The class-2 table carries primary /
    # functional 0x7A9 followed by secondary 0x7A8; its final halfword is the
    # class-local HTH. The six-byte class-route row then converts that local HTH
    # to the global HTH index used by the transmit-resource table.
    diagnostic_tables: list[tuple[int, list[tuple[int, int, int, int]]]] = []
    for offset in range(0, len(image) - 32, 4):
        tx_rows = [struct.unpack_from("<IBBH", image, offset + 8 * index) for index in range(4)]
        if (
            [row[0] for row in tx_rows] == [RESPONSE_CAN_ID, RESPONSE_CAN_ID, 0x7A8, 0x7A8]
            and len({row[1] for row in tx_rows}) == 1
            and all(row[2] == 0 for row in tx_rows)
            and tx_rows[0][3] == tx_rows[1][3]
            and tx_rows[2][3] == tx_rows[3][3] == tx_rows[0][3] + 1
        ):
            diagnostic_tables.append((offset, tx_rows))
    _need(len(diagnostic_tables) == 1,
          f"expected one primary/secondary diagnostic Tx table, found {len(diagnostic_tables)}")
    diagnostic_tx_table, diagnostic_rows = diagnostic_tables[0]
    tx_owner = diagnostic_rows[0][1]
    _need(tx_owner == 0, f"unsupported primary diagnostic Tx owner {tx_owner}")
    primary_local_hth = diagnostic_rows[0][3]

    class_route_candidates: list[tuple[int, bytes]] = []
    for offset in range(0, len(image) - 6, 2):
        route_row = image[offset:offset + 6]
        if (
            route_row[0] == 0
            and route_row[1] == 0xFF
            and route_row[2] != 0xFF
            and route_row[3] == 0xFF
            and route_row[4] == 0xFF
            and (route_row[5] == 0xFF or route_row[5] < 0x20)
        ):
            class_route_candidates.append((offset, route_row))
    _need(len(class_route_candidates) == 1,
          f"expected one CanIf class-route base row, found {len(class_route_candidates)}")
    class_route_table, class_route_row = class_route_candidates[0]
    primary_global_hth = class_route_row[2] + primary_local_hth
    _need(primary_global_hth < row_count,
          f"primary diagnostic HTH {primary_global_hth} exceeds {row_count} transmit resources")
    selected = rows[primary_global_hth]
    _need(selected[4] == primary_global_hth,
          "primary diagnostic transmit-resource index drift")
    response_handle = selected[3]
    response_resource = selected[2]

    map_pointer_slot = (tp + (_s16(image, lower_can_write + 12) & ~1)) & 0xFFFFFFFF
    _need(map_pointer_slot + 4 <= len(image), "lower CAN route-map pointer is outside CodeFlash")
    route_map = _u32(image, map_pointer_slot)
    pair_offset = route_map + response_handle * 2
    _need(pair_offset + 2 <= len(image), "response lower-handle route escapes CodeFlash")
    controller, resource = image[pair_offset:pair_offset + 2]
    _need(
        resource == response_resource,
        f"response lower handle {response_handle} maps to resource {resource}, expected {response_resource}",
    )
    # The generated lower wrapper checks one u16 online-state value per
    # controller before it dereferences the route map. Resolve that LocalRAM
    # base from the wrapper itself instead of carrying the F33 address across
    # variants. The instruction is `ld.hu disp16[ep], r1` after `ep` has been
    # advanced by controller*2.
    _need(image[lower_can_write + 0x20:lower_can_write + 0x22] == bytes.fromhex("fe0f"),
          "lower CAN controller-online load shape drift")
    lower_online_state_base = (gp + (_s16(image, lower_can_write + 0x22) & ~1)) & 0xFFFFFFFF
    _need(0xFEBE0000 <= lower_online_state_base < 0xFEC00000,
          "lower CAN controller-online state escaped LocalRAM")
    # A successful hardware transmit reaches the generated lower completion
    # dispatcher, which converts controller/resource back to the pending
    # software handle stored by the lower writer. This is distinct from the
    # cancellation wrapper at lower_can_write + 0xDC.
    tx_completion = lower_can_write + 0x12E
    _need(image[tx_completion:tx_completion + 4] == bytes.fromhex("80072100"),
          "lower CAN Tx-completion entry shape drift")
    completion_calls = _direct_calls(image, tx_completion, 0x46)
    _need(
        len(completion_calls) == 1 and completion_calls[0][0] == tx_completion + 0x3E,
        "lower CAN Tx-completion dispatcher call shape drift",
    )
    confirmation_dispatcher = completion_calls[0][1]

    # Recover the exact pending-handle cell used for the selected
    # controller/resource. The generated completion table is adjacent to the
    # lower route-map pointer and converts hardware resource numbers back to
    # global lower handles.
    _need(
        image[tx_completion + 0x34:tx_completion + 0x38] == bytes.fromhex("c4f13ef6"),
        "lower CAN Tx-completion pending-slot base shape drift",
    )
    confirmation_slot_base = (gp + _s16(image, tx_completion + 0x38)) & 0xFFFFFFFF
    handle_floor = _u16(image, map_pointer_slot + 4)
    controller_row = map_pointer_slot + 12 + controller * 8
    _need(controller_row + 8 <= len(image), "response controller row escapes CodeFlash")
    controller_handle_base = _u16(image, controller_row)
    controller_resource_count = image[controller_row + 4]
    controller_resource_first = image[controller_row + 6]
    _need(
        controller_resource_first <= response_resource
        < controller_resource_first + controller_resource_count,
        "primary diagnostic resource escapes the lower completion table",
    )
    confirmation_handle = (
        controller_handle_base + response_resource - controller_resource_first
    )
    _need(confirmation_handle == response_handle,
          "lower completion table does not map the primary diagnostic resource back to its handle")
    _need(response_handle >= handle_floor, "primary diagnostic handle precedes pending-slot floor")
    confirmation_slot = confirmation_slot_base + (response_handle - handle_floor) * 2
    _need(0xFEBE0000 <= confirmation_slot < 0xFEC00000,
          "primary diagnostic pending-handle cell escaped LocalRAM")

    # The helper deliberately uses software confirmation handle 0x00F0 so its
    # private response does not enter any configured upper-layer CanIf/PduR
    # confirmation path. Require the completion dispatcher F0 branch to reach
    # the target-native no-op (`jmp [lp]`).
    confirmation_prefix = bytes.fromhex(
        "8807e1ff06e0dc001ce89d00a8e2dd0ef0001c38010610ff820d1d30"
    )
    _need(image[confirmation_dispatcher:confirmation_dispatcher + len(confirmation_prefix)] == confirmation_prefix,
          "software-confirmation dispatcher F0 branch shape drift")
    special_call = confirmation_dispatcher + 0x2C
    _need(is_jarl22(image, special_call), "software-confirmation F0 handler call missing")
    confirmation_noop = jarl22_target(image, special_call)
    _need(image[confirmation_noop:confirmation_noop + 2] == bytes.fromhex("7f00"),
          "software-confirmation F0 handler is not a no-op return")

    return {
        "response_handle": response_handle,
        "response_controller": controller,
        "response_resource": resource,
        "resource_table": table,
        "resource_row_count": row_count,
        "diagnostic_tx_table": diagnostic_tx_table,
        "diagnostic_primary_local_hth": primary_local_hth,
        "class_route_table": class_route_table,
        "diagnostic_primary_global_hth": primary_global_hth,
        "route_map_pointer_slot": map_pointer_slot,
        "route_map": route_map,
        "lower_online_state_base": lower_online_state_base,
        "lower_tx_completion": tx_completion,
        "response_confirmation_slot": confirmation_slot,
        "software_confirmation_handle": 0x00F0,
        "software_confirmation_dispatcher": confirmation_dispatcher,
        "software_confirmation_noop": confirmation_noop,
    }


def _resolve_freshness_state(
    image: bytes, *, freshness_encode: int, gp: int,
) -> tuple[int, int, int]:
    initializer_prefix = bytes.fromhex("800721002436")
    candidates = [
        offset
        for offset in range(max(0, freshness_encode - 0x80), freshness_encode, 2)
        if offset + 8 <= freshness_encode
        and image[offset:offset + len(initializer_prefix)] == initializer_prefix
    ]
    _need(
        len(candidates) == 1,
        f"expected one nearby freshness initializer, found {len(candidates)}",
    )
    freshness_init = candidates[0]
    auth_trip = (gp + _s16(image, freshness_init + 6)) & 0xFFFFFFFF
    auth_reset = auth_trip + 4
    _need(
        0xFEBE0000 <= auth_trip and auth_reset < 0xFEC00000,
        "authenticated freshness state escaped LocalRAM",
    )
    return freshness_init, auth_trip, auth_reset


def _resolve_signer_abi(image: bytes, *, gp: int, tp: int) -> dict[str, Any]:
    freshness_encode = _unique_signature(image, FRESHNESS_ENCODER_SIGNATURE, "freshness encoder")
    command5_sync = _unique_signature(image, COMMAND5_SYNC_SIGNATURE, "synchronous command-5 wrapper")
    lower_can_write = _unique_signature(image, LOWER_CAN_WRITE_SIGNATURE, "lower CAN writer")
    slot4_config = _unique_signature(image, SLOT4_CONFIG_SIGNATURE, "type-1 selector-4 crypto config", alignment=4)

    freshness_init, auth_trip, auth_reset = _resolve_freshness_state(
        image, freshness_encode=freshness_encode, gp=gp,
    )

    command5_done = (gp + _s16(image, command5_sync + 16)) & 0xFFFFFFFF
    command5_globals = command5_done - 0x1C
    response = _resolve_response_handle(image, lower_can_write=lower_can_write, gp=gp, tp=tp)
    return {
        "freshness_encode": freshness_encode,
        "freshness_init": freshness_init,
        "auth_trip": auth_trip,
        "auth_reset": auth_reset,
        "command5_sync": command5_sync,
        "command5_globals": command5_globals,
        "command5_done": command5_done,
        "lower_can_write": lower_can_write,
        "slot4_config": slot4_config,
        "command5_config_type": 1,
        "command5_selector": 4,
        **response,
    }


def _resolve_mpu_table(image: bytes) -> dict[str, Any]:
    candidates: list[int] = []
    for offset in _all_occurrences(image, MPU_TABLE_PREFIX):
        if offset % 4 or offset + 0x100 > len(image):
            continue
        words = struct.unpack_from("<64I", image, offset)
        if (
            (words[24], words[25]) == (0xFEC00000, 0xFFFFFFFC)
            and words[44] == words[60] == 0xB8
            and words[32:48] == (
                0xB8, 0xB8, 0xB8, 0xB8, 0xB8, 0xB8, 0xA8, 0xB8,
                0xB8, 0x40, 0x40, 0xB8, 0xB8, 0x40, 0x40, 0x40,
            )
            and words[48:64] == (
                0xB8, 0xA8, 0xA8, 0xB8, 0xA8, 0xB8, 0xA8, 0xA8,
                0xB8, 0x40, 0x40, 0xA8, 0xB8, 0x40, 0x40, 0x40,
            )
        ):
            candidates.append(offset)
    _need(len(candidates) == 1, f"expected one compatible application MPU table, found {len(candidates)}")
    table = candidates[0]
    words = struct.unpack_from("<64I", image, table)
    end = HELPER_TRANSIT_BASE + HELPER_TRANSIT_LIMIT
    pointer_hits = [
        offset for offset in range(0, len(image) - 3, 4)
        if HELPER_TRANSIT_BASE <= _u32(image, offset) < end
    ]
    _need(not pointer_hits, f"GlobalRAM transit has aligned CodeFlash pointer literals at {pointer_hits}")
    _need(
        words[24] <= HELPER_TRANSIT_BASE and end - 1 <= words[25]
        and words[44] == words[60] == 0xB8,
        "GlobalRAM transit is not supervisor read/write/execute in both application MPU contexts",
    )
    return {
        "mpu_table": table,
        "transit_region": 12,
        "transit_bounds": [words[24], words[25]],
        "transit_ctx0_mpat": words[44],
        "transit_ctx1_mpat": words[60],
        "aligned_transit_pointer_hits": pointer_hits,
    }


def _resolve_callers(
    image: bytes, *, execution: dict[str, Any], request: dict[str, Any],
    signer_abi: dict[str, Any],
) -> dict[str, list[int]]:
    """Direct JARL sites of every stock function the resident or helper enters.

    Stock reaches the context initializer and the foreground loop from one
    site each. The other entries record how stock reaches a function through
    a direct call; an empty list means an indirect table. The resident and
    helper add their entries through the runtime config.
    """
    targets = {
        "context_init": execution["context_init"],
        "startup_final": execution["startup_final"],
        "foreground": execution["foreground"],
        **dict(zip(LOOP_CALL_NAMES, execution["foreground_calls"], strict=True)),
        "producer_function": request["producer_function"],
        "freshness_encode": signer_abi["freshness_encode"],
        "command5_sync": signer_abi["command5_sync"],
        "lower_can_write": signer_abi["lower_can_write"],
    }
    callers = _direct_call_sites(image, targets)
    _need(
        callers["context_init"] == [execution["coordinator"] + 4],
        "application context initializer is not the coordinator's only caller",
    )
    _need(
        callers["foreground"] == [execution["startup_after"] + 10],
        "foreground loop has unexpected direct callers",
    )
    return callers


def _canonical_private_memory() -> dict[str, Any]:
    """Return the one payload-owned state/scratch ABI."""
    return {
        "layout": "resident-prefix-global-tail",
        "state_base": RESIDENT_BASE,
        "scratch_base": HELPER_TRANSIT_BASE + HELPER_CODE_LIMIT,
    }


def _assemble_contract(image: bytes, values: dict[str, Any]) -> dict[str, Any]:
    identity = values["identity"]
    execution = values["execution"]
    boot = values["boot"]
    request = values["request"]
    signer = values["signer_abi"]
    memory = values["memory"]
    mpu = values["mpu"]
    receive = values["receive"]
    boot_calls = [int(value, 0) for value in boot["boot_transition_call_targets"]]
    call_names = LOOP_CALL_NAMES
    runtime_config = {
        "context_init": execution["context_init"],
        "startup_first": execution["startup_first"],
        "startup_after": execution["startup_after"],
        "startup_final": execution["startup_final"],
        "profile_gate": execution["profile_gate"],
        "tick_counter": execution["tick_counter"],
        **dict(zip(call_names, execution["foreground_calls"], strict=True)),
        "state_base": memory["state_base"],
        "scratch_base": memory["scratch_base"],
        "ring_base": request["ring_base"],
        "ring_producer": request["ring_producer"],
        "auth_reset": signer["auth_reset"],
        "auth_trip": signer["auth_trip"],
        "freshness_encode": signer["freshness_encode"],
        "command5_sync": signer["command5_sync"],
        "lower_can_write": signer["lower_can_write"],
        "command5_globals": signer["command5_globals"],
        "response_handle": signer["response_handle"],
        "runtime_geometry": (
            request["ring_words"]
            | ((execution["foreground_flag"] & 0xFFFF) << 16)
        ),
    }
    return {
        "schema": "tss3-request-signer-contract-v3",
        "codeflash_size": len(image),
        "codeflash_sha256": hashlib.sha256(image).hexdigest(),
        "identity": identity,
        "boot_calls": boot_calls,
        "boot": boot,
        "execution": execution,
        "callers": values["callers"],
        "request": request,
        "receive": receive,
        "signer_abi": signer,
        "memory": memory,
        "mpu": mpu,
        "runtime_config": runtime_config,
    }


def probe_request_signer_contract(image: bytes) -> dict[str, Any]:
    """Resolve every required part without hiding later parts behind the first failure."""
    components: dict[str, dict[str, Any]] = {}
    values: dict[str, Any] = {}

    def resolve(
        name: str, function: Any, *, dependencies: tuple[str, ...] = (),
    ) -> None:
        missing = [
            dependency
            for dependency in dependencies
            if components[dependency]["status"] != "resolved"
        ]
        if missing:
            components[name] = {
                "status": "blocked",
                "dependencies": missing,
            }
            return
        try:
            value = function()
        except (RuntimeError, ValueError, UnicodeDecodeError, struct.error) as exc:
            components[name] = {
                "status": "missing-or-ambiguous",
                "reason": str(exc),
            }
            return
        values[name] = value
        components[name] = {
            "status": "resolved",
            "value": value,
        }

    resolve(
        "geometry",
        lambda: (
            validate_codeflash_geometry(len(image)),
            {"size": len(image)},
        )[1],
    )
    resolve("identity", lambda: resolve_identity(image), dependencies=("geometry",))
    resolve("execution", lambda: resolve_execution_contract(image), dependencies=("geometry",))
    resolve("boot", lambda: recover_boot_handoff(image), dependencies=("geometry",))
    resolve("mpu", lambda: _resolve_mpu_table(image), dependencies=("geometry",))
    resolve(
        "request",
        lambda: _resolve_request_path(
            image,
            gp=values["execution"]["gp"],
            tp=values["execution"]["tp"],
        ),
        dependencies=("execution",),
    )
    resolve(
        "signer_abi",
        lambda: _resolve_signer_abi(
            image,
            gp=values["execution"]["gp"],
            tp=values["execution"]["tp"],
        ),
        dependencies=("execution",),
    )
    resolve(
        "memory",
        _canonical_private_memory,
        dependencies=("execution", "mpu"),
    )
    resolve(
        "callers",
        lambda: _resolve_callers(
            image,
            execution=values["execution"],
            request=values["request"],
            signer_abi=values["signer_abi"],
        ),
        dependencies=("execution", "request", "signer_abi"),
    )
    resolve(
        "receive",
        lambda: _resolve_receive_path(
            image,
            execution=values["execution"],
            request=values["request"],
            producer_sites=(
                values["callers"]["producer_function"]
                if "callers" in values else None
            ),
        ),
        dependencies=("execution", "request"),
    )
    required = (
        "geometry", "identity", "execution", "boot", "request",
        "callers", "receive", "signer_abi", "memory", "mpu",
    )
    compatible = all(components[name]["status"] == "resolved" for name in required)
    return {
        "schema": "tss3-request-signer-capabilities-v1",
        "compatible": compatible,
        "components": components,
        "contract": _assemble_contract(image, values) if compatible else None,
    }


def resolve_request_signer_contract(image: bytes) -> dict[str, Any]:
    """Resolve every runtime profile field from one bare CodeFlash image."""
    probe = probe_request_signer_contract(image)
    if not probe["compatible"]:
        failed = next(
            (name, row)
            for name, row in probe["components"].items()
            if row["status"] == "missing-or-ambiguous"
        )
        raise ContractError(f"{failed[0]}: {failed[1]['reason']}")
    return probe["contract"]


