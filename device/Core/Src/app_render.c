/* ClockLink OLED faces. A shared time layer moves independently of page content. */
#include "app_render.h"
#include "app_weather.h"
#include "clocklink_art.h"
#include "clock_assets.h"
#define CLOCKLINK_CN_GLYPHS
#include "clocklink_cn.h"
#include "clocklink_pc_digits.h"
#include "oled.h"

#include <stdio.h>
#include <string.h>

enum {
    UI_CLASSIC, UI_WEATHER, UI_ALARMS, UI_SET_HOUR, UI_SET_MINUTE, UI_SET_SECOND,
    UI_SET_ALARM_HOUR, UI_SET_ALARM_MINUTE, UI_RINGING, UI_WEATHER_NOW, UI_MODULES, UI_QUARTZ, UI_TODAY
};
enum { WHEEL_STEP = 256, WHEEL_BLANK = 60, EDIT_WHEEL_TOP = 22, EDIT_WHEEL_HEIGHT = 25,
       EDIT_WHEEL_RIM = 5, EDIT_ALARM_PITCH = 20, EDIT_ALARM_CELL_WIDTH = 17, EDIT_BLUR_MS = 140 };
enum { CARD_TOP = 17, CARD_HEIGHT = 43, CARD_BOTTOM = CARD_TOP + CARD_HEIGHT, CARD_SLIDE_MS = 196 };
enum { FORECAST_CYCLE = CARD_HEIGHT * APP_STORE_DAYS };
enum { IDLE_SCROLL_PERIOD_MS = 5000u, HEADER_SWAP_MS = 12000u };
enum { CLASSIC_HEADER_Y = 3, CLASSIC_FOOTER_Y = 52, CLASSIC_ORBIT_TRAVEL = 118, CLASSIC_ORBIT_LEG_MS = 200 };
enum { ALARM_FILL_ROWS = CARD_HEIGHT - 4, ALARM_WIPE_MS = 320, ALARM_WIPE_RETURN_MS = 2800 };
/* 今日课表的两条分割线由固件画（位图里已留空），位置必须与 clocklink_qt/timetable.py 一致。 */
enum { DAY_RULE_TOP = 16, DAY_RULE_BOTTOM = 44 };

#if APP_WEATHER_KIND_MAX != ART_ICON_COUNT
#error Weather glyph IDs must match the icon atlas
#endif

static const RenderRect poses[] = {
    {4, 18, 120, 29}, {55, 2, 70, 14}, {3, 2, 70, 14},
    {55, 2, 70, 14}, {54, 2, 70, 14}, {54, 2, 70, 14}, {55, 2, 70, 14},
    {54, 2, 70, 14}, {55, 2, 70, 14}, {55, 2, 70, 14},
    {4, 1, 120, 29}, {64, 4, 62, 14}, {55, 2, 70, 14}
};

typedef struct {
    uint32_t started_at;
    int16_t shown, from, to;
    uint16_t duration;
    uint8_t goal;
} DigitWheel;

typedef struct {
    RenderRect pose, from;
    uint32_t entered_at, last_second, still_at;
    uint8_t initialized, page, moving, rolling, clock_valid, help, font, blur, horizontal, course_ring, swapped, header_move;
    DigitWheel digits[6];
    int8_t direction;
    uint16_t idle;
} RenderMotion;

static RenderMotion motion;
static struct {
    DigitWheel wheels[3];
    uint8_t count;
} editor;
static struct {
    uint32_t started;
    int16_t shown, from, to;
    uint8_t page, index;
} cards;
static const ClockAtlas *frame_atlas;
static const ClockFont *frame_font;
static uint8_t frame_cjk;
static uint8_t frame_pc;
static uint8_t frame_english;
static uint8_t rule_phase;
static uint8_t shown_body[OLED_PAGES][OLED_W];
static uint8_t day_body[OLED_PAGES][OLED_W];
static uint32_t day_date, day_address, day_started, day_base;
static uint32_t day_next_check;
static uint16_t day_remaining;
static uint8_t day_next_page;
static uint8_t day_manual_page = 0xffu;

static uint8_t prepare_day(const AppClock_t *clock, uint32_t now, uint8_t interval,
                           uint8_t manual, uint8_t page)
{
    /* Confirmed local settings also drive the displayed calendar. Course
       alarms use the real RTC in AppLocal_Task. */
    uint32_t date = clock->rtc_ok || clock->manual ?
        (uint32_t)clock->year * 10000u + clock->month * 100u + clock->day : 0u;
    if (!motion.initialized || motion.page != UI_TODAY || day_date != date) {
        day_started = now;
        day_base = 0u;
        day_manual_page = 0xffu;
        day_address = 0u;
        day_date = date;
        day_next_check = now - 1000u;
        day_remaining = UINT16_MAX;
    }
    if (date && now - day_next_check >= 1000u) {
        day_next_check = now;
        day_remaining = AppStore_NextCourse(date, (uint16_t)(clock->hour * 60u + clock->minute), &day_next_page);
    }
    uint32_t period = interval ? (uint32_t)interval * 1000u : 6000u;
    uint32_t index;
    if (manual) {
        /* K3/K4 手动选页：先停在这一页，自动翻页暂停。 */
        day_manual_page = page;
        index = page;
    } else {
        if (day_manual_page != 0xffu) {
            /* 手动刚结束：从手动那页接着往后翻，不跳回第一页。 */
            day_base = day_manual_page;
            day_started = now;
            day_manual_page = 0xffu;
        }
        index = day_remaining != UINT16_MAX ? day_next_page : day_base + (now - day_started) / period;
    }
    uint32_t next = date && AppStore_Available() ? AppStore_DayFrame(date, index) : 0u;
    if (next == UINT32_MAX || next == day_address) return 0u;
    if (next) {
        uint8_t *buffer = (uint8_t *)OLED_Framebuffer();
        if (!AppStore_ReadDayFrame(next, buffer)) return 0u;
        memcpy(day_body, buffer, sizeof(day_body));
        if (!day_address) day_started = now;
    }
    day_address = next;
    return 1u;
}

static const char *word(unsigned id)
{
    return clocklink_text + clocklink_text_offsets[frame_english][id];
}

static uint8_t time_valid(const AppClock_t *clock)
{
    return (uint8_t)((clock->rtc_ok || clock->manual) && clock->hour < 24u &&
                     clock->minute < 60u && clock->second < 60u);
}

static uint8_t hour_for(uint8_t hour, uint8_t format)
{
    if (format != 12u) return hour;
    hour %= 12u;
    return hour == 0u ? 12u : hour;
}

static unsigned text_width(const char *text)
{
    unsigned width = 0u;
    while (*text) {
        uint8_t ch = (uint8_t)*text++;
        width += ch < 128u ? 6u : CLOCK_CN_SIDE + ((uint8_t)*text >= 128u);
    }
    return width;
}

static unsigned han_column(const uint8_t *pages, unsigned col)
{
    unsigned upper = pages[CLOCK_CN_SIDE + col / 2u] >> (4u * (col & 1u));
    return pages[col] | ((upper & 15u) << 8);
}

static const uint8_t *label_glyph(unsigned ch)
{
    unsigned index = (ch >= 32u && ch < 127u ? ch : '?') - 32u;
    if (frame_pc < 2u) {
        const char *match = strchr(clocklink_pc_label_chars, (int)(index + 32u));
        if (match) return clocklink_pc_labels[frame_pc][match - clocklink_pc_label_chars];
    }
    return frame_atlas ? frame_atlas->labels[index] : clocklink_six[index];
}

static int center_run(const char **next)
{
    uint8_t han = (uint8_t)((uint8_t)**next >= 128u);
    unsigned ink = 0u;
    do {
        unsigned ch = (uint8_t)*(*next)++;
        if (han) {
            const uint8_t *glyph = clocklink_cn[frame_cjk][ch - 128u];
            for (unsigned col = 0; col < CLOCK_CN_SIDE; ++col) ink |= han_column(glyph, col);
        } else {
            const uint8_t *glyph = label_glyph(ch);
            for (unsigned col = 0; col < 6u; ++col) ink |= (unsigned)glyph[col] << ((CLOCK_CN_SIDE - 8u) / 2u);
        }
    } while (**next && ((uint8_t)**next >= 128u) == han);
    if (!ink) return 0;
    int top = 0, bottom = CLOCK_CN_SIDE - 1u;
    while (!(ink & (1u << top))) ++top;
    while (!(ink & (1u << bottom))) --bottom;
    return (((int)CLOCK_CN_SIDE - 1) - top - bottom) >> 1;
}

