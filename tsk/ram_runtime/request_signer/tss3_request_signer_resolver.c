/* Resolve the request-signer ABI from the running ECU's 1 MiB CodeFlash.
 *
 * The host-side tss3_request_signer_contract.py remains the descriptive
 * checker. This freestanding resolver carries only the machine invariants
 * needed to materialize the 33-word boot/config handoff in retained RAM. Every
 * candidate must be unique. A negative result installs nothing; when the stock
 * boot handoff is unique it is still reported so the stage can return the ECU
 * to it.
 */
#include <stddef.h>
#include <stdint.h>

#include "tss3_request_signer.h"

#define CODEFLASH_SIZE 0x100000u
#define LOCAL_RAM_BASE 0xFEBE0000u
#define LOCAL_RAM_END 0xFEC00000u
#define RESIDENT_BASE 0xFEBFF9F0u
#define HELPER_BASE 0xFEF07C00u
#define HELPER_END 0xFEF08000u
#define HELPER_CODE_LIMIT 0x398u
#define HELPER_SPAN (HELPER_END - HELPER_BASE)
#define HELPER_LO_MASK (~(HELPER_SPAN - 1u) & 0xffffu)
#define HELPER_LO_BASE (HELPER_BASE & 0xffffu)
#define HELPER_HI (HELPER_BASE >> 16)
_Static_assert(HELPER_END > HELPER_BASE && (HELPER_SPAN & (HELPER_SPAN - 1u)) == 0u,
               "helper transit span must be a power of two");
_Static_assert((HELPER_BASE & (HELPER_SPAN - 1u)) == 0u,
               "helper transit base must align to its span");
_Static_assert(((HELPER_END - 1u) >> 16) == HELPER_HI,
               "helper transit range must stay within one 64 KiB page");
_Static_assert(((HELPER_BASE >> 8) & 0xffu) > 0x07u &&
               (((HELPER_END - 1u) >> 8) & 0xffu) < 0xf0u,
               "helper transit low halfword must route to default scan branch");

#define ARRAY_SIZE(values) (sizeof(values) / sizeof((values)[0]))
#define BOOT_CALL_COUNT 5u
/* No read may leave the image. The largest fixed read past an anchor is the
 * coordinator tail: 4 + 4 * COORDINATOR_CALL_LIMIT + 18 = 286 bytes. */
#define COORDINATOR_CALL_LIMIT 66u
#define SCAN_MARGIN 288u
#define PRODUCER_SIZE 0x50u
#define FOREGROUND_SIZE 92u
/* Little-endian constants inside byte patterns. */
#define U16(value) (uint8_t)(value), (uint8_t)((value) >> 8)
#define U32(value) U16((uint32_t)(value) & 0xffffu), U16((uint32_t)(value) >> 16)

/* Resident configuration words in SignerConfig order. */
#define SIGNER_CONFIG_WORDS(X) \
    X(CONTEXT_INIT, context_init, 0) \
    X(STARTUP_FIRST, startup_first, 0) \
    X(STARTUP_AFTER, startup_after, 0) \
    X(STARTUP_FINAL, startup_final, 0) \
    X(PROFILE_GATE, profile_gate, 0) \
    X(TICK_COUNTER, tick_counter, 0) \
    X(LOOP_CALL_0, loop_call, 0) \
    X(LOOP_CALL_1, loop_call, 1) \
    X(LOOP_CALL_2, loop_call, 2) \
    X(LOOP_CALL_3, loop_call, 3) \
    X(LOOP_CALL_4, loop_call, 4) \
    X(LOOP_CALL_5, loop_call, 5) \
    X(LOOP_CALL_6, loop_call, 6) \
    X(LOOP_CALL_7, loop_call, 7) \
    X(LOOP_CALL_8, loop_call, 8) \
    X(LOOP_CALL_9, loop_call, 9) \
    X(STATE_BASE, state_base, 0) \
    X(SCRATCH_BASE, scratch_base, 0) \
    X(RING_BASE, ring_base, 0) \
    X(RING_PRODUCER, ring_producer, 0) \
    X(AUTH_RESET, auth_reset, 0) \
    X(AUTH_TRIP, auth_trip, 0) \
    X(FRESHNESS_ENCODE, freshness_encode, 0) \
    X(COMMAND5_SYNC, command5_sync, 0) \
    X(LOWER_CAN_WRITE, lower_can_write, 0) \
    X(COMMAND5_GLOBALS, command5_globals, 0) \
    X(RESPONSE_HANDLE, response_handle, 0) \
    X(RUNTIME_GEOMETRY, runtime_geometry, 0)
