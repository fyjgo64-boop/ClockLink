/*
 * app_store.c —— 掉电存储（W25Q16 双扇区 A/B）
 *
 * 记录布局（65 字节，占用扇区开头）：
 *   [0..3]   'C','L','K','1'
 *   [4]      版本 = 3，兼容读取 1、2
 *   [5]      序号 seq（每保存一次 +1，用来挑最新）
 *   [6..15]  5 组闹钟：前两组小时的位 5–6 存铃声与时钟音效，各分钟的位 7 合存字体与语言
 *   [16]     设置：flash(0-1) | 24H(2) | auto(3-4) | dial(5-6) | 预报有效(7)
 *   [17..58] 7 天天气：每天 low(int8) high(int8) humidity kind aqi(2B) = 6 字节
 *   [59..62] 接收日期 YYYYMMDD（小端）
 *   [63]     CRC8（覆盖 0..62）
 *   [64]     提交标记 A5，数据回读一致后单独写入
 *
 * A/B 轮换：保存时写到“不是最新”的那个扇区，序号 +1；断电写到一半时，
 * 另一个扇区里的上一条记录仍然完整可用。
 */

#include "main.h"
#include "app_store.h"
#include "app_weather.h"
#include "w25q16.h"
#include <string.h>

#define STORE_SIZE 65u
#define STORE_VERSION 4u
#define STORE_COMMIT 0xA5u
#define SLOT_A 0u
#define SLOT_B 1u

static uint8_t s_available;
static uint8_t s_slot;      /* 最新记录所在扇区 */
static uint8_t s_seq;       /* 最新记录的序号 */
static volatile uint8_t s_day_pages;

static uint8_t crc8(const uint8_t *data, uint8_t len)
{
    uint8_t crc = 0u;
    for (uint8_t i = 0u; i < len; ++i) {
        crc ^= data[i];
        for (uint8_t bit = 0u; bit < 8u; ++bit) {
            crc = (uint8_t)((crc << 1) ^ ((crc & 0x80u) ? 0x07u : 0u));
        }
    }
    return crc;
}

static void pack(const AppStoreData *in, uint8_t seq, uint8_t *rec)
{
    for (uint8_t i = 0u; i < STORE_SIZE; ++i) rec[i] = 0u;
    rec[0] = 'C';
    rec[1] = 'L';
    rec[2] = 'K';
    rec[3] = '1';
    rec[4] = STORE_VERSION;
    rec[5] = seq;
    for (uint8_t i = 0u; i < LOCAL_ALARM_COUNT; ++i) {
        rec[6u + i * 2u] = in->alarms[i].hour;
        rec[7u + i * 2u] = (uint8_t)((in->alarms[i].minute & 0x3Fu) |
                                     (in->alarms[i].enabled ? 0x40u : 0u) |
                                     (((in->font >> i) & 1u) << 7));
    }
    rec[6] |= (uint8_t)((in->tone << APP_STORE_TONE_SHIFT) & APP_STORE_TONE_MASK);
    rec[8] |= (uint8_t)((in->sound << APP_STORE_TONE_SHIFT) & APP_STORE_TONE_MASK);
    rec[16] = (uint8_t)((in->flash & 3u) | (in->format == 24u ? 4u : 0u) |
                        ((in->auto_index & 3u) << 3) | ((in->dial & 3u) << 5) |
                        (in->forecast_valid ? 0x80u : 0u));
    for (uint8_t d = 0u; d < APP_STORE_DAYS; ++d) {
        uint8_t *p = &rec[17u + d * 6u];
        p[0] = (uint8_t)in->days[d].low_c;
        p[1] = (uint8_t)in->days[d].high_c;
        p[2] = in->days[d].humidity;
        p[3] = in->days[d].kind;
        p[4] = (uint8_t)(in->days[d].aqi & 0xFFu);
        p[5] = (uint8_t)(in->days[d].aqi >> 8);
    }
    for (uint8_t i = 0u; i < 4u; ++i) rec[59u + i] = (uint8_t)(in->forecast_date >> (8u * i));
    /* 接收日期只占低 27 位，最高两位空着：bit31 = 防烧屏，bit30 = 课表闹钟（v4 起）。 */
    if (in->burn) rec[62] |= 0x80u;
    if (in->course) rec[62] |= 0x40u;
    rec[63] = crc8(rec, 63u);
    rec[64] = STORE_COMMIT;
}