static void draw_text_row(int x, unsigned y, const char *text, uint8_t color, uint8_t center)
{
    const char *next = text;
    int draw_y = (int)y;
    while (*text) {
        if (center && text == next) draw_y = (int)y + center_run(&next);
        uint8_t ch = (uint8_t)*text++;
        unsigned width = ch < 128u ? 6u : CLOCK_CN_SIDE;
        if (x >= (int)OLED_W) break;
        if (ch >= 128u) {
            const uint8_t *pages = clocklink_cn[frame_cjk][ch - 128u];
            for (unsigned col = 0; col < CLOCK_CN_SIDE; ++col) {
                unsigned bits = han_column(pages, col);
                for (unsigned row = 0; bits; ++row, bits >>= 1)
                    if (bits & 1u) OLED_SetPixel(x + col, draw_y + row, color);
            }
        } else {
            const uint8_t *glyph = label_glyph(ch);
            for (uint8_t col = 0; col < 6u; ++col)
                for (uint8_t row = 0; row < 8u; ++row)
                    if (glyph[col] & (1u << row))
                        OLED_SetPixel(x + col, draw_y + (CLOCK_CN_SIDE - 8u) / 2u + row, color);
        }
        x += width + (ch >= 128u && (uint8_t)*text >= 128u);
    }
}

static void draw_text(int x, unsigned y, const char *text, uint8_t color)
{
    draw_text_row(x, y, text, color, 0u);
}

static void right_text(uint8_t right, uint8_t y, const char *text)
{
    unsigned width = text_width(text);
    if (width <= right) draw_text(right - width, y, text, OLED_WHITE);
}

static void centered_text(unsigned middle, unsigned y, const char *text)
{
    draw_text_row((int)middle - (int)(text_width(text) / 2u), y, text, OLED_WHITE, 1u);
}

/* ------------------------------------------------------------------ */
/* 防烧屏：分割线扫动                                                    */
/* ------------------------------------------------------------------ */
/*
 * 防烧屏打开时，每条水平分割线走同一个循环：
 *   从左端快速长到右端（600 ms）→ 停 5 秒 → 从右端缩回左端（600 ms）→ 重复。
 * 关闭时线条保持不动，整块画面完全静止（不再有滚动、闪烁和扫动）。
 */
enum {
    BURN_GROW_MS = 600u,
    BURN_HOLD_MS = 5000u,
    BURN_SHRINK_MS = 600u,
    BURN_CYCLE_MS = BURN_GROW_MS + BURN_HOLD_MS + BURN_SHRINK_MS
};

static uint8_t burn_on;       /* 本帧是否启用防烧屏 */

/* 旧的 8 秒闪烁相位已由扫动取代：装饰元素固定停在“可见”相位，不再闪。 */
static uint8_t rule_visible(unsigned y)
{
    (void)y;
    return 1u;
}

/*
 * 分割线扫动（防烧屏开着时）：
 *   0..600 ms  左端固定，右端向右长满；
 *   600..5600  停 5 秒；
 *   5600..6200 右端固定，左端向右收掉（和伸展方向相反的收法）。
 */
static void separator(unsigned x, unsigned y, unsigned width)
{
    unsigned start = x;
    unsigned len = width;
    if (burn_on) {
        uint32_t t = HAL_GetTick() % BURN_CYCLE_MS;
        if (t < BURN_GROW_MS) {
            len = (unsigned)((uint32_t)width * t / BURN_GROW_MS);
            start = x;
        } else if (t >= BURN_GROW_MS + BURN_HOLD_MS) {
            t -= BURN_GROW_MS + BURN_HOLD_MS;
            len = (unsigned)((uint32_t)width * (BURN_SHRINK_MS - t) / BURN_SHRINK_MS);
            start = x + width - len;
        }
        if (len == 0u) return;
    }
    OLED_HLine(start, y, len, OLED_WHITE);
}

static void title(const char *text)
{
    if (motion.swapped) right_text(125u, 3u, text);
    else draw_text(4u, 3u, text, OLED_WHITE);
    separator(3u, 16u, 122u);
}

static void pair_text(char text[6], unsigned a, char separator, unsigned b)
{
    text[0] = (char)('0' + a / 10u);
    text[1] = (char)('0' + a % 10u);
    text[2] = separator;
    text[3] = (char)('0' + b / 10u);
    text[4] = (char)('0' + b % 10u);
    text[5] = '\0';
}

static void indoor_text(char text[24], const AppClock_t *clock)
{
    if (clock->temp_valid) {
        int value = clock->temp_x10;
        unsigned magnitude = (unsigned)(value < 0 ? -value : value);
        (void)snprintf(text, 24u, "%s%s%u.%u%s", word(CL_TEXT_INDOOR), value < 0 ? "-" : "",
                       magnitude / 10u, magnitude % 10u, word(CL_TEXT_CELSIUS));
    } else (void)snprintf(text, 24u, "%s--.-%s", word(CL_TEXT_INDOOR), word(CL_TEXT_CELSIUS));
}

static const uint8_t weekdays[] = {
    CL_TEXT_SUNDAY, CL_TEXT_MONDAY, CL_TEXT_TUESDAY, CL_TEXT_WEDNESDAY,
    CL_TEXT_THURSDAY, CL_TEXT_FRIDAY, CL_TEXT_SATURDAY
};

static void render_classic(const AppClock_t *clock, const LocalView *view)
{
    char text[24];
    /* The two text bands use opposite ends of the same orbit. */
    uint8_t modules = (uint8_t)(motion.page == UI_MODULES);
    int shift = modules ? 0 : motion.idle & 127u;
    if (!(motion.idle & 128u)) shift = -shift;
    unsigned date_y = modules ? 34u : CLASSIC_HEADER_Y + (motion.idle >> 8);
    unsigned info_y = modules ? 50u : CLASSIC_FOOTER_Y + CLASSIC_HEADER_Y - date_y;
    if (time_valid(clock)) {
        (void)snprintf(text, sizeof(text), "%04u.%02u.%02u", (unsigned)clock->year,
                       (unsigned)clock->month, (unsigned)clock->day);
        const char *weekday = clock->week < 7u ? word(weekdays[clock->week]) : "---";
        const char *format = word(view->format == 12u ? (clock->hour >= 12u ? CL_TEXT_PM : CL_TEXT_AM) : CL_TEXT_H24);
        if (modules) {
            centered_text(34u, date_y, text);
            centered_text(82u, date_y, weekday);
            centered_text(113u, date_y, format);
        } else {
            draw_text_row(4 + shift, date_y, text, OLED_WHITE, 1u);
            draw_text_row(72 + shift, date_y, weekday, OLED_WHITE, 1u);
            draw_text_row(124 + shift - (int)text_width(format), date_y, format, OLED_WHITE, 1u);
        }
    } else {
        if (modules) centered_text(64u, date_y, word(CL_TEXT_SYNC_FIRST));
        else draw_text(4 + shift, date_y, word(CL_TEXT_SYNC_FIRST), OLED_WHITE);
    }
    separator(3u, modules ? 31u : 16u, 122u);
    separator(3u, modules ? 47u : 49u, 122u);
    if (modules && rule_phase == 2u) OLED_VLine(69u, 49u, 13u, OLED_WHITE);

    indoor_text(text, clock);
    if (modules) centered_text(34u, info_y, text);
    else draw_text_row(2 - shift, info_y, text, OLED_WHITE, 1u);
    const char *alarm = frame_english ? "AL " : word(CL_TEXT_ALARM);
    if (view->alarm.enabled)
        (void)snprintf(text, sizeof(text), "%s%02u:%02u", alarm,
                       (unsigned)view->alarm.hour, (unsigned)view->alarm.minute);
    else (void)snprintf(text, sizeof(text), "%s%s", alarm, word(CL_TEXT_OFF));
    if (modules) centered_text(99u, info_y, text);
    else draw_text_row(126 - shift - (int)text_width(text), info_y, text, OLED_WHITE, 1u);
}

static int quartz_sample(unsigned tick)
{
    static const uint8_t quarter[] = {0, 7, 13, 20, 26, 32, 38, 43, 48, 52, 55, 58, 61, 63, 64, 64};
    int sign = tick % 60u < 30u ? 1 : -1;
    tick %= 30u;
    return sign * quarter[tick <= 15u ? tick : 30u - tick];
}

/* Phase uses 16 steps per second mark, in fixed point. */
static int quartz_sine(unsigned phase)
{
    unsigned tick = phase >> 4;
    int a = quartz_sample(tick);
    return a * 16 + (quartz_sample(tick + 1u) - a) * (int)(phase & 15u);
}

static void quartz_ray(unsigned phase, int inner, int outer, uint8_t thick)
{
    int x = quartz_sine(phase), y = -quartz_sine(phase + 240u);
    int x0 = 31 + ((x * inner + 512) >> 10), x1 = 31 + ((x * outer + 512) >> 10);
    int y0 = 31 + ((y * inner + 512) >> 10), y1 = 31 + ((y * outer + 512) >> 10);
    OLED_Line(x0, y0, x1, y1, OLED_WHITE);
    if (thick) {
        unsigned sideways = (uint8_t)(y * y > x * x);
        OLED_Line(x0 + sideways, y0 + 1u - sideways, x1 + sideways, y1 + 1u - sideways, OLED_WHITE);
    }
}

