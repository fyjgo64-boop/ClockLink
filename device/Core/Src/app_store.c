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
#define DAY_FRAME_BYTES 1024u
#define TERM_KEYS_OFFSET 24u

/* The header format is shared by reminder keys and display bitmaps. */
static uint32_t active_slot(uint32_t base, uint32_t step, uint32_t magic,
                            uint16_t capacity, SlotHeader *active)
{
    uint32_t chosen = 0u;
    for (uint32_t addr = base; addr <= base + step; addr += step) {
        SlotHeader slot;
        if (!W25Q_Read(addr, &slot, sizeof(slot))) return UINT32_MAX;
        if (slot.magic == magic && slot.count <= capacity &&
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

static uint32_t term_frame(uint32_t base, uint16_t key_count, uint32_t date, uint32_t page)
{
    uint16_t meta[3]; /* First date key, date-index length, OLED frame count. */
    uint16_t entry = 0u;
    if (!W25Q_Read(base + sizeof(SlotHeader), meta, sizeof(meta))) return UINT32_MAX;
    uint32_t index = TERM_KEYS_OFFSET + 4u * key_count;
    uint32_t frames = index + 2u * meta[1];
    if (!meta[2] || frames + DAY_FRAME_BYTES * meta[2] > W25Q_TERM_SLOT) {
        s_day_pages = 0u;
        return 0u;
    }
    uint32_t day = (((date / 10000u) - 2000u) << 9) | ((date / 100u % 100u) << 5) | (date % 100u);
    day -= meta[0];
    if (day < meta[1] && !W25Q_Read(base + index + 2u * day, &entry, sizeof(entry))) return UINT32_MAX;
    unsigned first = entry >> 4, count = entry & 15u;
    if (!count || first + count > meta[2]) {
        s_day_pages = 1u;
        return base + frames; /* Common empty-day frame. */
    }
    s_day_pages = (uint8_t)count;
    return base + frames + DAY_FRAME_BYTES * (first + page % count);
}

uint32_t AppStore_DayFrame(uint32_t date, uint32_t page)
{
    SlotHeader active;
    uint32_t base = term_slot(&active);
    if (base) return base == UINT32_MAX ? base : term_frame(base, active.count, date, page);
    base = active_slot(W25Q_DAY_BASE, W25Q_DAY_SLOT, DAY_MAGIC,
                       (W25Q_DAY_SLOT - sizeof(active) - 4u) / DAY_FRAME_BYTES, &active);
    uint32_t stored_date = 0u;
    if (base == UINT32_MAX || (base && !W25Q_Read(base + sizeof(active), &stored_date, 4u)))
        return UINT32_MAX;
    s_day_pages = base && stored_date == date ? (uint8_t)active.count : 0u;
    if (!s_day_pages) return 0u;
    return base + sizeof(active) + 4u + (page % active.count) * DAY_FRAME_BYTES;
}

uint8_t AppStore_DayPages(void) { return s_day_pages; }