static uint8_t unpack(const uint8_t *rec, AppStoreData *out, uint8_t *seq)
{
    if (rec[0] != 'C' || rec[1] != 'L' || rec[2] != 'K' || rec[3] != '1') return 0u;
    if (rec[4] == 1u) {
        if (rec[59] != crc8(rec, 59u)) return 0u;
    } else if ((rec[4] != 2u && rec[4] != STORE_VERSION) || rec[64] != STORE_COMMIT ||
               rec[63] != crc8(rec, 63u)) return 0u;

    out->font = 0u;
    out->tone = (rec[6] & APP_STORE_TONE_MASK) >> APP_STORE_TONE_SHIFT;
    out->sound = (rec[8] & APP_STORE_TONE_MASK) >> APP_STORE_TONE_SHIFT;
    for (uint8_t i = 0u; i < LOCAL_ALARM_COUNT; ++i) {
        uint8_t hour = rec[6u + i * 2u];
        if (i < 2u) hour &= (uint8_t)~APP_STORE_TONE_MASK;
        uint8_t minute = (uint8_t)(rec[7u + i * 2u] & 0x3Fu);
        if (hour > 23u || minute > 59u) return 0u;
        out->alarms[i].hour = hour;
        out->alarms[i].minute = minute;
        out->alarms[i].enabled = (uint8_t)((rec[7u + i * 2u] & 0x40u) ? 1u : 0u);
        if (rec[4] != 1u) out->font |= (uint8_t)((rec[7u + i * 2u] >> 7) << i);
    }

    out->flash = (uint8_t)(rec[16] & 3u);
    out->format = (uint8_t)((rec[16] & 4u) ? 24u : 12u);
    out->auto_index = (uint8_t)((rec[16] >> 3) & 3u);
    out->dial = (uint8_t)(rec[4] == STORE_VERSION ? (rec[16] >> 5) & 3u : 0u);

    out->forecast_valid = (uint8_t)(rec[16] >> 7);
    out->forecast_date = 0u;
    for (uint8_t d = 0u; d < APP_STORE_DAYS; ++d) {
        const uint8_t *p = &rec[17u + d * 6u];
        out->days[d].low_c = (int8_t)p[0];
        out->days[d].high_c = (int8_t)p[1];
        out->days[d].humidity = p[2];
        out->days[d].kind = p[3];
        out->days[d].aqi = (uint16_t)((uint16_t)p[4] | ((uint16_t)p[5] << 8));
        if (out->days[d].humidity > 100u || out->days[d].kind > APP_WEATHER_KIND_MAX) return 0u;
        if (rec[4] == 1u && (p[0] || p[1] || p[2] || p[3] || p[4] || p[5]))
            out->forecast_valid = 1u;
    }
    if (rec[4] != 1u)
        for (uint8_t i = 0u; i < 4u; ++i) out->forecast_date |= (uint32_t)rec[59u + i] << (8u * i);
    /* v4 起 bit31 = 防烧屏、bit30 = 课表闹钟；更老的记录没这两位，按“开”处理。 */
    out->burn = (uint8_t)(rec[4] >= 4u ? ((out->forecast_date >> 31) & 1u) : 1u);
    out->course = (uint8_t)(rec[4] >= 4u ? ((out->forecast_date >> 30) & 1u) : 1u);
    out->forecast_date &= 0x3FFFFFFFu;

    *seq = rec[5];
    return 1u;
}