static void render_quartz(const AppClock_t *clock)
{
    for (unsigned tick = 0; tick < 12u; ++tick) {
        quartz_ray(tick * 80u, tick % 3u ? 26 : 24, 29, 0u);
    }
    if (time_valid(clock)) {
        quartz_ray((clock->hour % 12u) * 80u + clock->minute * 4u / 3u, 0, 15, 1u);
        quartz_ray(clock->minute * 16u + clock->second * 4u / 15u, 0, 22, 1u);
        quartz_ray(clock->second * 16u, -5, 26, 0u);
        OLED_FillRect(30u, 30u, 3u, 3u, OLED_WHITE);
    }
    separator(65u, 20u, 61u);
    char text[24] = "--/--";
    if (time_valid(clock)) pair_text(text, clock->month, '/', clock->day);
    centered_text(95u, 26u, text);
    indoor_text(text, clock);
    centered_text(95u, 45u, text + strlen(word(CL_TEXT_INDOOR)));
}

static const ClockPcSize *pc_size(unsigned width, unsigned height)
{
    if (frame_pc >= 2u) return NULL;
    for (unsigned i = 0; i < sizeof(clocklink_pc_sizes) / sizeof(clocklink_pc_sizes[0]); ++i) {
        const ClockPcSize *size = &clocklink_pc_sizes[i];
        if (size->width == width && size->height == height) return size;
    }
    return NULL;
}

static uint16_t pc_read_mask(const uint8_t **data, unsigned width)
{
    uint16_t mask = *(*data)++;
    if (width > 8u) mask |= (uint16_t)*(*data)++ << 8;
    return mask;
}

static void pc_decode(const ClockPcSize *size, unsigned glyph_index, uint16_t rows[29])
{
    const uint8_t *data = clocklink_pc_rows + size->offsets[frame_pc][glyph_index];
    uint16_t mask = 0u;
    unsigned y = 0;
    while (y < size->height) {
        uint8_t code = *data++;
        unsigned count = 1u;
        if (code == CLOCK_PC_LITERAL) mask = pc_read_mask(&data, size->width);
        else if (code >= CLOCK_PC_REPEAT) count = code - CLOCK_PC_REPEAT + 1u;
        else mask = clocklink_pc_masks[code];
        while (count--) rows[y++] = mask;
    }
}

static void pc_paint(unsigned x, unsigned y, unsigned width, unsigned height, const uint16_t rows[29],
                     unsigned shift)
{
    for (unsigned row = 0; row < height; ++row) {
        uint16_t mask = rows[row] >> shift;
        for (unsigned col = 0; col < width; ++col)
            if (mask & (1u << col)) OLED_SetPixel(x + col, y + row, OLED_WHITE);
    }
}

/* Each level adds pixels from a 2x2 or 3x3 dot without changing its original outline. */
static const uint16_t colon_masks[2][RENDER_COLON_FULL + 1u] = {
    {0x000u, 0x001u, 0x011u, 0x013u, 0x01bu},
    {0x000u, 0x010u, 0x092u, 0x0bau, 0x1ffu}
};

static uint8_t pc_colon(unsigned center, unsigned top, unsigned width, unsigned height, uint8_t level)
{
    const ClockPcSize *size = pc_size(width, height);
    if (!size) return 0u;
    uint16_t rows[29];
    uint16_t span = 0;
    pc_decode(size, 11u, rows);
    for (unsigned y = 0; y < size->height; ++y) span |= rows[y];
    if (span) {
        unsigned shift = 0;
        while (!(span & 1u)) {
            span >>= 1;
            ++shift;
        }
        unsigned ink = 0;
        for (; span; span >>= 1) ++ink;
        if (level < RENDER_COLON_FULL) {
            uint16_t mask = colon_masks[ink > 2u][level];
            unsigned row = 0;
            for (unsigned y = 0; y < height; ++y) {
                if (!rows[y]) row = 0;
                else rows[y] &= (uint16_t)(((mask >> (3u * row++)) & 7u) << shift);
            }
        }
        pc_paint(center - ink / 2u, top, ink, height, rows, shift);
    }
    return 1u;
}

static void glyph(uint8_t x, uint8_t y, uint8_t w, uint8_t h, uint8_t digit)
{
    uint8_t index = digit < 10u ? digit : 10u;
    const ClockPcSize *size = pc_size(w, h);
    if (size) {
        uint16_t pixels[29];
        pc_decode(size, index, pixels);
        pc_paint(x, y, w, h, pixels, 0);
        return;
    }
    const uint16_t *rows = frame_font->digits[index];
    for (uint8_t row = 0u; row < h; ++row) {
        uint16_t bits = rows[((2u * row + 1u) * ART_TILE_H) / (2u * h)];
        for (uint8_t col = 0u; col < w; ++col) {
            unsigned source = ((2u * col + 1u) * ART_DIGIT_W) / (2u * w);
            if (bits & (1u << source)) OLED_SetPixel(x + col, y + row, OLED_WHITE);
        }
    }
}

static void draw_value(uint8_t x, uint8_t y, const char *digits, uint8_t w, uint8_t h)
{
    while (*digits) {
        char ch = *digits++;
        if (ch == ':') {
            if (!pc_colon(x + 3u, y, w, h, RENDER_COLON_FULL)) {
                OLED_FillRect(x + 2u, y + h / 3u, 2u, 2u, OLED_WHITE);
                OLED_FillRect(x + 2u, y + (uint8_t)(2u * h / 3u), 2u, 2u, OLED_WHITE);
            }
            x = (uint8_t)(x + 9u);
        } else {
            glyph(x, y, w, h, ch >= '0' && ch <= '9' ? (uint8_t)(ch - '0') : 10u);
            x = (uint8_t)(x + w + 2u);
        }
    }
}

static uint16_t eased(uint32_t age, uint16_t duration)
{
    if (age >= duration) return 256u;
    uint32_t t = age * 256u / duration;
    return (uint16_t)((t * t * (768u - 2u * t) + 32768u) >> 16);
}

static int16_t lerp(int16_t a, int16_t b, uint16_t t)
{
    return (int16_t)((a * (256 - t) + b * t + 128) >> 8);
}

uint8_t Render_ColonLevel(const LocalView *view, uint32_t now)
{
    if (view->face != APP_FACE_CLASSIC || view->dial || view->mode != LOCAL_MODE_NORMAL || view->help)
        return RENDER_COLON_FULL;
    uint32_t t = now % 500u;
    if (t > 250u) t = 500u - t;
    return (uint8_t)(RENDER_COLON_FULL - ((eased(t, 250u) * RENDER_COLON_FULL + 128u) >> 8));
}

static int wheel_wrap(int angle, int period)
{
    if (angle < 0) return angle + period;
    if (angle >= period) return angle - period;
    return angle;
}

static void position_wheel(DigitWheel *wheel, uint8_t value, uint32_t now, int direction, int limit, uint8_t reset)
{
    if (reset || value == WHEEL_BLANK || wheel->goal == WHEEL_BLANK) {
        wheel->goal = value;
        wheel->shown = (int16_t)(value * WHEEL_STEP);
        wheel->duration = 0u;
        return;
    }
    int period = limit * WHEEL_STEP;
    if (value != wheel->goal) {
        /* Retarget from the last displayed angle so rapid key presses do not jump. */
        int distance = value * WHEEL_STEP - wheel->shown;
        if (direction > 0) distance = wheel_wrap(distance, period);
        else if (direction < 0) distance = -wheel_wrap(-distance, period);
        else if (distance > period / 2) distance -= period;
        else if (distance < -period / 2) distance += period;
        unsigned magnitude = (unsigned)(distance < 0 ? -distance : distance);
        unsigned steps = (magnitude + WHEEL_STEP - 1u) / WHEEL_STEP;
        wheel->goal = value;
        wheel->from = wheel->shown;
        wheel->to = (int16_t)(wheel->from + distance);
        wheel->started_at = now;
        wheel->duration = steps ? (uint16_t)(160u + 43u * steps) : 0u;
    }
    if (wheel->duration) {
        uint16_t t = eased(now - wheel->started_at, wheel->duration);
        wheel->shown = (int16_t)wheel_wrap(wheel->from + (wheel->to - wheel->from) * (int)t / 256, period);
        if (t == 256u) wheel->duration = 0u;
        else motion.rolling = 1u;
    }
}

static int wheel_font_width(int height)
{
    /* Fit the same digit proportions at the compact, full and in-between sizes. */
    return (height * 4 + 3) / 7;
}

