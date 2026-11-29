# Toyota TSS3 runtime ownership and signer integration

The maintained runtime is the request signer exposed by `tools/toyota ram`.
For the current Camry port and inspected software pins, see the
[capability matrix](../variants/camry-2026-capability-matrix.md).

## Current shared request-signer contract

Openpilot owns the complete `0x08A` application request and its publication.
The EPS-resident signer supplies authentication. It is not a lateral controller,
longitudinal controller, planner, or second engagement policy.

| Owner | Responsibility |
|---|---|
| openpilot | Engagement, planning, lateral/longitudinal control and driver interaction |
| opendbc Toyota interface and CarState | Vehicle identity, observations and standard CarParams/CarState |
| Toyota CarController | Convert CarControl to the request application, using ordinary controller limits |
| SignerTransport | Exchange requests and signed responses; manage transport availability |
| Toyota safety | Independently check requests and control replacement/forwarding |
| Bringup tooling | Prepare the resident signer and report installation status, outside driving policy |

The host transport uses four Classical CAN request fragments. Openpilot receives
the authentication trailer and publishes the completed request; it does not
reconstruct freshness from native request generations. Stock-longitudinal mode
preserves the FRC's longitudinal fields; openpilot-longitudinal mode supplies
the controller's acceleration request. Both modes use the same signer.