uint8_t AppStore_Init(void)
{
    s_available = W25Q_Init();
    s_slot = SLOT_A;
    s_seq = 0u;
    return s_available;
}

uint8_t AppStore_Available(void)
{
    return s_available;
}

uint8_t AppStore_Load(AppStoreData *out)
{
    uint8_t a[STORE_SIZE], b[STORE_SIZE];
    AppStoreData da, db;
    uint8_t seq_a = 0u, seq_b = 0u;

    if (!s_available || out == 0) return 0u;

    uint8_t ok_a = (uint8_t)(W25Q_Read(SLOT_A * W25Q_SECTOR_SIZE, a, STORE_SIZE) && unpack(a, &da, &seq_a));
    uint8_t ok_b = (uint8_t)(W25Q_Read(SLOT_B * W25Q_SECTOR_SIZE, b, STORE_SIZE) && unpack(b, &db, &seq_b));

    if (!ok_a && !ok_b) return 0u;
    if (ok_a && (!ok_b || (int8_t)(seq_a - seq_b) > 0)) {
        *out = da;
        s_slot = SLOT_A;
        s_seq = seq_a;
    } else {
        *out = db;
        s_slot = SLOT_B;
        s_seq = seq_b;
    }
    return 1u;
}

uint8_t AppStore_Save(const AppStoreData *in)
{
    uint8_t rec[STORE_SIZE], check[STORE_SIZE];
    uint8_t target;

    if (!s_available || in == 0) return 0u;

    target = (uint8_t)(s_slot == SLOT_A ? SLOT_B : SLOT_A);
    pack(in, (uint8_t)(s_seq + 1u), rec);
    uint32_t addr = target * W25Q_SECTOR_SIZE;
    if (!W25Q_WriteSector(target, rec, STORE_SIZE - 1u) ||
        !W25Q_Read(addr, check, STORE_SIZE - 1u) ||
        memcmp(rec, check, STORE_SIZE - 1u) != 0 ||
        !W25Q_Program(addr + STORE_SIZE - 1u, rec + STORE_SIZE - 1u, 1u) ||
        !W25Q_Read(addr + STORE_SIZE - 1u, check, 1u) || check[0] != STORE_COMMIT) return 0u;

    s_slot = target;
    s_seq = (uint8_t)(s_seq + 1u);
    return 1u;
}
/* A slot contains a commit word, count, generation, their bitwise inverse, then
 * sorted 32-bit minute keys. The inverse rejects partly erased slot headers.
 * The host writes the commit word only after it has verified the rest of the slot. */
typedef struct {
    uint32_t magic;
    uint16_t count;
    uint16_t generation;
    uint32_t inverse;
} SlotHeader;

#define COURSE_MAGIC 0x31535243u /* CRS1 */
#define DAY_MAGIC    0x31594144u /* DAY1 */
#define TERM_MAGIC   0x314d5254u /* TRM1 */
#define PACKED_TERM_MAGIC 0x324d5254u /* TRM2 */
#define DAY_FRAME_BYTES 1024u
#define TERM_KEYS_OFFSET 24u
#define PACKED_FRAME_REF 0x80000000u
#define PACKED_FRAME_INDEX 0xfffu
#define PACKED_HEADER_BYTES 256u

/* The header format is shared by reminder keys and display bitmaps. */
static uint32_t active_slot(uint32_t base, uint32_t step, uint32_t magic,
                            uint16_t capacity, SlotHeader *active)
{
    uint32_t chosen = 0u;
    for (uint32_t addr = base; addr <= base + step; addr += step) {
        SlotHeader slot;
        if (!W25Q_Read(addr, &slot, sizeof(slot))) return UINT32_MAX;
        if ((slot.magic == magic || (magic == TERM_MAGIC && slot.magic == PACKED_TERM_MAGIC)) &&
            slot.count <= capacity &&
            slot.inverse == ~(((uint32_t)slot.generation << 16) | slot.count) &&
            (!chosen || (int16_t)(slot.generation - active->generation) > 0)) {
            *active = slot;
            chosen = addr;
        }
    }
    return chosen;
}