static void draw_wheel(uint8_t x, uint8_t y, int width, int height, int font_width,
                       const DigitWheel *wheel, int limit, uint8_t tens, int rim)
{
    if (wheel->goal == WHEEL_BLANK) {
        glyph(x + (uint8_t)((width - font_width) / 2), y, (uint8_t)font_width, (uint8_t)height, WHEEL_BLANK);
        return;
    }
    const ClockPcSize *size = pc_size((unsigned)font_width, (unsigned)height);
    uint16_t native_rows[29];
    unsigned value = (unsigned)wheel->shown / WHEEL_STEP;
    uint8_t aligned = (uint8_t)(size && wheel->shown % WHEEL_STEP == 0);
    if (aligned) {
        glyph(x + (uint8_t)((width - font_width) / 2), y, (uint8_t)font_width, (uint8_t)height,
              (uint8_t)(tens ? value / 10u : value % 10u));
        if (!rim) return;
    }
    int last_digit = -1;
    unsigned tile_h = size ? size->height : ART_TILE_H;
    unsigned tile_w = size ? size->width : ART_DIGIT_W;
    const uint8_t (*edit_texture)[2] = clocklink_edit_texture + (limit == 60 ? ART_EDIT_TEXTURE_SAMPLES : 0u);

    for (int row = -rim; row < height + rim; ++row) {
        uint8_t outer = (uint8_t)((unsigned)row >= (unsigned)height);
        if (aligned && !outer) continue;
        /* Screen pixel center -> cylinder angle and perspective scale. */
        int v = 2 * row + 1 - height;
        unsigned magnitude = (unsigned)(v < 0 ? -v : v);
        int angle, loss;
        if (limit == 10) {
            int q = (magnitude * 256u + (unsigned)height / 2u) / (unsigned)height;
            const uint8_t (*p)[2] = clocklink_drum_aperture + (q >> 3);
            int fraction = q & 7;
            angle = (p[0][0] * (8 - fraction) + p[1][0] * fraction + 4) >> 3;
            loss = (p[0][1] * (8 - fraction) + p[1][1] * fraction + 4) >> 3;
        } else {
            unsigned ray = clocklink_edit_aperture[limit == 60][magnitude / 2u];
            angle = ray & 511u;
            loss = ray >> 9;
        }
        int sample = wheel_wrap(wheel->shown + (v < 0 ? -angle : angle) + WHEEL_STEP / 2, limit * WHEEL_STEP);
        unsigned label = (unsigned)sample >> 8;
        uint8_t digit = (uint8_t)(tens ? label / 10u : label % 10u);
        int band = (sample & 255) - WHEEL_STEP / 2;
        int distance = band < 0 ? -band : band;
        int texture_y, texture_loss;
        if (limit == 10) {
            if (distance >= ART_DRUM_GLYPH_EDGE) continue;
            texture_y = clocklink_drum_texture[distance][0];
            texture_loss = clocklink_drum_texture[distance][1];
        } else {
            const uint8_t (*p)[2] = edit_texture + (distance >> 1);
            texture_y = p[0][0];
            texture_loss = p[0][1];
            if (distance & 1) {
                texture_y = (texture_y + p[1][0] + 1) >> 1;
                texture_loss = (texture_loss + p[1][1] + 1) >> 1;
            }
        }
        unsigned sy = (unsigned)(256 + (band < 0 ? -texture_y : texture_y)) * tile_h >> 9;
        if (size && digit != last_digit) {
            pc_decode(size, digit, native_rows);
            last_digit = digit;
        }
        uint16_t bits = size ? native_rows[sy] : frame_font->digits[digit][sy];
        if (!bits) continue;
        int face_scale = 256 - texture_loss;
        int span = (font_width * (256 - loss) + face_scale / 2) / face_scale;
        int start = (width - span) / 2;
        int end = start + span < width ? start + span : width;
        for (int col = start < 0 ? 0 : start; col < end; ++col) {
            unsigned offset = (unsigned)(col - start) * tile_w;
            unsigned mask;
            if (outer) {
                /* Cover the source footprint at the narrow rims so thin strokes survive. */
                unsigned first = offset / (unsigned)span;
                unsigned stop = (offset + tile_w + (unsigned)span - 1u) / (unsigned)span;
                mask = (1u << stop) - (1u << first);
            } else mask = 1u << ((2u * offset + tile_w) / (unsigned)(2 * span));
            if (bits & mask) OLED_SetPixel(x + (uint8_t)col, (uint8_t)(y + row), OLED_WHITE);
        }
    }
}

static void weather_icon(unsigned x, unsigned y, uint8_t kind)
{
    if (kind > 0u && kind <= ART_ICON_COUNT) {
        const uint8_t *rows = clocklink_weather_packed[kind - 1u];
        for (uint8_t row = 0u; row < ART_TILE_H; ++row, rows += 3) {
            unsigned ink = rows[0] | ((unsigned)rows[1] << 8) | ((unsigned)rows[2] << 16);
            for (uint8_t col = 0u; ink; ++col, ink >>= 1) {
                if (ink & 1u) OLED_SetPixel(x + col, y + row, OLED_WHITE);
            }
        }
    }
}

static void temperature_digits(uint8_t anchor, uint8_t y, int temperature, uint8_t step, uint8_t width)
{
    char text[8];
    unsigned length = (unsigned)snprintf(text, sizeof(text), "%d", temperature);
    draw_value(anchor - length * step, y, text, width, 28u);
}

static void forecast_card(const LocalView *view, unsigned index, uint8_t top, uint8_t cached)
{
    char text[12] = "--/--";
    uint32_t date = view->forecast_date;
    unsigned month = date / 100u % 100u;
    if (month >= 1u && month <= 12u) {
        unsigned day = date % 100u + index;
        unsigned days = AppClock_MonthDays((uint16_t)(date / 10000u), (uint8_t)month);
        if (day > days) {
            day -= days;
            month = month == 12u ? 1u : month + 1u;
        }
        pair_text(text, month, '/', day);
    }
    if (cached) {
        (void)snprintf(text + 5u, sizeof(text) - 5u, " %s", word(CL_TEXT_CACHED));
        draw_text((OLED_W - text_width(text)) / 2u, top, text, OLED_WHITE);
    } else {
        draw_text(49u, top + 1u, text, OLED_WHITE);
    }
    draw_text(4u, top + 1u, word(CL_TEXT_LOW), OLED_WHITE);
    right_text(124u, top + 1u, word(CL_TEXT_HIGH));
    const AppStoreDay *day = &view->forecast[index];
    weather_icon(52u, top + 10u, day->kind);
    /* Keep room for the caption when a temperature has a sign and two digits. */
    temperature_digits(26u, top + 13u, day->low_c, 8u, day->low_c < -9 ? 11u : 14u);
    temperature_digits(104u, top + 13u, day->high_c, 8u, day->high_c < -9 ? 11u : 14u);
    /* The nine weather words follow the icon IDs used by stored forecasts. */
    const char *condition = day->kind > 0u && day->kind <= ART_ICON_COUNT ?
        word(CL_TEXT_WX_KIND_1 + day->kind - 1u) : "--";
    centered_text(OLED_W / 2u, top + 31u, condition);
}

static void render_weather(const AppClock_t *clock)
{
    AppWeather_t weather;
    uint8_t known = AppWeather_Get(&weather);
    char text[24];
    title(word(CL_TEXT_WEATHER));
    if (known && weather.kind > 0u && weather.kind <= ART_ICON_COUNT) {
        weather_icon(8u, 19u, weather.kind);
    } else {
        OLED_Rect(10u, 23u, 19u, 17u, OLED_WHITE);
        draw_text(17u, 27u, "?", OLED_WHITE);
    }
    if (time_valid(clock)) {
        pair_text(text, clock->month, '/', clock->day);
        draw_text(5u, 39u, text, OLED_WHITE);
    }
    if (known) {
        temperature_digits(98u, 20u, weather.temp_c, 16u, 14u);
        draw_text(101u, 20u, word(CL_TEXT_OUTDOOR), OLED_WHITE);
        draw_text(109u, 36u, word(CL_TEXT_CELSIUS), OLED_WHITE);
    } else {
        indoor_text(text, clock);
        draw_text(51u, 30u, text, OLED_WHITE);
    }
    separator(3u, 50u, 122u);
    if (known) (void)snprintf(text, sizeof(text), "%s%u%%", word(CL_TEXT_HUMIDITY), (unsigned)weather.humidity);
    else (void)snprintf(text, sizeof(text), "%s--%%", word(CL_TEXT_HUMIDITY));
    draw_text(4u, 52u, text, OLED_WHITE);
    if (known && weather.aqi <= APP_AQI_MAX)
        (void)snprintf(text, sizeof(text), "%s%u", word(CL_TEXT_AIR), (unsigned)weather.aqi);
    else (void)snprintf(text, sizeof(text), "%s--", word(CL_TEXT_AIR));
    right_text(124u, 52u, text);
}