The maintained repinned topology is chassis/state bus 0, FRC/source bus 2 and
auxiliary/radar bus 1. Panda suppresses the replaced FRC request while host
ownership is active and restores native forwarding on release or timeout.
The source implements PCS handoff separately; see the
[port report](../variants/camry-2026-tss3-opendbc-port.md#pcs-observation-and-implementation).

The runtime is volatile. Build and package ownership lives in the existing
[workflow](../WORKFLOW.md#ram-resident-tss3-build-and-kit-workflow), not in a
second set of installation instructions here. A change to opendbc safety also
requires the corresponding Panda firmware build and deployment; changing host
source alone does not update a deployed safety implementation.

## Host integration

The port's manual and automatic bringup consumers share
`openpilot/selfdrive/car/toyota_tss3_oracle_status.py`; kit compatibility is
owned by `toyota_tss3_oracle_kit.py`. Those interfaces report backend/process
results rather than infer vehicle readiness from a UI message.

Source locations in the inspected sibling checkout:
`opendbc/car/toyota/tss3.py`, `carcontroller.py`, and
`opendbc/safety/modes/toyota.h`; the checkout identities are recorded only in
the [capability matrix](../variants/camry-2026-capability-matrix.md).

## Target-specific evidence

The following retained audit records the firmware and machine-model basis for
cross-target runtime compatibility.

## Cross-variant resident control ingress

Exact Camry F33, Corolla H, Corolla F, Crown F30, and the Sienna `8965B4512000`
dump expose the same physical request contract: four classic standard-`0x777`
records accepted by the stock functional CAN rule. The helper reads those
records through a private cursor over the software RX ring; it does not depend
on or modify the stock consumer.
Header nibbles `8..B` are intentionally invalid ISO-TP PCI types, so no CanTp
reassembly, PduR copying, DCM buffer, service lookup, or diagnostic response
state is part of the recurring request path.

The resident executes the target's stock foreground calls unchanged. It
services pending private-ring records from the idle foreground poll, so a
helper run overlapping the next tick delays that tick by its remaining
duration; the post-foreground call remains the fallback.
### Shared P1M-E RAM-execution invariant

This runtime does not depend on a Camry-only processor feature. Camry F33 and
Crown F30 use the 1-MiB `R7F701381`; Corolla H/F use the 1-MiB `R7F701383`.
Both are RH850/P1M-E DPS variants with the same 160-MHz core, 16 MPU channels,
128 KiB PE1 Local RAM, and 64 KiB Global RAM.

The manual's architectural instruction-fetch map names the self Local-RAM view
`FEDE0000..FEDFFFFF` and Global RAM. Exact firmware control flow and retained
live payloads independently prove instruction fetch through Toyota's PE1 view
`FEBE0000..FEBFFFFF`; the Ghidra profile therefore maps the self view as a byte
alias of the PE1 backing and marks both views executable. Execution permission
still depends on the active MPU region: the recovered payload regions use
`MPAT=0xB8` for supervisor read/write/execute or `0xA8` for supervisor
read/execute.

Publishing newly written RAM code requires the G3M ordering from the CPU
manual: complete the stores, perform a dummy read from the written region,
execute `SYNCP`, execute `SYNCI`, then branch to it. The processor can
speculatively fetch up to 48 bytes beyond the code body, so that trailing range
must also be initialized and access-permitted. The universal request-signer
builder rejects missing publication sequences and makes a 48-byte zero guard
part of both copied executable artifacts; their metadata separates code and
guard sizes. Global-RAM data writes are hardware-coherent/write-through on
P1M-E, but that does not replace instruction-cache publication.

RAM clearing is reset-class-specific. `STAC_LM0` controls local-RAM
initialization for the reset classes listed by the device manual; it is not a
blanket promise that every reset clears every local-RAM view. Target builders
must continue to prove the exact boot/reset path and startup write survival
from firmware.

Exact F33 never sleeps with LocalRAM intact. Its only terminal path,
`enter_terminal_hardware_sequence @ 0x61940`, stops the P4_5 `EXTCLK1O`
supervisor clock and spins on `br self` at `0x619BE`, handing the MCU to the
external supervisor that watches that clock ([recovery report §10](../variants/camry-f33-eps-recovery-2026-09-11.md#10-p4_5-free-running-extclk1o-supervisor-clock)).
The resident is the application's main loop and no stock path enters it, so one
install is needed per EPS cold boot. The admission window of each boot is
specified in [Camry live baseline §13.8](../variants/camry-2026-live-baseline.md#138-2026-10-22-full-decomp-re-audit-keyless-installation-after-startup).

What differs per firmware is a small signer/I/O ABI: RX ring geometry and
producer, foreground tick-flag address, authenticated trip/reset cells,
freshness encoder, command-5 wrapper/globals, lower CAN writer and transmit
handle. These values, the startup span, and the foreground calls are not a
vehicle-named code table.
The host builder resolves and validates them from the supplied CodeFlash. The
target-independent staging resolver independently scans the active 1-MiB
CodeFlash, requires unique machine roles, and writes the 33-word boot/config
handoff to retained RAM before any boot call. It carries no software ID, image
hash, vehicle name, or precomputed firmware offset. In the machine model the
stage costs about 14.5 million instructions on Camry from the boot-select
checkpoint to the installed resident.

A missing or ambiguous role installs nothing: the stage jumps to the stock
boot entry it recovered, which runs the five boot calls again. Without a
unique stock entry it stays in its fail loop.

Private state and scratch are payload-owned memory, not firmware-resolved
addresses. Every target reclaims the dead `FEBFF9F0..FEBFFA13` resident prefix
as state and uses `FEF07F98..FEF07FFF` for scratch.

The exact CodeFlash hash binds host metadata and the onboarding report, not
payload bytes. The audited authenticated payload is byte-identical for Camry,
Crown, both Corolla targets, and the Sienna dump. Panda logical-bus routing
remains external registry metadata because it is not encoded by these
CodeFlash structures. Bus routing belongs to the maintained topology above
and `data/analysis_targets.json`.

| exact target | RX ring / producer | resident state | response lower handle | signer scratch | command-5 globals |
|---|---|---|---:|---|---|
| Camry `8965F3307000` | `FEBE4038` / `FEBE48F8` | `FEBFF9F0` | 53 | `FEF07F98` | `FEBF13A0` |
| Crown `8965F3012000` | `FEBE3E98` / `FEBE475A` | `FEBFF9F0` | 50 | `FEF07F98` | `FEBF13A0` |
| Corolla `8965H1202000` | `FEBE3F4C` / `FEBE480C` | `FEBFF9F0` | 50 | `FEF07F98` | `FEBF1264` |
| Corolla `8965F1208000` | `FEBE3F4C` / `FEBE480C` | `FEBFF9F0` | 50 | `FEF07F98` | `FEBF1264` |
| Sienna `8965B4512000` | `FEBE4020` / `FEBE48E0` | `FEBFF9F0` | 57 | `FEF07F98` | `FEBF13A0` |

The staging resolver derives the response handle from the duplicated primary
`0x7A9` diagnostic entries, class-route base, and unique generated transmit
resource row. It carries no controller, hardware-resource, or lower-handle
literal. The host onboarding resolver additionally validates the selected
handle against the complete resource table, lower route map, and transmit
completion path. In all five images, class 2 maps primary `0x7A9` from local
HTH0 to global HTH2: resource 6, lower handle 53 on Camry, 57 on Sienna, and
50 on Crown and Corolla. Machine verification executes the exact lower
wrapper and complete compiled C helper against that resolved route.

All five default to the same four-message classic standard-`0x777` request
codec, standard-`0x7A9` response, and 36-byte command-5 authentication domain.
Headers `8s`, `9S`, `As`, and `BS` encode ordered fragments 0..3 while
repeating the low/high nibbles of the complete 8-bit transaction sequence. Each
message contributes seven consecutive bytes, so the helper reconstructs all 28
application bytes verbatim.

## Cross-variant request-signer audit (2026-10-12)

The October-12 audit binds runtime assumptions to each exact image and
separates machine-model results from hardware/key observations.

| surface | Camry | Crown | Corolla H/F | Sienna | audit result |
|---|---|---|---|---|---|
| application context | `715B4` | `709E4` | `6A8C4` | `70524` | exact per-image context loader |
| software RX ring / producer | `FEBE4038 / FEBE48F8` | `FEBE3E98 / FEBE475A` | `FEBE3F4C / FEBE480C` | `FEBE4020 / FEBE48E0` | exact producer/ring tables; machine receive scenario passes |
| `0x777` acceptance | rule label 53 | label 50 | label 50 | label 57 | exact rule routes each image to diagnostic CFIFO5; exact IRQ187/ring path passes |
| authenticated trip/reset | `FEBE55C0/55C4` | `FEBE50EC/50F0` | `FEBE54AC/54B0` | `FEBE5568/556C` | target freshness code; Crown old signer and Corolla `0x00F` evidence independently corroborate |
| freshness encoder | `90566` | `8E006` | `89876` | `8EA4C` | target-native body/signature plus exact execution scenario |
| command-5 wrapper/globals | `89BC2 / FEBF13A0` | `87662 / FEBF13A0` | `82ED2 / FEBF1264` | `88AD2 / FEBF13A0` | target-native wrapper/global addresses; exact submit/input/output scenarios pass |
| lower CAN writer | `85112` | `812A2` | `7E422` | `84022` | target-native lower wrapper; complete helper emits both timeout and modeled-completion responses |
| primary `0x7A9` lower route | handle 53 / resource 6 | **handle 50 / resource 6** | handle 50 / resource 6 | handle 57 / resource 6 | exact CanIf diagnostic HTH + class-route + lower route map |
| software confirmation | `85240 -> 8043C -> 8152E` | `813D0 -> 7DAA8 -> 7EB4A` | `7E550 -> 7974C -> 7A83E` | `84150 -> 7F350 -> 80442` | exact lower completion maps controller/resource back to pending `00F0`; dispatcher sends the `F0` class to a one-instruction `jmp [lp]` no-op |

The lower completion entries above are the transmit-interrupt path. The similarly
shaped cancellation wrappers are at `lower_can_write + 0xDC`. Exact
completion-table recovery binds the selected resource back to the pending
software-handle cell (`FEBE5036`, `FEBE4AE6`, `FEBE4F22`, or `FEBE502A`
respectively), and the machine scenario consumes `00F0` from that cell
through the target's dispatcher.

Corolla F `8965F1208000` and H `8965H1202000` have different exact
CodeFlash identities and F181 responses but the same recovered signer-facing
machine contract. Their five-row transmit-resource table maps primary `0x7A9`
to local HTH0 -> global HTH2 -> handle 50/controller 1/resource 6, secondary
`0x7A8` to handle 51/resource 7, and the fifth object to handle 52/resource 8.
Both images resolve that structure at runtime; their target-specific application
F181 values remain host-manifest metadata.

Deeper recovery of `812A2 -> 8153A -> 8148E` shows that the request signer calls
the `Can_Write`-shaped lower API beneath that upper association. Handles 50 and
51 map to controller 1 transmit buffers 6 and 7 respectively, but the supplied
`Can_PduType.id` is written into the selected buffer's `TMID` register on every
call. No lower gate compares handle 51 with `0x7A8`. Focused exact execution
therefore sends the same supplied `0x7A9` through either handle: resource 6
becomes global buffer 22 and resource 7 becomes global buffer 23. The `00F0`
software-confirmation value is also consumed through the resource-7 completion
path and reaches the same no-op.

The real behavioral difference is mailbox state. For ordinary transmit buffers,
`8153A` returns 2 without writing a frame when `TMSTS & 0x1E` is nonzero:
pending transmit request, completed/aborted result awaiting clear, or abort
request (P1M-E manual sections 17.3.10.1–2). A focused resource-7-busy scenario
exercises that exact rejection. The machine's successful resource-7 case starts
idle and therefore cannot establish the field value of `TMSTS7`.

The stock primary association is handle 50/resource 6. The retained no-response
logs contain neither resident counters nor mailbox status.

The complete-helper status-0 scenario schedules recovered ICU-S
done/status/length and supplied output bytes only after exact command-five
submission. It proves that each target's wrapper, helper checks, success counter,
response packing, lower route, and modeled RSCFD transmit compose. It does not
model provisioned-key cryptography, interrupt timing, or silicon.

Two generated scenarios cold-start the compiled resident from its entry on
exact CodeFlash. Four `0x777` frames arrive through the stock receive
interrupt and command-5 completion is injected inside the stock wrapper's
poll. The idle scenario services the frames from the idle poll and then
replays one unpaired and one paired tick; the tick scenario raises the frames
during a tick so that the end-of-tick fallback call signs them. The ten stock
foreground calls are counting stand-ins.

The lifecycle scenario runs the whole chain on exact CodeFlash: power-on to
the stock boot's application select and 100 stock foreground ticks, then from
that same checkpoint the stage, the resident's startup replay, a request, and
100 staged ticks. Stock and staged windows drive interrupts, DMA, CSI, RSENT,
TAUJ, FACI, and CAN at equal per-tick rates. The startup replay costs about
25.8 million instructions. A request reaching the helper from the idle window
is signed: the stock ICU-S service runs against a scripted engine that
requests EIC292 for each feed block and the drain and EIC293 for completion,
with scenario MAC bytes. With 2,000-cycle engine steps the last frame reaches
the command-5 call in about 0.9 thousand instructions, the stock wrapper
takes 19 thousand (3.7 thousand of them its own software), and response
packing with the lower CAN write takes 0.3 thousand. One foreground tick is
about 82 thousand instructions of work in a 273 thousand instruction period.
A request that completes during a tick reaches the helper at the tick's end
while that tick's dataflash program is still running (`FSTATR.FRDY` stays
clear for about 136 thousand instructions after the tick's program command),
and the stock NVM service does not suspend a running program. The helper
holds an assembled transaction while `FRDY` is clear and signs it from the
next entry that finds it ready: the tick-end request waits about 58 thousand
instructions for its command-5 submission and gets the same signed response
as the idle-window request. When the record at the private cursor fails its
header/complement check or runs past the ring, the stock consumer has freed
the ring and the producer has lapped the cursor; the helper moves the cursor
to the producer and drops any partial assembly.

The common memory placement was also checked rather than inferred from Camry.
All five startup schedules call the same 36-byte copy loop: CodeFlash
`00010000..00017DEF` is copied to LocalRAM `FEBF7C00..FEBFF9EF`, ending exactly
one byte before the resident at `FEBFF9F0`. The resolver now requires that
exact call and boundary. A generated P1M-E scenario executes the real loop,
checks its first and final copied words, and proves that a nonzero sentinel at
the resident boundary is unchanged on all five images.
The GNU lifecycle run likewise leaves that call unstubbed and byte-compares the
post-startup resident, runtime config, and GlobalRAM helper with the built
artifacts.

The application GlobalRAM initializers are bounded far below the helper.
Camry/Crown clear and initialize `FEEF80A0..FEEF9157`; Corolla H/F use
`FEEF8000..FEEF972F`. The complete recovered corpora have no exact application
data reference into `FEF07C00..FEF07FFF`, and the raw images have no aligned
pointer literal into that final 1 KiB. The helper pocket is supervisor R/W/X in
both recovered application MPU contexts. Retained Camry, 2023 Corolla, and 2025
Corolla captures independently show the final 1 KiB all-zero after ordinary
application use.

Every target initializes state over the already-executed first 36 resident
bytes only after all startup calls return. Builder symbol checks keep the state
clear and recurring scheduler beyond that prefix; the lifecycle simulation
allows only those 36 bytes to differ from the installed resident artifact.
Scratch occupies the final 104 bytes of the GlobalRAM helper pocket. The
builder rejects any helper and speculative-fetch guard that reaches
`FEF07F98`. Camry has live execution evidence for both the retained resident
and GlobalRAM helper; Crown's earlier B6 resident ran from the same retained
tail on hardware.

The builder and lifecycle checks cover publication/coherency, guarded bounds,
zero relocations, compare-immediate encoding, exact startup-copy survival and
unchanged stock foreground execution.

The shared `0x08A` freshness policy is no longer a Camry-only assumption.
Re-reading the retained 2025 Span and 2023 public Corolla road logs against the
latest preceding `0x00F` shows that every post-sync `0x08A` trailer carries the
current reset-low2. Every observed new reset epoch begins at SecOC
message-low2=1, then normal adjacent requests advance message-low2 by one.
`0x08A` B26 also advances, but its phase differs between the two captures
(Span: message-low2 = B26-low2+1; public 2023: +2), proving B26 is not the SecOC
message counter. This directly supports the helper's private reset-local message
counter. Canonical counts and the one public-route logging gap are retained in
`data/generated/corolla_hf_secoc_00f_freshness_bridge.json`.

Camry's retained native-`0x08A` equality oracle matches EPS slot 4 in 3/3 samples.
Crown's earlier B6 signer exercised EPS slot-4 command five.