static uint32_t term_slot(SlotHeader *slot)
{
    return active_slot(W25Q_TERM_BASE, W25Q_TERM_SLOT, TERM_MAGIC,
                       (W25Q_SECTOR_SIZE - sizeof(*slot)) / 4u, slot);
}

uint8_t AppStore_AllowLegacyTermWrite(void)
{
    SlotHeader slot;
    uint32_t base = term_slot(&slot);
    return (uint8_t)(base == 0u || (base != UINT32_MAX && slot.magic != PACKED_TERM_MAGIC));
}

int8_t AppStore_CourseDue(uint32_t minute)
{
    SlotHeader active;
    uint32_t base = term_slot(&active);
    unsigned offset = TERM_KEYS_OFFSET;
    if (!base) {
        base = active_slot(W25Q_COURSE_BASE, W25Q_SECTOR_SIZE, COURSE_MAGIC,
                           (W25Q_SECTOR_SIZE - sizeof(active)) / 4u, &active);
        offset = sizeof(active);
    }
    if (base == UINT32_MAX) return -1;
    if (!base) return 0;
    uint16_t lo = 0u, hi = active.count;
    while (lo < hi) {
        uint16_t mid = (uint16_t)((lo + hi) / 2u);
        uint32_t key;
        if (!W25Q_Read(base + offset + 4u * mid, &key, sizeof(key))) return -1;
        if (key == minute) return 1;
        if (key < minute) lo = (uint16_t)(mid + 1u);
        else hi = mid;
    }
    return 0;
}

static uint32_t term_frame(uint32_t base, const SlotHeader *slot, uint32_t date, uint32_t page)
{
    uint16_t meta[3]; /* First date key, date-index length, OLED frame count. */
    uint16_t entry = 0u;
    if (!W25Q_Read(base + sizeof(SlotHeader), meta, sizeof(meta))) return UINT32_MAX;
    uint32_t index = TERM_KEYS_OFFSET + 4u * slot->count;
    uint32_t frames = index + 2u * meta[1];
    uint8_t packed = (uint8_t)(slot->magic == PACKED_TERM_MAGIC);
    if (!meta[2] || meta[2] > PACKED_FRAME_INDEX + 1u || frames > W25Q_TERM_SLOT ||
        (!packed && frames + DAY_FRAME_BYTES * meta[2] > W25Q_TERM_SLOT)) {
        s_day_pages = 0u;
        return 0u;
    }
    uint32_t day = (((date / 10000u) - 2000u) << 9) | ((date / 100u % 100u) << 5) | (date % 100u);
    day -= meta[0];
    if (day < meta[1] && !W25Q_Read(base + index + 2u * day, &entry, sizeof(entry))) return UINT32_MAX;
    unsigned first = entry >> 4, count = entry & 15u;
    if (!count || first + count > meta[2]) {
        s_day_pages = 1u;
        first = 0u; /* Common empty-day frame. */
    } else {
        s_day_pages = (uint8_t)count;
        first += page % count;
    }
    return packed ? (PACKED_FRAME_REF | base | first) : base + frames + DAY_FRAME_BYTES * first;
}

uint32_t AppStore_DayFrame(uint32_t date, uint32_t page)
{
    SlotHeader active;
    uint32_t base = term_slot(&active);
    if (base) return base == UINT32_MAX ? base : term_frame(base, &active, date, page);
    base = active_slot(W25Q_DAY_BASE, W25Q_DAY_SLOT, DAY_MAGIC,
                       (W25Q_DAY_SLOT - sizeof(active) - 4u) / DAY_FRAME_BYTES, &active);
    uint32_t stored_date = 0u;
    if (base == UINT32_MAX || (base && !W25Q_Read(base + sizeof(active), &stored_date, 4u)))
        return UINT32_MAX;
    s_day_pages = base && stored_date == date ? (uint8_t)active.count : 0u;
    if (!s_day_pages) return 0u;
    return base + sizeof(active) + 4u + (page % active.count) * DAY_FRAME_BYTES;
}