static void alarm_card(const LocalView *view, unsigned index, uint8_t top)
{
    char text[8] = {(char)('1' + index), '\0'};
    const LocalAlarm *alarm = &view->alarms[index];
    draw_text(8u, top + 15u, text, OLED_WHITE);
    right_text(117u, top + 15u, word(alarm->enabled ? CL_TEXT_ON : CL_TEXT_OFF));
    pair_text(text, alarm->hour, ':', alarm->minute);
    draw_value(17u, top + 9u, text, 16u, 25u);

    /* First four scanlines of the same continuous-curvature corner as the list. */
    static const uint8_t inset[] = {6u, 3u, 2u, 1u};
    uint8_t (*pixels)[OLED_W] = OLED_Framebuffer();
    unsigned remaining = ALARM_FILL_ROWS - (motion.idle >> 2);
    for (unsigned row = 0u; row < remaining; ++row) {
        unsigned y = (uint8_t)(top + 2u + row);
        if (y < CARD_TOP || y >= CARD_BOTTOM) continue;
        unsigned edge = row < CARD_HEIGHT / 2u - 2u ? row : CARD_HEIGHT - 5u - row;
        unsigned trim = edge < sizeof(inset) ? inset[edge] : 0u;
        uint8_t bit = (uint8_t)(1u << (y & 7u));
        for (unsigned x = 3u + trim; x < 121u - trim; ++x) pixels[y >> 3][x] ^= bit;
    }
}

static unsigned card_offset(uint8_t index, uint32_t now)
{
    int target = index * CARD_HEIGHT;
    if (cards.page != motion.page) {
        cards.page = motion.page;
        cards.index = index;
        cards.from = cards.shown = cards.to = (int16_t)target;
        cards.started = now - CARD_SLIDE_MS;
    } else if (cards.index != index) {
        cards.index = index;
        cards.from = cards.shown;
        if (motion.page == UI_WEATHER) {
            /* Route through the nearest copy of the next day on the loop. */
            int distance = target - cards.from;
            if (distance > FORECAST_CYCLE / 2) target -= FORECAST_CYCLE;
            else if (distance < -FORECAST_CYCLE / 2) target += FORECAST_CYCLE;
        }
        cards.to = (int16_t)target;
        cards.started = now;
    }
    uint16_t t = eased(now - cards.started, CARD_SLIDE_MS);
    if (t < 256u) motion.rolling = 1u;
    int position = lerp(cards.from, cards.to, t);
    if (position < 0) position += FORECAST_CYCLE;
    else if (position >= FORECAST_CYCLE) position -= FORECAST_CYCLE;
    cards.shown = (int16_t)position;
    return cards.shown;
}

static void render_cards(const AppClock_t *clock, const LocalView *view, uint32_t now)
{
    uint8_t alarms = (uint8_t)(motion.page == UI_ALARMS);
    uint32_t today = (uint32_t)clock->year * 10000u + clock->month * 100u + clock->day;
    uint8_t cached = (uint8_t)(!clock->rtc_ok || view->forecast_date != today);
    unsigned count = alarms ? LOCAL_ALARM_COUNT : APP_STORE_DAYS;
    unsigned selected = alarms ? view->selected : view->forecast_day;
    unsigned offset = card_offset((uint8_t)selected, now);
    if (alarms && motion.rolling) {
        motion.still_at = now;
        motion.idle = 0u;
    }
    unsigned index = offset / CARD_HEIGHT;
    int y = CARD_TOP - (int)(offset % CARD_HEIGHT);
    for (; y < CARD_BOTTOM; y += CARD_HEIGHT, ++index) {
        if (index == count) {
            if (alarms) break;
            index = 0u;
        }
        if (alarms) alarm_card(view, index, (uint8_t)y);
        else forecast_card(view, index, (uint8_t)y, cached);
    }

    uint8_t (*pixels)[OLED_W] = OLED_Framebuffer();
    memset(pixels, 0, 2u * OLED_W);
    for (unsigned x = 0; x < OLED_W; ++x) {
        pixels[2][x] &= 0xfeu;
        pixels[7][x] &= 0x0fu;
    }
    if (alarms) {
        separator(3u, 16u, 122u);
        const unsigned travel = (LOCAL_ALARM_COUNT - 1u) * CARD_HEIGHT;
        char text[] = {(char)('1' + (offset + CARD_HEIGHT / 2) / CARD_HEIGHT), '/', (char)('0' + count), '\0'};
        if (motion.swapped) {
            draw_text(3u, 3u, word(CL_TEXT_ALARM), OLED_WHITE);
            draw_text(35u, 3u, text, OLED_WHITE);
        } else {
            right_text(125u, 3u, word(CL_TEXT_ALARM));
            right_text(93u, 3u, text);
        }
        OLED_VLine(125u, 19u, 39u, OLED_WHITE);
        OLED_FillRect(124u, 19u + (offset * 31u + travel / 2u) / travel, 3u, 8u, OLED_WHITE);
    } else {
        static const char *const english[] = {
            "Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"
        };
        const char *heading = word(CL_TEXT_FORECAST);
        unsigned weekday = AppClock_Weekday(view->forecast_date);
        if (weekday < 7u) {
            weekday = (weekday + (offset + CARD_HEIGHT / 2u) / CARD_HEIGHT) % 7u;
            heading = frame_english ? english[weekday] : word(weekdays[weekday]);
        }
        separator(3u, 16u, 122u);
        if (motion.swapped) right_text(127u, 3u, heading);
        else draw_text(1u, 3u, heading, OLED_WHITE);
    }
}

static void gaussian_row(uint8_t *row, const uint8_t *page, unsigned bit, unsigned width)
{
    unsigned left = 0u, middle = (page[0] >> bit) & 1u;
    for (unsigned x = 1u; x < width; ++x) {
        unsigned right = (page[x] >> bit) & 1u;
        row[x - 1u] = (uint8_t)(left + 2u * middle + right);
        left = middle;
        middle = right;
    }
    row[width - 1u] = (uint8_t)(left + 2u * middle);
}

static void blur_window(RenderRect window, unsigned strength)
{
    /* Filter the destination wheel before the page wipe and the shared clock are composed. */
    static uint8_t rows[3][EDIT_ALARM_PITCH + EDIT_ALARM_CELL_WIDTH];
    static const uint8_t bayer[4][4] = {{0, 8, 2, 10}, {12, 4, 14, 6}, {3, 11, 1, 9}, {15, 7, 13, 5}};
    uint8_t (*frame)[OLED_W] = OLED_Framebuffer();
    uint8_t *previous = rows[0], *current = rows[1], *next = rows[2];
    unsigned bottom = window.y + window.h;
    memset(previous, 0, window.w);
    gaussian_row(current, frame[window.y >> 3] + window.x, window.y & 7u, window.w);
    for (unsigned y = window.y; y < bottom; ++y) {
        unsigned below = y + 1u;
        if (below < bottom) gaussian_row(next, frame[below >> 3] + window.x, below & 7u, window.w);
        else memset(next, 0, window.w);
        uint8_t *page = frame[y >> 3] + window.x;
        uint8_t bit = 1u << (y & 7u);
        const uint8_t *threshold = bayer[y & 3u];
        for (unsigned x = 0; x < window.w; ++x) {
            unsigned value = strength * (previous[x] + 2u * current[x] + next[x]);
            uint8_t pixel = page[x];
            if (pixel & bit) value += 16u * (4u - strength);
            page[x] = (uint8_t)(value > 4u * threshold[(window.x + x) & 3u] + 2u ? pixel | bit : pixel & ~bit);
        }
        uint8_t *saved = previous;
        previous = current;
        current = next;
        next = saved;
    }
}

