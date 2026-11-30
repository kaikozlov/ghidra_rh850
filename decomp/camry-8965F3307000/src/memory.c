#include "camry.h"

#include <stdint.h>

/* Leaf memory routines from CodeFlash. Block structure follows the original
 * control flow. These are equivalent C: GCC does not byte-match this image.
 */

#ifdef CAMRY_HOST
static void *camry_bytes(const void *pointer) {
    return camry_host_resolve(pointer);
}
/* A host window (region, alias, register, lazy page) ends where its backing
   does, and the byte after it has backing of its own. Bulk access copies one
   window at a time: camry_room is how far a pointer reaches, camry_next is
   the host byte `count` past it. */
static unsigned long camry_room(const void *pointer, uint32_t *address, unsigned long remaining) {
    return camry_host_span(pointer, address, remaining);
}
static uint8_t *camry_next(uint8_t *pointer, uint32_t address, unsigned long room, uint32_t count) {
    return room <= count ? camry_host_ptr(address + count) : pointer + count;
}
#else
static void *camry_bytes(const void *pointer) {
    return (void *)(uintptr_t)pointer;
}
static unsigned long camry_room(const void *pointer, uint32_t *address, unsigned long remaining) {
    (void)pointer;
    (void)address;
    return remaining;
}
static uint8_t *camry_next(uint8_t *pointer, uint32_t address, unsigned long room, uint32_t count) {
    (void)address;
    (void)room;
    return pointer + count;
}
#endif

static void copy_run(uint8_t *dest, const uint8_t *src, uint32_t byte_count) {
    if ((((uintptr_t)dest | (uintptr_t)src) & 3u) == 0u) {
        while (byte_count > 31u) {
            uint32_t *out = (uint32_t *)dest;
            const uint32_t *in = (const uint32_t *)src;
            out[0] = in[0];
            out[1] = in[1];
            out[2] = in[2];
            out[3] = in[3];
            out[4] = in[4];
            out[5] = in[5];
            out[6] = in[6];
            out[7] = in[7];
            dest += 32;
            src += 32;
            byte_count -= 32u;
        }
        if (byte_count > 15u) {
            uint32_t *out = (uint32_t *)dest;
            const uint32_t *in = (const uint32_t *)src;
            out[0] = in[0];
            out[1] = in[1];
            out[2] = in[2];
            out[3] = in[3];
            dest += 16;
            src += 16;
            byte_count -= 16u;
        }
        while (byte_count > 3u) {
            *(uint32_t *)dest = *(const uint32_t *)src;
            dest += 4;
            src += 4;
            byte_count -= 4u;
        }
    }
    while (byte_count != 0u) {
        *dest++ = *src++;
        byte_count -= 1u;
    }
}

static void zero_words(uint8_t *dest, uint32_t size) {
    uint32_t offset = 0;
    while (offset < size) {
        *(uint32_t *)(dest + offset) = 0;
        offset += 4u;
    }
}

static void zero_run(uint8_t *dest, uint32_t byte_count) {
    if (((uintptr_t)dest & 3u) != 0u && byte_count > 3u) {
        uint32_t head = 4u - ((uintptr_t)dest & 3u);
        byte_count -= head;
        while (head != 0u) {
            *dest++ = 0;
            head -= 1u;
        }
    }
    while (byte_count > 0x7fu) {
        zero_words(dest, 0x80u);
        dest += 0x80;
        byte_count -= 0x80u;
    }
    if (byte_count > 0x3fu) {
        zero_words(dest, 0x40u);
        dest += 0x40;
        byte_count -= 0x40u;
    }
    if (byte_count > 0x1fu) {
        zero_words(dest, 0x20u);
        dest += 0x20;
        byte_count -= 0x20u;
    }
    if (byte_count > 0xfu) {
        zero_words(dest, 0x10u);
        dest += 0x10;
        byte_count -= 0x10u;
    }
    while (byte_count > 3u) {
        *(uint32_t *)dest = 0;
        dest += 4;
        byte_count -= 4u;
    }
    while (byte_count != 0u) {
        *dest++ = 0;
        byte_count -= 1u;
    }
}

typedef enum { CAMRY_COPY, CAMRY_ZERO, CAMRY_COPY_WORDS, CAMRY_UPDATE_WORDS } CamryWalk;

/* One walk over byte_count bytes. The word modes store four bytes per step,
   and CAMRY_UPDATE_WORDS compares first and reports whether any word
   differed. A window that ends inside a word leaves that word's remaining
   bytes to the next window, byte by byte. */
static uint32_t walk(void *destination, const void *source, uint32_t byte_count, CamryWalk mode) {
    uint32_t differed = 0;
    while (byte_count != 0u) {
        uint8_t *dest = camry_bytes(destination);
        const uint8_t *src = mode == CAMRY_ZERO ? dest : camry_bytes(source);
        uint32_t dest_address = 0;
        uint32_t src_address = 0;
        unsigned long dest_room = camry_room(dest, &dest_address, byte_count);
        unsigned long src_room = mode == CAMRY_ZERO ? byte_count : camry_room(src, &src_address, byte_count);
        uint32_t chunk = (uint32_t)(dest_room < src_room ? dest_room : src_room);
        uint32_t offset = 0;
        if (mode == CAMRY_COPY) {
            copy_run(dest, src, chunk);
        } else if (mode == CAMRY_ZERO) {
            zero_run(dest, chunk);
        } else {
            while (offset < chunk) {
                uint32_t width = chunk - offset < 4u ? chunk - offset : 4u;
                uint32_t index;
                if (width == 4u && (((uintptr_t)dest | (uintptr_t)src) & 3u) == 0u) {
                    uint32_t value = *(const uint32_t *)(src + offset);
                    if (mode == CAMRY_COPY_WORDS || *(uint32_t *)(dest + offset) != value) {
                        *(uint32_t *)(dest + offset) = value;
                        differed = 1;
                    }
                } else {
                    for (index = 0; index < width; index += 1) {
                        uint8_t value = src[offset + index];
                        if (mode == CAMRY_COPY_WORDS || dest[offset + index] != value) {
                            dest[offset + index] = value;
                            differed = 1;
                        }
                    }
                }
                offset += width;
            }
        }
        byte_count -= chunk;
        if (byte_count == 0u)
            break;
        destination = camry_next(dest, dest_address, dest_room, chunk);
        if (mode != CAMRY_ZERO)
            source = camry_next((uint8_t *)src, src_address, src_room, chunk);
    }
    return differed;
}

void *memcpy_forward(void *destination, void *source, uint32_t byte_count) {
    void *first = destination;
    walk(destination, source, byte_count, CAMRY_COPY);
    return first;
}

void memzero(void *destination, uint32_t byte_count) {
    walk(destination, destination, byte_count, CAMRY_ZERO);
}

void copy_whole_words(uint32_t *destination, uint32_t *source, uint16_t byte_count) {
    walk(destination, source, ((uint32_t)byte_count >> 2) * 4u, CAMRY_COPY_WORDS);
}

uint32_t update_whole_words(uint32_t *destination, uint32_t *source, uint16_t byte_count) {
    return walk(destination, source, ((uint32_t)byte_count >> 2) * 4u, CAMRY_UPDATE_WORDS);
}

void clear_application_ram_4k(void) {
    uint32_t address = 0xfebe7000u;
    while (address < 0xfebe8000u) {
        camry_write32(address, 0);
        address += 4u;
    }
}