typedef struct {
    uint32_t address;
    uint16_t remaining;
    uint8_t next, loaded;
    uint8_t bytes[64];
} PackedInput;

static int packed_byte(PackedInput *input)
{
    if (input->next == input->loaded) {
        uint16_t length = input->remaining;
        if (length > sizeof(input->bytes)) length = sizeof(input->bytes);
        if (!length || !W25Q_Read(input->address, input->bytes, length)) return -1;
        input->address += length;
        input->remaining -= length;
        input->next = 0u;
        input->loaded = (uint8_t)length;
    }
    return input->bytes[input->next++];
}

static uint8_t packed_block(uint32_t offsets, uint32_t data, uint32_t size,
                            uint16_t block, uint8_t *pixels, unsigned length)
{
    uint32_t span[2];
    if (!W25Q_Read(offsets + 4u * block, span, sizeof(span)) || span[1] > size ||
        span[0] >= span[1] || span[1] - span[0] > length) return 0u;
    uint16_t bytes = (uint16_t)(span[1] - span[0]);
    if (bytes == length) return W25Q_Read(data + span[0], pixels, bytes);

    PackedInput input;
    input.address = data + span[0];
    input.remaining = bytes;
    input.next = input.loaded = 0u;
    while (length) {
        int token = packed_byte(&input);
        if (token < 0 || token == 128) return 0u;
        unsigned count = (unsigned)(token < 128 ? token + 1 : 257 - token);
        if (count > length) return 0u;
        length -= count;
        if (token >= 128) {
            int byte = packed_byte(&input);
            if (byte < 0) return 0u;
            memset(pixels, byte, count);
            pixels += count;
        } else {
            while (count--) {
                int byte = packed_byte(&input);
                if (byte < 0) return 0u;
                *pixels++ = (uint8_t)byte;
            }
        }
    }
    return (uint8_t)(!input.remaining && input.next == input.loaded);
}

static uint8_t read_packed_frame(uint32_t reference, uint8_t *pixels)
{
    uint32_t base = reference & ~(PACKED_FRAME_REF | PACKED_FRAME_INDEX);
    uint16_t frame = (uint16_t)(reference & PACKED_FRAME_INDEX);
    if (base != W25Q_TERM_BASE && base != W25Q_TERM_BASE + W25Q_TERM_SLOT) return 0u;
    SlotHeader slot;
    uint16_t meta[3];
    if (!W25Q_Read(base, &slot, sizeof(slot)) || slot.magic != PACKED_TERM_MAGIC ||
        !W25Q_Read(base + sizeof(slot), meta, sizeof(meta)) || frame >= meta[2]) return 0u;

    uint32_t graphics = TERM_KEYS_OFFSET + 4u * slot.count + 2u * meta[1];
    struct { uint16_t heads, bodies; uint32_t size; } table;
    if (graphics > W25Q_TERM_SLOT - sizeof(table) ||
        !W25Q_Read(base + graphics, &table, sizeof(table)) || !table.bodies ||
        table.heads > meta[2] || table.bodies > meta[2]) return 0u;
    uint32_t map = graphics + sizeof(table);
    uint32_t offsets = map + (table.heads ? 4u * meta[2] : 0u);
    uint32_t data = offsets + 4u * (table.heads + table.bodies + 1u);
    if (data > W25Q_TERM_SLOT || table.size > W25Q_TERM_SLOT - data) return 0u;
    if (!table.heads)
        return (uint8_t)(table.bodies == meta[2] &&
               packed_block(base + offsets, base + data, table.size, frame, pixels, DAY_FRAME_BYTES));

    uint16_t blocks[2];
    if (!W25Q_Read(base + map + 4u * frame, blocks, sizeof(blocks)) ||
        blocks[0] >= table.heads || blocks[1] >= table.bodies) return 0u;
    return (uint8_t)(packed_block(base + offsets, base + data, table.size, blocks[0], pixels, PACKED_HEADER_BYTES) &&
           packed_block(base + offsets, base + data, table.size, (uint16_t)(table.heads + blocks[1]),
                        pixels + PACKED_HEADER_BYTES, DAY_FRAME_BYTES - PACKED_HEADER_BYTES));
}