static void render_edit(const LocalView *view, uint32_t now)
{
    static const uint8_t clock_columns[] = {4u, 47u, 90u};
    static const uint8_t alarm_columns[] = {21u, 69u};
    static const uint8_t prompts[] = {CL_TEXT_SET_HOUR, CL_TEXT_SET_MINUTE, CL_TEXT_SET_SECOND};
    uint8_t clock = Local_IsClockEdit(view->mode);
    uint8_t field = 1u;
    if (view->mode == LOCAL_MODE_SET_HOUR || view->mode == LOCAL_MODE_SET_ALARM_HOUR) field = 0u;
    else if (view->mode == LOCAL_MODE_SET_SECOND) field = 2u;
    if (clock) draw_text(4u, 3u, word(prompts[field]), OLED_WHITE);
    else {
        char text[16];
        (void)snprintf(text, sizeof(text), "%s %u", word(CL_TEXT_ALARM), (unsigned)(view->selected + 1u));
        draw_text(4u, 3u, text, OLED_WHITE);
    }
    const uint8_t *columns = clock ? clock_columns : alarm_columns;
    uint8_t count = clock ? 3u : 2u;
    uint8_t pitch = clock ? 18u : EDIT_ALARM_PITCH;
    uint8_t cell_width = clock ? 16u : EDIT_ALARM_CELL_WIDTH;
    uint8_t field_width = pitch + cell_width;
    const uint8_t values[] = {view->draft_hour, view->draft_minute, view->draft_second};
    for (uint8_t i = 0u; i < count; ++i) {
        int limit = i == 0u ? 24 : 60;
        int rim = i == field ? EDIT_WHEEL_RIM : 0;
        DigitWheel *wheel = &editor.wheels[i];
        position_wheel(wheel, values[i], now, 0, limit, (uint8_t)(editor.count != count));
        draw_wheel(columns[i], EDIT_WHEEL_TOP, cell_width, EDIT_WHEEL_HEIGHT, 16, wheel, limit, 1u, rim);
        draw_wheel(columns[i] + pitch, EDIT_WHEEL_TOP, cell_width, EDIT_WHEEL_HEIGHT, 16, wheel, limit, 0u, rim);
    }
    editor.count = count;
    for (uint8_t i = 1u; i < count; ++i) {
        uint8_t x = (uint8_t)((columns[i - 1u] + field_width + columns[i]) / 2u);
        if (!pc_colon(x + 1u, EDIT_WHEEL_TOP, 16u, EDIT_WHEEL_HEIGHT, RENDER_COLON_FULL)) {
            OLED_FillRect(x, 29u, 2u, 2u, OLED_WHITE);
            OLED_FillRect(x, 38u, 2u, 2u, OLED_WHITE);
        }
    }
    uint8_t saving = (uint8_t)(field == (clock ? 2u : 1u));
    draw_text(4u, 52u, "3+ 4-  1 ", OLED_WHITE);
    draw_text(58u, 52u, word(saving ? CL_TEXT_SAVE : CL_TEXT_NEXT), OLED_WHITE);
    if (motion.blur) {
        uint32_t age = now - motion.entered_at;
        if (age < EDIT_BLUR_MS) {
            RenderRect window = {columns[field], EDIT_WHEEL_TOP - EDIT_WHEEL_RIM,
                                 field_width, EDIT_WHEEL_HEIGHT + 2u * EDIT_WHEEL_RIM};
            blur_window(window, 4u - age * 4u / EDIT_BLUR_MS);
        } else motion.blur = 0u;
    }
}

static void render_ring(const AppClock_t *clock, const LocalView *view)
{
    char text[15];
    uint8_t limit = view->ring == 2u ? 8u : 60u;
    uint8_t hour = view->ring == 2u ? clock->hour : view->alarm.hour;
    uint8_t minute = view->ring == 2u ? clock->minute : view->alarm.minute;
    const char *label = view->ring == 3u ? "CLASS" : word(view->ring == 2u ? CL_TEXT_TEST_RING : CL_TEXT_ALARM);
    (void)snprintf(text, sizeof(text), "%s %02u", label,
                   (unsigned)view->remaining);
    title(text);
    if (view->ring != 2u || time_valid(clock))
        pair_text(text, hour, ':', minute);
    else (void)strcpy(text, "--:--");
    draw_value(23u, 20u, text, 16u, 25u);
    separator(3u, 48u, 122u);
    if (rule_phase == 2u)
        OLED_HLine(3u, 49u, (uint8_t)(122u * (view->remaining < limit ? view->remaining : limit) / limit), OLED_WHITE);
    draw_text(40u, 52u, "1-5 ", OLED_WHITE);
    draw_text(64u, 52u, word(CL_TEXT_STOP_RING), OLED_WHITE);
}

static void render_help(const LocalView *view)
{
    enum { HELP_CLOCK, HELP_ALARMS, HELP_FORECAST, HELP_WEATHER, HELP_HOUR, HELP_SECOND, HELP_SAVE, HELP_RING };
    static const uint8_t labels[][LOCAL_KEY_COUNT] = {
        {CL_TEXT_ADJUST, CL_TEXT_PAGE, CL_TEXT_CHINESE, CL_TEXT_ENGLISH, CL_TEXT_ALARM, CL_TEXT_RESUME},
        {CL_TEXT_SET_ALARM, CL_TEXT_PAGE, CL_TEXT_DOWN, CL_TEXT_UP, CL_TEXT_TOGGLE, CL_TEXT_RESUME},
        {CL_TEXT_ADJUST, CL_TEXT_PAGE, CL_TEXT_DOWN, CL_TEXT_UP, CL_TEXT_CURRENT, CL_TEXT_RESUME},
        {CL_TEXT_ADJUST, CL_TEXT_PAGE, CL_TEXT_NONE, CL_TEXT_NONE, CL_TEXT_FORECAST_SHORT, CL_TEXT_RESUME},
        {CL_TEXT_MINUTE, CL_TEXT_CANCEL, CL_TEXT_INCREASE, CL_TEXT_DECREASE, CL_TEXT_NONE, CL_TEXT_RESUME},
        {CL_TEXT_SET_SECOND, CL_TEXT_CANCEL, CL_TEXT_INCREASE, CL_TEXT_DECREASE, CL_TEXT_PREVIOUS, CL_TEXT_RESUME},
        {CL_TEXT_SAVE, CL_TEXT_CANCEL, CL_TEXT_INCREASE, CL_TEXT_DECREASE, CL_TEXT_PREVIOUS, CL_TEXT_RESUME},
        {CL_TEXT_STOP_RING, CL_TEXT_STOP_RING, CL_TEXT_STOP_RING, CL_TEXT_STOP_RING, CL_TEXT_STOP_RING, CL_TEXT_RESUME},
    };
    uint8_t layout;
    switch (view->mode) {
    case LOCAL_MODE_RINGING: layout = HELP_RING; break;
    case LOCAL_MODE_SET_HOUR:
    case LOCAL_MODE_SET_ALARM_HOUR: layout = HELP_HOUR; break;
    case LOCAL_MODE_SET_MINUTE: layout = HELP_SECOND; break;
    case LOCAL_MODE_SET_SECOND:
    case LOCAL_MODE_SET_ALARM_MINUTE: layout = HELP_SAVE; break;
    default:
        layout = HELP_CLOCK;
        if (view->face == APP_FACE_ALARM) layout = HELP_ALARMS;
        else if (view->face == APP_FACE_WEATHER)
            layout = view->forecast_valid && view->forecast_day < APP_STORE_DAYS ? HELP_FORECAST : HELP_WEATHER;
        break;
    }

    OLED_Clear();
    draw_text(4u, 3u, "KEYS", OLED_WHITE);
    if (rule_phase == 1u) OLED_VLine(63u, 18u, 44u, OLED_WHITE);
    separator(4u, 16u, 120u);
    separator(4u, 33u, 120u);
    separator(4u, 48u, 120u);
    for (uint8_t key = 0u; key < LOCAL_KEY_COUNT; ++key) {
        uint8_t x = (uint8_t)(7u + 64u * (key % 2u));
        uint8_t y = (uint8_t)(17u + 15u * (key / 2u));
        char number[2] = {(char)('1' + key), '\0'};
        OLED_FillRect(x, y + 2u, 14u, 12u, OLED_WHITE);
        draw_text(x + 4u, y + 2u, number, OLED_BLACK);
        unsigned id = labels[layout][key];
        if (layout == HELP_WEATHER && key == LOCAL_KEY_K5 && !view->forecast_valid) id = CL_TEXT_NONE;
        if (id != CL_TEXT_NONE) {
            const char *label = word(id);
            unsigned offset = text_width(label) > 36u ? 17u : 20u;
            draw_text(x + offset, y + 2u, label, OLED_WHITE);
        } else separator(x + 24u, y + 8u, 10u);
    }
}

static void render_notice(const LocalView *view)
{
    static const uint8_t notices[] = {
        CL_TEXT_NONE, CL_TEXT_TEMP_TIME, CL_TEXT_RTC_TIME, CL_TEXT_SYNC_FIRST, CL_TEXT_NONE, CL_TEXT_SYNCING
    };
    if (view->notice <= APP_NOTICE_NONE || view->notice > APP_NOTICE_BUSY) return;
    char text[24];
    const char *hint = word(notices[view->notice]);
    if (view->notice == APP_NOTICE_AUTO) {
        if (view->auto_seconds)
            (void)snprintf(text, sizeof(text), "%s%u%s", word(CL_TEXT_AUTO), (unsigned)view->auto_seconds, word(CL_TEXT_SECONDS));
        else (void)snprintf(text, sizeof(text), "%s%s", word(CL_TEXT_AUTO), word(CL_TEXT_OFF));
        hint = text;
    }
    OLED_FillRect(0u, 51u, OLED_W, 13u, OLED_BLACK);
    separator(3u, 51u, 122u);
    draw_text((OLED_W - text_width(hint)) / 2u, 52u, hint, OLED_WHITE);
}

