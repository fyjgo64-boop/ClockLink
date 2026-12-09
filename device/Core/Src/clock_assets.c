#include "clock_assets.h"
#include "clocklink_fallback_font.h"
#include "w25q16.h"
#include <stddef.h>
#include <string.h>

/* The UIAT record on W25Q16 keeps its original layout. */
typedef struct {
    uint16_t digits[11][22];
    uint32_t weather[6][22];
    ClockAtlas text;
} ClockAtlasImage;

static ClockAtlas atlas;
static uint8_t loaded;
static uint32_t font_base;
static uint8_t font_count;
static uint8_t supplemental_fonts;
static struct {
    uint32_t crc;
    ClockFont face;
} font_record;
static uint8_t active_id = 0xffu;

static uint32_t le32(const uint8_t *p)
{
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) |
           ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}

static uint32_t checksum_update(uint32_t crc, const void *bytes, uint16_t size)
{
    const uint8_t *data = bytes;
    for (uint16_t i = 0u; i < size; ++i) {
        crc ^= data[i];
        for (uint8_t bit = 0u; bit < 8u; ++bit)
            crc = (crc >> 1) ^ ((crc & 1u) ? 0xedb88320u : 0u);
    }
    return crc;
}

static uint8_t load_atlas(uint32_t address, uint32_t expected)
{
    const uint32_t labels_offset = offsetof(ClockAtlasImage, text);
    const uint32_t labels_end = labels_offset + sizeof(atlas);
    const uint16_t tail = sizeof(ClockAtlasImage) - labels_end;
    uint8_t buffer[64];
    uint32_t crc = 0xffffffffu;

    for (uint32_t offset = 0u; offset < labels_offset;) {
        uint32_t remaining = labels_offset - offset;
        uint16_t count = remaining < sizeof(buffer) ? (uint16_t)remaining : sizeof(buffer);
        if (!W25Q_Read(address + offset, buffer, count)) return 0u;
        crc = checksum_update(crc, buffer, count);
        offset += count;
    }
    if (!W25Q_Read(address + labels_offset, &atlas, sizeof(atlas))) return 0u;
    crc = checksum_update(crc, &atlas, sizeof(atlas));
    if (tail) {
        if (!W25Q_Read(address + labels_end, buffer, tail)) return 0u;
        crc = checksum_update(crc, buffer, tail);
    }
    return (uint8_t)(~crc == expected);
}

void ClockAssets_Load(void)
{
    uint8_t header[12], entry[16];
    loaded = 0u;
    font_base = 0u;
    font_count = 0u;
    active_id = 0xffu;
    supplemental_fonts = (uint8_t)(W25Q_Read(CLOCK_FONT_BANK, header, 8u) &&
                                  !memcmp(header, "CLKLFNT2", 8u));
    if (!W25Q_Read(CLOCK_ASSET_BASE, header, sizeof(header)) ||
        memcmp(header, "CLAF", 4u) || header[4] != 1u || header[5] != 0u ||
        !header[6] || header[6] > 15u || header[7]) return;
    uint32_t size = le32(header + 8);
    if (size < 256u || size > CLOCK_ASSET_MAX_BYTES) return;
    for (uint8_t i = 0u; i < header[6]; ++i) {
        if (!W25Q_Read(CLOCK_ASSET_BASE + 12u + (uint32_t)i * sizeof(entry), entry, sizeof(entry))) return;
        uint32_t offset = le32(entry + 4);
        uint32_t length = le32(entry + 8);
        if (offset < 256u || offset > size || length > size - offset) continue;
        if (!memcmp(entry, "UIAT", 4u) && length == sizeof(ClockAtlasImage)) {
            loaded = load_atlas(CLOCK_ASSET_BASE + offset, le32(entry + 12));
        } else if (!memcmp(entry, "FNT3", 4u) &&
                   (length == CLOCK_FONT_COUNT * sizeof(font_record) ||
                    length == CLOCK_FONT_SEVEN_SEGMENT * sizeof(font_record))) {
            font_base = CLOCK_ASSET_BASE + offset;
            font_count = (uint8_t)(length / sizeof(font_record));
        }
        if (loaded && font_base) break;
    }
}

const ClockAtlas *ClockAssets_Atlas(void) { return loaded ? &atlas : 0; }

static uint8_t load_font(uint32_t address, uint8_t id)
{
    return (uint8_t)(W25Q_Read(address + (uint32_t)id * sizeof(font_record), &font_record, sizeof(font_record)) &&
           ~checksum_update(0xffffffffu, &font_record.face, sizeof(font_record.face)) == font_record.crc);
}

const ClockFont *ClockAssets_Font(uint8_t id)
{
    if (id >= CLOCK_FONT_COUNT) id = CLOCK_FONT_DEFAULT;
    if (id != active_id) {
        active_id = id;
        if ((id >= font_count || !load_font(font_base, id)) &&
            (!supplemental_fonts || !load_font(CLOCK_FONT_BANK + 8u, id)))
            clocklink_expand_font(&font_record.face);
    }
    return &font_record.face;
}