uint8_t AppStore_ReadDayFrame(uint32_t frame, uint8_t *pixels)
{
    uint8_t packed = (uint8_t)((frame & PACKED_FRAME_REF) != 0u);
    if (!(packed ? read_packed_frame(frame, pixels) : W25Q_Read(frame, pixels, DAY_FRAME_BYTES))) return 0u;
    if (packed || frame < W25Q_DAY_BASE)
        for (unsigned i = 0; i < DAY_FRAME_BYTES; ++i) pixels[i] = (uint8_t)~pixels[i];
    return 1u;
}

uint8_t AppStore_DayPages(void) { return s_day_pages; }

uint16_t AppStore_NextCourse(uint32_t date, uint16_t minute, uint8_t *page)
{
    SlotHeader slot;
    uint32_t base = term_slot(&slot);
    struct { uint16_t first, span, frames, encoding; uint32_t archive; } meta;
    if (!base || base == UINT32_MAX || !W25Q_Read(base + sizeof(slot), &meta, sizeof(meta))) return UINT16_MAX;
    uint32_t day = (((date / 10000u) - 2000u) << 9) | ((date / 100u % 100u) << 5) | (date % 100u);
    day -= meta.first;
    uint32_t index = TERM_KEYS_OFFSET + 4u * slot.count;
    uint32_t graphics = index + 2u * meta.span;
    uint16_t entry;
    if (day >= meta.span || graphics > W25Q_TERM_SLOT ||
        !W25Q_Read(base + index + 2u * day, &entry, sizeof(entry))) return UINT16_MAX;
    unsigned count = entry & 15u, first = entry >> 4;
    if (!count || first + count > meta.frames) return UINT16_MAX;

    uint32_t end = graphics + DAY_FRAME_BYTES * meta.frames;
    if (slot.magic == PACKED_TERM_MAGIC) {
        struct { uint16_t heads, bodies; uint32_t size; } table;
        if (graphics > W25Q_TERM_SLOT - sizeof(table) ||
            !W25Q_Read(base + graphics, &table, sizeof(table)) || table.size > W25Q_TERM_SLOT) return UINT16_MAX;
        end = graphics + sizeof(table) + (table.heads ? 4u * meta.frames : 0u) +
              4u * (table.heads + table.bodies + 1u) + table.size;
    }
    if (end > W25Q_TERM_SLOT || meta.archive > W25Q_TERM_SLOT - end) return UINT16_MAX;
    end += meta.archive;
    uint32_t tag;
    uint16_t minutes[15];
    if (end + 8u + 2u * meta.frames > W25Q_TERM_SLOT ||
        !W25Q_Read(base + end, &tag, sizeof(tag)) || tag != 0x314e4c43u || /* CLN1 */
        !W25Q_Read(base + end + 8u + 2u * first, minutes, (uint16_t)(2u * count))) return UINT16_MAX;
    for (unsigned i = 0; i < count; ++i) {
        if (minutes[i] >= minute && minutes[i] < 1440u) {
            *page = (uint8_t)i;
            return (uint16_t)(minutes[i] - minute);
        }
    }
    return UINT16_MAX;
}