static uint8_t page_for(const LocalView *view)
{
    switch (view->mode) {
    case LOCAL_MODE_SET_HOUR: return UI_SET_HOUR;
    case LOCAL_MODE_SET_MINUTE: return UI_SET_MINUTE;
    case LOCAL_MODE_SET_SECOND: return UI_SET_SECOND;
    case LOCAL_MODE_SET_ALARM_HOUR: return UI_SET_ALARM_HOUR;
    case LOCAL_MODE_SET_ALARM_MINUTE: return UI_SET_ALARM_MINUTE;
    case LOCAL_MODE_RINGING: return UI_RINGING;
    default:
        if (view->face == APP_FACE_CLASSIC && view->dial) return UI_MODULES + view->dial - 1u;
        if (view->face == APP_FACE_WEATHER && (!view->forecast_valid || view->forecast_day == APP_STORE_DAYS))
            return UI_WEATHER_NOW;
        if (view->face == APP_FACE_TODAY) return UI_TODAY;
        return view->face <= APP_FACE_ALARM ? view->face : UI_CLASSIC;
    }
}

static void compose(const AppClock_t *clock, const LocalView *view, uint32_t now)
{
    switch (motion.page) {
    case UI_CLASSIC:
    case UI_MODULES: render_classic(clock, view); break;
    case UI_QUARTZ: render_quartz(clock); break;
    case UI_WEATHER:
    case UI_ALARMS: render_cards(clock, view, now); break;
    case UI_WEATHER_NOW: render_weather(clock); break;
    case UI_RINGING: render_ring(clock, view); break;
    case UI_TODAY:
        if (day_address) {
            uint8_t (*body)[OLED_W] = OLED_Framebuffer();
            memcpy(body, day_body, sizeof(day_body));
            if (motion.swapped) {
                for (unsigned p = 0u; p < 2u; ++p) {
                    memset(body[p], 0, 55u);
                    memcpy(body[p] + 73u, day_body[p], 55u);
                }
            }
            if (!view->day_manual && day_remaining != UINT16_MAX) {
                unsigned x = motion.swapped ? 76u : 0u;
                char countdown[12];
                for (unsigned p = 0u; p < 2u; ++p) memset(body[p] + x, 0, 52u);
                (void)snprintf(countdown, sizeof(countdown), "%s%u%s", word(CL_TEXT_COURSE_DISTANCE),
                               (unsigned)day_remaining, word(CL_TEXT_COURSE_UNIT));
                draw_text((int)x + 3, 4u, countdown, OLED_WHITE);
            }
            if (!rule_visible(19u)) OLED_HLine(3u, 19u, 122u, OLED_BLACK);
            if (!rule_visible(41u)) OLED_HLine(3u, 41u, 122u, OLED_BLACK);
        } else {
            if (motion.swapped) right_text(125u, 3u, "DAY");
            else draw_text(3, 3u, "DAY", OLED_WHITE);
            separator(3u, 19u, 122u);
            centered_text(64u, 33u, "Sync in ClockLink");
        }
        return;
    default: render_edit(view, now); break;
    }
    if (view->mode == LOCAL_MODE_NORMAL && motion.page != UI_WEATHER && motion.page != UI_ALARMS && motion.page != UI_QUARTZ)
        render_notice(view);
}

static void show_body(uint16_t t)
{
    uint8_t (*next)[OLED_W] = OLED_Framebuffer();
    /* The reveal only grows, so each pixel we keep still matches the outgoing body.
       Save the composite in place for the next frame or an interrupted transition. */
    if (motion.moving && motion.horizontal) {
        unsigned columns = (t * OLED_W + 128u) >> 8;
        unsigned retained = OLED_W - columns;
        unsigned start = motion.direction > 0 ? columns : 0u;
        for (unsigned p = 0; p < OLED_PAGES; ++p)
            memcpy(next[p] + start, shown_body[p] + start, retained);
    } else if (motion.moving) {
        /* One horizontal edge reveals whole pixel rows with no dither overlap. */
        int rows = (int)((t * OLED_H + 128u) >> 8);
        int edge = motion.direction > 0 ? OLED_H - rows : rows;
        for (int page = 0; page < OLED_PAGES; ++page) {
            int above = edge - 8 * page;
            uint8_t top = above >= 8 ? 0xffu : (above <= 0 ? 0u : (uint8_t)((1u << above) - 1u));
            uint8_t old = motion.direction > 0 ? top : (uint8_t)~top;
            if (old == 0xffu) memcpy(next[page], shown_body[page], OLED_W);
            else if (old)
                for (int x = 0; x < OLED_W; ++x)
                    next[page][x] = (uint8_t)((shown_body[page][x] & old) | (next[page][x] & (uint8_t)~old));
        }
    }
    if (motion.moving && motion.header_move) memset(next, 0, 2u * OLED_W);
    memcpy(shown_body, next, sizeof(shown_body));
}

static void clock_dot(unsigned x, unsigned y, unsigned size, uint8_t level)
{
    if (level >= RENDER_COLON_FULL) {
        OLED_FillRect(x, y, size, size, OLED_WHITE);
        return;
    }
    unsigned bits = colon_masks[size > 2u][level];
    for (unsigned row = 0; row < size; ++row) {
        for (unsigned col = 0; col < size; ++col)
            if (bits & (1u << col)) OLED_SetPixel(x + col, y + row, OLED_WHITE);
        bits >>= 3;
    }
}

static void render_clock(const AppClock_t *time, uint8_t format, uint32_t now, uint8_t colon_level)
{
    static const uint8_t left[6] = {0, 19, 43, 62, 86, 104};
    static const uint8_t size[6] = {17, 17, 17, 17, 16, 16};
    uint8_t values[6];
    uint8_t valid = time_valid(time);
    int direction = 0;
    if (valid) {
        uint8_t hour = hour_for(time->hour, format);
        values[0] = hour / 10u; values[1] = hour % 10u;
        values[2] = time->minute / 10u; values[3] = time->minute % 10u;
        values[4] = time->second / 10u; values[5] = time->second % 10u;
        uint32_t second = ((uint32_t)time->hour * 60u + time->minute) * 60u + time->second;
        uint32_t delta = second + 86400u - motion.last_second;
        if (delta >= 86400u) delta -= 86400u;
        if (motion.clock_valid && delta > 0u && delta < 60u) direction = 1;
        motion.last_second = second;
    } else memset(values, WHEEL_BLANK, sizeof(values));
    motion.clock_valid = valid;
    RenderRect r = motion.pose;
    int font_width = wheel_font_width(r.h);
    int narrowest = (16 * r.w) / 120;
    if (font_width > narrowest) font_width = narrowest;
    OLED_FillRect(r.x, r.y, r.w, r.h, OLED_BLACK);
    for (uint8_t i = 0u; i < 6u; ++i) {
        DigitWheel *wheel = &motion.digits[i];
        position_wheel(wheel, values[i], now, direction, 10, (uint8_t)!motion.initialized);
        unsigned l = (left[i] * r.w + 60u) / 120u;
        unsigned right = ((left[i] + size[i]) * r.w + 60u) / 120u;
        draw_wheel(r.x + (uint8_t)l, r.y, (int)(right - l), r.h, font_width, wheel, 10, 0u, 0);
    }
    if (motion.moving || motion.page != UI_CLASSIC) colon_level = RENDER_COLON_FULL;
    if (colon_level) {
        uint8_t dot = r.w >= 95u ? 3u : 2u;
        for (uint8_t i = 0; i < 2u; ++i) {
            uint8_t x = (uint8_t)(r.x + ((i ? 81u : 38u) * r.w + 60u) / 120u);
            if (!pc_colon(x + dot / 2u, r.y, (unsigned)font_width, r.h, colon_level)) {
                clock_dot(x, r.y + r.h / 3u - dot / 2u, dot, colon_level);
                clock_dot(x, r.y + (uint8_t)(2u * r.h / 3u) - dot / 2u, dot, colon_level);
            }
        }
    }
}

uint8_t Render_IsAnimating(void)
{
    return (uint8_t)(!motion.help && (motion.moving || motion.rolling || motion.blur || burn_on));
}