#define WORD_ENUMERATOR(name, member, element) CONFIG_WORD_##name,
enum config_word {
    SIGNER_CONFIG_WORDS(WORD_ENUMERATOR)
    CONFIG_WORD_COUNT,
};
_Static_assert(CONFIG_WORD_COUNT == 28, "signer config word count");
_Static_assert(CONFIG_WORD_LOOP_CALL_9 + 1 == CONFIG_WORD_STATE_BASE,
               "loop call words are contiguous");

#if UINTPTR_MAX == 0xffffffffu
#define WORD_ASSERT(name, member, element) \
    _Static_assert(CONFIG_WORD_##name * sizeof(uint32_t) == \
                   offsetof(SignerConfig, member) + 4u * (element), \
                   "config " #name " ABI");
SIGNER_CONFIG_WORDS(WORD_ASSERT)
_Static_assert(sizeof(SignerConfig) == CONFIG_WORD_COUNT * sizeof(uint32_t),
               "config size ABI");
#endif

static const uint8_t foreground_call_offsets[LOOP_CALL_COUNT] = {
    0x1e, 0x26, 0x2a, 0x2e, 0x32, 0x36, 0x3a, 0x3e, 0x42, 0x4c,
};

/* Stock foreground tick loop from its entry. Each run is {size, offset,
 * fixed bytes...}; size zero ends the pattern. Fixed bytes are the
 * instructions whose operands the resolver decodes, the tick-flag wait the
 * resident reproduces, the 0x5A gate protocol, and the branches that make the
 * ten JARL sites one tick. */
static const uint8_t foreground_pattern[] = {
    6, 0x00, 0x80, 0x07, 0x61, 0x00, 0xc0, 0xe7,  /* prepare {r29, lp}, 0; tst1 4, disp16[r0] */
    2, 0x08, 0xe2, 0xfd,                          /* be back to the tst1 */
    2, 0x0a, 0xc0, 0xa7,                          /* clr1 4, disp16[r0] */
    2, 0x0e, 0x40, 0x0e,                          /* movhi hi, r0, r1 */
    2, 0x12, 0x81, 0x0f,                          /* ld.bu disp16[r1], r1 */
    8, 0x16, 0x00, 0xea, 0x01, 0x06, 0xa6, 0xff, 0xda, 0x05,
    4, 0x22, 0x20, 0xee, 0x5a, 0x00,
    6, 0x46, 0x1d, 0x06, 0xa6, 0xff, 0xba, 0x05,
    2, 0x50, 0x24, 0xf6,                          /* movea disp16, gp, ep */
    8, 0x54, 0x60, 0x08, 0x41, 0x0a, 0x80, 0x0b, 0xd5, 0xd5,
    0,
};

/* Software RX producer prologue and record-length selection, which is
 * identity context. The resolver decodes the capacity-table load at +0x2a and
 * `add gp, r29` at +0x2e; the class control block follows the call. */
static const uint8_t producer_pattern[] = {
    7, 0x00, 0x80, 0x07, 0xe1, 0xf1, 0x86, 0x00, 0x07,
    5, 0x08, 0x07, 0xf0, 0x00, 0xc5, 0x67,
    17, 14, 0x08, 0x0a, 0x18, 0x98, 0x9f, 0x9a, 0xb9, 0x05, 0x20,
    0x0e, 0x40, 0x00, 0xe6, 0xee, 0x06, 0x00, 0xe1,
    1, 32, 0xe1,
    9, 34, 0x36, 0xbb, 0x06, 0xc8, 0xc1, 0x32, 0xc5, 0x31, 0xe6,
    2, 46, 0xc4, 0xe9,
    0,
};
/* Entrances of the freshness-state encoder, the command-5 wrapper, the lower
 * CAN writer, and the startup's shadow-copy routine. */
static const uint8_t freshness_pattern[] = {
    12, 0, 0x06, 0xf0, 0x6b, 0x08, 0x88, 0x9f, 0x01, 0x00, 0xf3, 0x09, 0xeb, 0x35, 0,
};
static const uint8_t command5_pattern[] = {
    16, 0, 0x86, 0x07, 0x61, 0x00, 0x09, 0x90, 0xc6, 0x00,
    0x07, 0x08, 0x08, 0xe8, 0x92, 0x00, 0x44, 0x07, 0,
};
static const uint8_t lower_can_pattern[] = {
    12, 0, 0x86, 0x07, 0xe1, 0xf0, 0x06, 0xc8, 0xd9, 0x00, 0x07, 0xe0, 0x25, 0x0f, 0,
};
static const uint8_t shadow_copy_pattern[] = {
    36, 0, 0x3e, 0x06, 0x00, 0x7c, 0xbf, 0xfe, 0x21, 0x06,
    0x00, 0x00, 0x01, 0x00, 0xe5, 0x05, 0x21, 0x9f,
    0x01, 0x00, 0x44, 0x0a, 0x01, 0x9d, 0x44, 0xf2,
    0x33, 0x06, 0xf0, 0x7d, 0x01, 0x00, 0xf3, 0x09,
    0xf1, 0xf5, 0x7f, 0x00, 0,
};

/* Coordinator tail after its startup calls: fixed opcodes around the two
 * `jarl disp22, lp` sites the post-scan decodes (final startup call, then
 * foreground entry). */
static const uint8_t coordinator_tail_pattern[] = {
    2, 0, U16(0x3200u),
    4, 6, U32(0x016087e0u),
    4, 14, U32(0x003f0640u),
    0,
};

/* Resolver reads target halfword-aligned CodeFlash offsets: halfwords load
 * natively and 32-bit words decompose into two halfword loads because anchors
 * may sit at 2 mod 4. */
static inline __attribute__((always_inline)) uint16_t read16(const uint8_t *p)
{
    uint16_t value;
    __builtin_memcpy(&value, __builtin_assume_aligned(p, 2), sizeof value);
    return value;
}

static inline __attribute__((always_inline)) uint32_t read32(const uint8_t *p)
{
    return (uint32_t)read16(p) | ((uint32_t)read16(p + 2u) << 16);
}

/* Target of the `jarl disp22, lp` at address, or UINT32_MAX when that is not
 * the instruction there. */
static uint32_t jarl22_target(const uint8_t *image, uint32_t address)
{
    uint32_t instruction;
    int32_t high;

    if ((address & 1u) != 0u || address > CODEFLASH_SIZE - 4u) {
        return UINT32_MAX;
    }
    instruction = read32(image + address);
    high = (int32_t)(instruction & 0x3fu);
    if ((instruction & 0xffc0u) != 0xff80u || (instruction & 0x10000u) != 0u) {
        return UINT32_MAX;
    }
    if ((high & 0x20) != 0) {
        high -= 0x40;
    }
    return address + (uint32_t)(high * 0x10000) + (instruction >> 16);
}

/* Length of the run of `jarl disp22, lp` sites that starts at address. */
static unsigned jarl22_run(const uint8_t *image, uint32_t address, unsigned limit)
{
    unsigned calls = 0;
    while (calls < limit && jarl22_target(image, address) < CODEFLASH_SIZE) {
        ++calls;
        address += 4u;
    }
    return calls;
}

/* Only a unique hit leaves an address inside CodeFlash: UINT32_MAX is
 * unseen and a second hit records CODEFLASH_SIZE. Out of line: the ten scan
 * sites share it. */
__attribute__((noinline)) static void record_hit(uint32_t *address, uint32_t value)
{
    *address = *address == UINT32_MAX ? value : CODEFLASH_SIZE;
}

/* Patterns are runs of {size, offset, fixed bytes...}; a zero size ends them.
 * A 0x80 size is a relation {0x80, offset, base offset, delta} instead:
 * read16(candidate + offset) == read16(candidate + base) + delta. */
static int pattern_matches(const uint8_t *candidate, const uint8_t *pattern)
{
    unsigned size;
    while ((size = *pattern++) != 0u) {
        const uint8_t *actual = candidate + *pattern++;
        if (size == 0x80u) {
            if (read16(actual) != read16(candidate + pattern[0]) + pattern[1]) {
                return 0;
            }
            pattern += 2u;
            continue;
        }
        do {
            if (*actual++ != *pattern++) {
                return 0;
            }
        } while (--size != 0u);
    }
    return 1;
}

/* The stock tick loop waits on one OS byte: `tst1 TICK_FLAG_BIT, disp16[r0]`,
 * `be` back to the test, `clr1 TICK_FLAG_BIT, disp16[r0]`. Report the tested
 * byte's signed displacement; the resident clears that same byte. */
static inline __attribute__((always_inline)) int resolve_foreground(
    const uint8_t *image, uint32_t address, int16_t *flag_displacement)
{
    if (!pattern_matches(image + address, foreground_pattern) ||
        read16(image + address + 6u) != read16(image + address + 12u)) {
        return 0;
    }
    *flag_displacement = (int16_t)read16(image + address + 6u);
    return 1;
}

static int recover_auth_trip(
    const uint8_t *image, uint32_t freshness, uint32_t gp, uint32_t *auth_trip)
{
    uint32_t offset;
    uint32_t start = freshness > 0x80u ? freshness - 0x80u : 0u;
    uint32_t candidate = 0;
    unsigned count = 0;

    /* The freshness-state initializer is the nearby function whose first
     * instruction pair is `prepare {lp}, 0` and `movea disp16, gp, r6`. */
    for (offset = start; offset + 8u <= freshness; offset += 2u) {
        if (read32(image + offset) == 0x00210780u &&
            read16(image + offset + 4u) == 0x3624u) {
            candidate = gp + (uint32_t)(int16_t)read16(image + offset + 6u);
            ++count;
        }
    }
    if (count != 1u || candidate < LOCAL_RAM_BASE ||
        candidate + 4u >= LOCAL_RAM_END) {
        return 0;
    }
    *auth_trip = candidate;
    return 1;
}

/* The producer forms r29 = gp + 6 * class, calls, then materializes the class
 * control block with one `movea disp16, r29, r29`. Class 0 owns the request
 * ring, so its block is gp + disp. */
static int recover_ring_producer(
    const uint8_t *image, uint32_t producer, uint32_t gp, uint32_t *ring_producer)
{
    uint32_t offset;
    uint32_t displacement = 0;
    unsigned count = 0;

    for (offset = 0x34u; offset + 4u <= PRODUCER_SIZE; offset += 2u) {
        if (read16(image + producer + offset) == 0xee3du) {
            displacement = (uint32_t)(int16_t)read16(image + producer + offset + 2u);
            ++count;
        }
    }
    *ring_producer = gp + displacement;
    return count == 1u;
}

static int recover_context(
    const uint8_t *image, uint32_t context, uint32_t *gp, uint32_t *tp)
{
    uint32_t offset;
    uint32_t end;
    uint8_t found = 0;
    if (context >= CODEFLASH_SIZE) {
        return 0;
    }
    end = context + 0x80u;
    if (end > CODEFLASH_SIZE - 6u) {
        end = CODEFLASH_SIZE - 6u;
    }
    for (offset = context; offset < end; offset += 2u) {
        uint16_t opcode = read16(image + offset);
        if (opcode == 0x007fu) {
            break;
        }
        if (opcode == 0x0624u) {
            if ((found & 1u) != 0) {
                return 0;
            }
            *gp = read32(image + offset + 2u);
            found |= 1u;
        } else if (opcode == 0x0625u) {
            if ((found & 2u) != 0) {
                return 0;
            }
            *tp = read32(image + offset + 2u);
            found |= 2u;
        }
    }
    return found == 3u;
}

/* Application transmit-resource table: rows of five u16 (type, mode,
 * controller, lower handle, row index). Row 0 is the functional route and rows
 * 1..3 share its mode and climb the lower handles. The resolver checks rows
 * 0..3; the response row index it accepts is below four. */
static const uint8_t resource_pattern[] = {
    2, 2, U16(258), 2, 4, U16(0), 2, 8, U16(0),
    2, 10, U16(7), 2, 12, U16(258), 2, 14, U16(3), 2, 18, U16(1),
    2, 20, U16(7), 2, 22, U16(2), 2, 28, U16(2),
    2, 30, U16(7), 2, 32, U16(2), 2, 38, U16(3),
    0x80, 16, 6, 3,     /* row 1 lower handle = row 0's + 3 */
    0x80, 34, 24, 1,    /* row 3 resource = row 2's + 1 */
    0x80, 36, 26, 1,    /* row 3 lower handle = row 2's + 1 */
    0,
};

static inline __attribute__((always_inline)) int resource_table_shape(const uint8_t *p)
{
    return read16(p + 24u) < 0x100u && /* the caller matched row 0's type and mode */
           pattern_matches(p, resource_pattern);
}

/* Primary/secondary diagnostic Tx table: four rows of (u32 CAN ID, u8
 * controller, u8 pad, u16 class-local HTH) for 0x7A9, 0x7A9, 0x7A8, 0x7A8 on
 * controller zero; each pair shares one HTH and the secondary sits one above
 * the primary. */
static const uint8_t diagnostic_pattern[] = {
    6, 0, U32(0x7a9u), 0, 0, 6, 8, U32(0x7a9u), 0, 0,
    6, 16, U32(0x7a8u), 0, 0, 6, 24, U32(0x7a8u), 0, 0,
    0x80, 14, 6, 0,     /* the functional 0x7A9 row shares the primary HTH */
    0x80, 22, 6, 1,     /* both 0x7A8 rows sit one handle above it */
    0x80, 30, 6, 1,
    0,
};

/* Application MPU table: 16 (start, end) pairs, then the 16 region
 * attributes of application context 0 and context 1. The resident's region
 * must be supervisor read/write/execute (0xB8) in context 0, where the
 * resident runs, and the helper's GlobalRAM transit region in both. */
static const uint8_t mpu_pattern[] = {
    4, 4, U32(0xfebdfffcu), 4, 8, U32(0xfebf7c00u), 4, 12, U32(0xfebffbfcu),
    4, 96, U32(0xfec00000u), 4, 100, U32(0xfffffffcu),
    4, 132, U32(0xb8u), 4, 176, U32(0xb8u), 4, 240, U32(0xb8u),
    0,
};

int32_t resolve_request_signer_image(
    const uint8_t *image, uint32_t *output, uint32_t *stock_handoff)
{
    uint32_t boot = UINT32_MAX, coordinator = UINT32_MAX, producer = UINT32_MAX;
    uint32_t freshness = UINT32_MAX, command5 = UINT32_MAX, lower_can = UINT32_MAX;
    uint32_t diagnostic_tx = UINT32_MAX, class_route = UINT32_MAX;
    uint32_t resources = UINT32_MAX, mpu_table = UINT32_MAX;
    uint32_t coordinator_after = 0;
    uint32_t offset;
    uint32_t q;
    unsigned index;
    uint32_t *config = output + BOOT_CALL_COUNT;

    *stock_handoff = UINT32_MAX;
    for (offset = 0; offset + SCAN_MARGIN <= CODEFLASH_SIZE; offset += 2u) {
        const uint8_t *p = image + offset;
        uint16_t first = read16(p);
        uint32_t word;

        /* Every candidate class is keyed on the high byte of the first
         * halfword; one load and a dispatch reject the common offset. */
        switch (first >> 8) {
        case 0x07:
            word = read32(p);
            if (word == 0x00610782u && /* prepare {r29, lp}, 1 */
                jarl22_run(image, offset + 4u, BOOT_CALL_COUNT) == BOOT_CALL_COUNT &&
                read16(image + offset + 24u) == 0x51e0u) {
                record_hit(&boot, offset);
            }
            if (word == 0x00210780u) {
                unsigned calls = jarl22_run(image, offset + 4u, COORDINATOR_CALL_LIMIT);
                q = offset + 4u + 4u * calls;
                if (calls >= 9u && calls < COORDINATOR_CALL_LIMIT &&
                    pattern_matches(image + q, coordinator_tail_pattern)) {
                    record_hit(&coordinator, offset);
                    coordinator_after = q;
                }
            }
            if (word == 0xf1e10780u && pattern_matches(p, producer_pattern)) {
                record_hit(&producer, offset);
            }
            if (first == 0x0786u) {
                if (pattern_matches(p, command5_pattern)) {
                    record_hit(&command5, offset);
                }
                if (pattern_matches(p, lower_can_pattern)) {
                    record_hit(&lower_can, offset);
                }
            }
            if ((offset & 3u) == 0u && word == 0x7a9u &&
                pattern_matches(p, diagnostic_pattern)) {
                record_hit(&diagnostic_tx, offset);
            }
            break;
        case 0xf0:
            if (first == 0xf006u && pattern_matches(p, freshness_pattern)) {
                record_hit(&freshness, offset);
            }
            break;
        case 0xff:
            if (first == 0xff00u && (read16(p + 2u) & 0xff00u) == 0xff00u &&
                p[2u] != 0xffu && p[4u] == 0xffu &&
                (p[5u] == 0xffu || p[5u] < 0x20u)) {
                record_hit(&class_route, offset);
            }
            break;
        case 0x00:
            if (first != 0u) {
                if (read16(p + 2u) == 258u && resource_table_shape(p)) {
                    record_hit(&resources, offset);
                }
            } else if ((offset & 3u) == 0u && read16(p + 2u) == 0u &&
                       pattern_matches(p, mpu_pattern)) {
                record_hit(&mpu_table, offset);
            }
            break;
        default:
            if ((first & HELPER_LO_MASK) == HELPER_LO_BASE && (offset & 3u) == 0u &&
                read16(p + 2u) == HELPER_HI) {
                mpu_table = CODEFLASH_SIZE; /* a stock pointer into the helper transit area */
            }
            break;
        }
    }
    if (boot < CODEFLASH_SIZE) {
        *stock_handoff = boot;
    }

    if (boot >= CODEFLASH_SIZE || coordinator >= CODEFLASH_SIZE ||
        producer >= CODEFLASH_SIZE) {
        return -1;
    }
    if (freshness >= CODEFLASH_SIZE || command5 >= CODEFLASH_SIZE ||
        lower_can >= CODEFLASH_SIZE) {
        return -2;
    }
    if (mpu_table >= CODEFLASH_SIZE) {
        return -3;
    }
    if (class_route >= CODEFLASH_SIZE) {
        return -11;
    }
    if (diagnostic_tx >= CODEFLASH_SIZE || resources >= CODEFLASH_SIZE) {
        return -4;
    }

    for (index = 0; index < BOOT_CALL_COUNT; ++index) {
        uint32_t target = jarl22_target(image, boot + 4u + index * 4u);
        if (target >= CODEFLASH_SIZE) {
            return -5;
        }
        output[index] = target;
    }

    {
        uint32_t context_init = jarl22_target(image, coordinator + 4u);
        uint32_t startup_final;
        uint32_t foreground;
        uint32_t gp = 0;
        uint32_t tp = 0;
        uint32_t capacity_table;
        uint32_t ring_words;
        uint32_t ring_bytes;
        uint32_t ring_producer;
        uint32_t ring_base = 0;
        uint32_t ring_hits = 0;
        uint32_t auth_trip;
        uint32_t command5_done;
        uint32_t global_hth;
        int16_t flag_displacement = 0;
        unsigned shadow_calls = 0;

        /* Candidate discovery already validated this complete call span. */
        for (q = coordinator + 8u; q < coordinator_after; q += 4u) {
            uint32_t target = jarl22_target(image, q);
            if (target >= CODEFLASH_SIZE) {
                return -6;
            }
            if (target + shadow_copy_pattern[0] <= CODEFLASH_SIZE &&
                pattern_matches(image + target, shadow_copy_pattern)) {
                ++shadow_calls;
            }
        }
        config[CONFIG_WORD_STARTUP_AFTER] = q;
        startup_final = jarl22_target(image, q + 2u);
        foreground = jarl22_target(image, q + 10u);
        if (context_init >= CODEFLASH_SIZE || shadow_calls != 1u ||
            startup_final >= CODEFLASH_SIZE ||
            foreground > CODEFLASH_SIZE - FOREGROUND_SIZE ||
            !resolve_foreground(image, foreground, &flag_displacement)) {
            return -6;
        }
        if (!recover_context(image, context_init, &gp, &tp)) {
            return -7;
        }
        config[CONFIG_WORD_CONTEXT_INIT] = context_init;
        config[CONFIG_WORD_STARTUP_FIRST] = coordinator + 8u;
        config[CONFIG_WORD_STARTUP_FINAL] = startup_final;
        /* `movhi hi, r0, r1; ld.bu disp16[r1], r1`: bits 15..1 of an extended
         * byte-load displacement are its signed value. */
        config[CONFIG_WORD_PROFILE_GATE] =
            ((uint32_t)read16(image + foreground + 0x10u) << 16) +
            (uint32_t)((int16_t)read16(image + foreground + 0x14u) & -2);
        config[CONFIG_WORD_TICK_COUNTER] =
            gp + (uint32_t)(int16_t)read16(image + foreground + 0x52u);

        /* `ld.hu disp16[r6], r29` with r6 = tp + 2 * class reads the ring
         * capacity; class 0 is the request ring. */
        capacity_table =
            tp + (uint32_t)((int16_t)read16(image + producer + 44u) & -2);
        if (!recover_ring_producer(image, producer, gp, &ring_producer) ||
            (capacity_table & 1u) != 0u ||
            capacity_table < 0x100u || capacity_table + 2u > CODEFLASH_SIZE ||
            ring_producer < LOCAL_RAM_BASE || ring_producer >= LOCAL_RAM_END) {
            return -8;
        }
        ring_words = read16(image + capacity_table);
        ring_bytes = ring_words * 4u;
        for (offset = capacity_table - 0x100u; offset < capacity_table; offset += 2u) {
            uint32_t value = read32(image + offset);
            uint32_t gap = ring_producer - value;
            if (value >= LOCAL_RAM_BASE && value < LOCAL_RAM_END &&
                gap - ring_bytes <= 0x40u) {
                ring_base = value;
                ++ring_hits;
            }
        }
        if (ring_hits != 1u) {
            return -8;
        }
        config[CONFIG_WORD_RING_BASE] = ring_base;
        config[CONFIG_WORD_RING_PRODUCER] = ring_producer;
        config[CONFIG_WORD_RUNTIME_GEOMETRY] =
            ring_words | ((uint32_t)(uint16_t)flag_displacement << 16);

        if (!recover_auth_trip(image, freshness, gp, &auth_trip)) {
            return -9;
        }
        /* `st.b r0, disp16[gp]` is the wrapper's completion byte; its command
         * globals start 0x1C below it. */
        command5_done = gp + (uint32_t)(int16_t)read16(image + command5 + 16u);
        if (command5_done < LOCAL_RAM_BASE || command5_done >= LOCAL_RAM_END) {
            return -10;
        }
        config[CONFIG_WORD_AUTH_RESET] = auth_trip + 4u;
        config[CONFIG_WORD_AUTH_TRIP] = auth_trip;
        config[CONFIG_WORD_FRESHNESS_ENCODE] = freshness;
        config[CONFIG_WORD_COMMAND5_SYNC] = command5;
        config[CONFIG_WORD_LOWER_CAN_WRITE] = lower_can;
        config[CONFIG_WORD_COMMAND5_GLOBALS] = command5_done - 0x1cu;

        config[CONFIG_WORD_STATE_BASE] = RESIDENT_BASE;
        config[CONFIG_WORD_SCRATCH_BASE] = HELPER_BASE + HELPER_CODE_LIMIT;

        /* The class-route row's third byte converts the diagnostic table's
         * class-local primary HTH into the transmit-resource row index. */
        global_hth = (uint32_t)image[class_route + 2u] +
                     read16(image + diagnostic_tx + 6u);
        if (global_hth >= 4u) {
            return -11;
        }
        config[CONFIG_WORD_RESPONSE_HANDLE] =
            read16(image + resources + 10u * global_hth + 6u);

        for (index = 0; index < LOOP_CALL_COUNT; ++index) {
            uint32_t target = jarl22_target(image, foreground + foreground_call_offsets[index]);
            if (target >= CODEFLASH_SIZE) {
                return -12;
            }
            config[CONFIG_WORD_LOOP_CALL_0 + index] = target;
        }
    }
    return 0;
}