static uint16_t idle_frame(const LocalView *view, uint32_t now)
{
    /* 防烧屏关掉时整屏完全静止；打开时经典表盘的上下两列继续换位、闹钟卡继续卷收。 */
    if (!view->burn) return 0u;
    uint32_t age = now - motion.still_at;
    if (view->auto_seconds || view->mode != LOCAL_MODE_NORMAL ||
        age < IDLE_SCROLL_PERIOD_MS) return 0u;
    unsigned phase = age % IDLE_SCROLL_PERIOD_MS;
    if (motion.page == UI_CLASSIC) {
        const unsigned lanes = CLASSIC_FOOTER_Y - CLASSIC_HEADER_Y;
        unsigned down = lanes, left = 0;
        if (phase < CLASSIC_ORBIT_LEG_MS) {
            down = 0u;
            left = eased(phase, CLASSIC_ORBIT_LEG_MS) * CLASSIC_ORBIT_TRAVEL >> 8;
        } else if (phase < 2u * CLASSIC_ORBIT_LEG_MS) {
            down = eased(phase - CLASSIC_ORBIT_LEG_MS, CLASSIC_ORBIT_LEG_MS) * lanes >> 8;
            left = CLASSIC_ORBIT_TRAVEL;
        } else if (phase < 3u * CLASSIC_ORBIT_LEG_MS) {
            left = CLASSIC_ORBIT_TRAVEL - (eased(phase - 2u * CLASSIC_ORBIT_LEG_MS, CLASSIC_ORBIT_LEG_MS) *
                                          CLASSIC_ORBIT_TRAVEL >> 8);
        }
        if ((age / IDLE_SCROLL_PERIOD_MS) & 1u) return (uint16_t)((down << 8) | left);
        return (uint16_t)(((lanes - down) << 8) | 128u | left);
    }

    if (motion.page != UI_ALARMS) return 0u;
    unsigned rows = ALARM_FILL_ROWS;
    if (phase < ALARM_WIPE_MS) rows = phase * ALARM_FILL_ROWS / ALARM_WIPE_MS;
    else if (phase >= ALARM_WIPE_RETURN_MS) {
        unsigned elapsed = phase - ALARM_WIPE_RETURN_MS;
        rows = elapsed < ALARM_WIPE_MS ? (ALARM_WIPE_MS - elapsed) * ALARM_FILL_ROWS / ALARM_WIPE_MS : 0u;
    }
    return (uint16_t)(rows << 2);
}

uint8_t Render_NeedsFrame(const AppClock_t *clock, const LocalView *view,
                         const AppClock_t *last_clock, const LocalView *last_view,
                         uint8_t force, uint8_t colon_or_weather_changed)
{
    if (force || view->help != last_view->help || view->mode != last_view->mode ||
        view->face != last_view->face || view->dial != last_view->dial || view->font != last_view->font ||
        view->english != last_view->english ||
        view->auto_seconds != last_view->auto_seconds || view->format != last_view->format) {
        motion.still_at = HAL_GetTick();
        return 1u;
    }
    if (view->burn) return 1u;                  /* 防烧屏开着：分割线一直在扫，需要持续出帧 */
    if (view->help)
        return (uint8_t)(clock->second != last_clock->second || clock->minute != last_clock->minute ||
                         clock->hour != last_clock->hour || clock->rtc_ok != last_clock->rtc_ok ||
                         clock->manual != last_clock->manual);
    return (uint8_t)(colon_or_weather_changed || Render_IsAnimating() ||
                     clock->manual != last_clock->manual || clock->rtc_ok != last_clock->rtc_ok ||
                     clock->temp_valid != last_clock->temp_valid || clock->temp_x10 != last_clock->temp_x10 ||
                     clock->year != last_clock->year || clock->month != last_clock->month ||
                     clock->day != last_clock->day || clock->hour != last_clock->hour ||
                     clock->minute != last_clock->minute || clock->second != last_clock->second ||
                     view->notice != last_view->notice ||
                     view->forecast_revision != last_view->forecast_revision ||
                     view->forecast_day != last_view->forecast_day ||
                     view->ring != last_view->ring || view->remaining != last_view->remaining ||
                     view->draft_hour != last_view->draft_hour ||
                     view->draft_minute != last_view->draft_minute || view->draft_second != last_view->draft_second ||
                     view->selected != last_view->selected ||
                     view->day_page != last_view->day_page || view->day_manual != last_view->day_manual ||
                     /* The summary alarm is derived from this list, time and selection. */
                     memcmp(view->alarms, last_view->alarms, sizeof(view->alarms)) != 0 ||
                     idle_frame(view, HAL_GetTick()) != motion.idle);
}

RenderRect Render_ClockBounds(void)
{
    return motion.help ? (RenderRect){0} : motion.pose;
}

void Render_Reset(void)
{
    memset(&motion, 0, sizeof(motion));
    editor.count = 0u;
    cards.page = 0u;
}

void Render_Frame(const AppClock_t *clock, const LocalView *view, uint8_t colon_level)
{
    if (!clock || !view || !OLED_CanRefresh()) return;
    uint32_t now = HAL_GetTick();
    rule_phase = 2u;
    burn_on = view->burn ? 1u : 0u;
    frame_atlas = ClockAssets_Atlas();
    frame_cjk = (uint8_t)(view->font != CLOCK_FONT_CJK_SANS);
    frame_pc = (view->font == CLOCK_FONT_CJK_SANS || view->font == CLOCK_FONT_CJK_SERIF) ? frame_cjk : 2u;
    frame_english = view->english;
    if (view->help) {
        if (!motion.help) motion.rolling = motion.moving = 0u;
        motion.help = 1u;
        motion.pose = poses[UI_WEATHER];
        frame_font = ClockAssets_Font(view->font);
        render_help(view);
        render_clock(clock, view->format, now, RENDER_COLON_FULL);
        OLED_RefreshFull();
        return;
    }
    uint8_t leaving_help = motion.help;
    if (leaving_help) Render_Reset();
    uint8_t font_changed = (uint8_t)(motion.initialized && motion.font != view->font);
    frame_font = ClockAssets_Font(view->font);
    motion.font = view->font;
    uint8_t page = page_for(view);
    uint8_t swapped = (uint8_t)(view->burn && (page == UI_ALARMS || page == UI_WEATHER ||
                             page == UI_WEATHER_NOW || page == UI_TODAY) && ((now / HEADER_SWAP_MS) & 1u));
    RenderRect dst = poses[page];
    if (swapped) dst.x = page == UI_ALARMS ? 55u : 3u;
    uint8_t day_changed = (uint8_t)(page == UI_TODAY && prepare_day(clock, now, view->auto_seconds, view->day_manual, view->day_page));
    uint8_t editing = Local_IsEditing(view->mode);
    uint16_t t = 256u;
    if (!motion.initialized) {
        motion.page = page;
        motion.pose = dst;
    } else if (page != motion.page || day_changed || swapped != motion.swapped) {
        motion.moving = (uint8_t)(!editing || motion.page < UI_SET_HOUR || motion.page > UI_SET_ALARM_MINUTE);
        motion.horizontal = (uint8_t)(page == motion.page ||
                                      ((page == UI_CLASSIC || page >= UI_MODULES) &&
                                       (motion.page == UI_CLASSIC || motion.page >= UI_MODULES)));
        if (!motion.moving) motion.pose = dst;
        motion.from = motion.pose;
        motion.entered_at = now;
        motion.direction = (view->ring != 3u && !motion.course_ring && view->direction < 0) ? -1 : 1;
        motion.header_move = (uint8_t)(page == motion.page && swapped != motion.swapped);
        if (motion.header_move)
            motion.direction = dst.x > motion.pose.x ? 1 : -1;
        motion.page = page;
        motion.blur = editing;
    }
    motion.swapped = swapped;
    uint8_t whole = motion.moving;
    if (whole) {
        uint32_t age = now - motion.entered_at;
        t = eased(age, RENDER_SWITCH_MS);
        motion.pose.x = lerp(motion.from.x, dst.x, t);
        motion.pose.y = lerp(motion.from.y, dst.y, t);
        motion.pose.w = lerp(motion.from.w, dst.w, t);
        motion.pose.h = lerp(motion.from.h, dst.h, t);
        if (age >= RENDER_SWITCH_MS) motion.moving = 0u;
    }
    if (!editing) editor.count = 0u;
    if (page != UI_ALARMS && page != UI_WEATHER) cards.page = 0u;
    motion.rolling = 0u;
    OLED_Clear();
    if (whole || !motion.initialized) motion.still_at = now;
    motion.idle = idle_frame(view, now);
    compose(clock, view, now);
    show_body(t);
    if (motion.page == UI_TODAY && day_address && !motion.moving) {
        /* 先整行擦黑：老位图里烤死的横线不能留着，否则扫动线被静态线盖住看不出来。 */
        OLED_HLine(3u, DAY_RULE_TOP, 122u, OLED_BLACK);
        OLED_HLine(3u, DAY_RULE_BOTTOM, 122u, OLED_BLACK);
        separator(3u, DAY_RULE_TOP, 122u);
        separator(3u, DAY_RULE_BOTTOM, 122u);
    }
    render_clock(clock, view->format, now, colon_level);
    motion.initialized = 1u;
    motion.course_ring = (uint8_t)(view->ring == 3u);
    if (whole || leaving_help || font_changed) OLED_RefreshFull();
    else OLED_Refresh();
}
