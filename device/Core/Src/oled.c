/**
  ******************************************************************************
  * @file    oled.c
  * @brief   SSD1306 128x64 OLED 驱动实现
  * @note    硬件：I2C1 重映射到 PB8(SCL)/PB9(SDA)，板上 R8/R9 4.7k 上拉。
  *          I2C1 TX 使用 DMA1 Channel 6，命令和数据保留 SSD1306 控制字节。
  ******************************************************************************
  */
#include "oled.h"
#include "app_clock.h"
#include "i2c.h"
#if defined(__CC_ARM)
/* Let the linker discard the legacy text bank when the renderer does not use it. */
#pragma arm section rodata="oled_legacy_fonts"
#endif
#include "oled_font.h"
#if defined(__CC_ARM)
#pragma arm section rodata
#endif
#include <string.h>

/* ---------------- 内部状态 ---------------- */
static uint8_t  s_buf[OLED_PAGES][OLED_W];   /* 1KB 显存 */
static uint8_t  s_sent[OLED_PAGES][OLED_W]; /* DMA 只读快照；完成后用于检测脏区 */
static uint16_t s_addr = 0x78;               /* 8 位地址（7 位 0x3C << 1） */
static uint8_t  s_ready = 0;
static uint8_t  s_valid;
static uint8_t  s_visible;
static uint32_t s_started;
static uint32_t s_frame_boundary, s_sent_boundary;
static uint8_t s_frame_trace, s_sent_trace;
enum { TX_IDLE, TX_ACTIVE, TX_DONE, TX_FAULT };
static volatile uint8_t s_tx_state;
#define OLED_TX_TIMEOUT_MS (24u + ((OLED_PAGES * OLED_W + 2u) * 9000u / CLOCKLINK_OLED_I2C_HZ))

/* ---------------- 底层 I2C ---------------- */
/* SSD1306: 控制字节 0x00 = 命令流, 0x40 = 数据流 */
static uint8_t OLED_WrCmd(const uint8_t *c, uint16_t n)
{
    return I2C1_WriteBlocking(s_addr, 0x00u, c, n, 25u);
}

uint8_t OLED_CanRefresh(void)
{
    if (s_tx_state == TX_ACTIVE) {
        uint8_t state = I2C1_PollDMA();
        if (state == I2C1_DMA_DONE) {
            s_tx_state = TX_DONE;
            if (s_sent_trace) AppTiming_Mark(s_sent_boundary, HAL_GetTick(), 1u);
        } else if (state == I2C1_DMA_ERROR ||
                   (HAL_GetTick() - s_started) >= OLED_TX_TIMEOUT_MS) {
            s_tx_state = TX_FAULT;
        }
    }
    if (s_tx_state == TX_DONE) {
        static const uint8_t display_on = 0xAF;
        s_tx_state = TX_IDLE;
        s_valid = 1u;
        if (!s_visible) {
            s_visible = OLED_WrCmd(&display_on, 1u);
            if (!s_visible) s_tx_state = TX_FAULT;
        }
    }
    if (s_tx_state == TX_FAULT) {
        s_tx_state = TX_FAULT;
        s_ready = 0u;
        s_valid = 0u;
        s_visible = 0u;
        I2C1_Recover();
        s_tx_state = TX_IDLE;
    }
    return (uint8_t)(s_ready && s_tx_state == TX_IDLE);
}

/* ---------------- 初始化 ---------------- */
uint8_t OLED_Init(void)
{
    static const uint8_t init_seq[] = {
        0xAE,           /* 关显示 */
        0xD5, 0x80,     /* 时钟分频 */
        0xA8, 0x3F,     /* 复用率 1/64 */
        0xD3, 0x00,     /* 显示偏移 0 */
        0x40,           /* 起始行 0 */
        0x8D, 0x14,     /* 电荷泵开 */
        0x20, 0x00,     /* 水平寻址模式 */
        0xA1,           /* 段重映射（左右方向） */
        0xC8,           /* COM 反扫（上下方向） */
        0xDA, 0x12,     /* COM 引脚配置 */
        0x81, 0xFF,     /* 对比度：拉满，1bit 小屏上字更容易看清 */
        0xD9, 0xF1,     /* 预充电周期 */
        0xDB, 0x40,     /* VCOMH */
        0xA4,           /* 显示跟随显存 */
        0xA6,           /* 正常（非反显） */
        0x2E            /* 关滚动，首帧传完后开显示 */
    };

    if (s_tx_state == TX_ACTIVE) return 0u;
    (void)OLED_CanRefresh();
    s_ready = 0u;
    s_valid = 0u;
    s_visible = 0u;

    /* 地址自动探测：0x3C 或 0x3D */
    s_addr = 0x78;
    if (!I2C1_Probe(0x78u, 50u)) {
        if (I2C1_Probe(0x7Au, 50u)) {
            s_addr = 0x7A;
        } else {
            /* 两个地址都没应答：先做一次总线恢复（9 个 SCL 时钟 + 外设重初始化）
               再试一轮，防止上一次运行中途被复位时 SSD1306 卡在半个字节上。 */
            I2C1_Recover();
            if (I2C1_Probe(0x78u, 50u)) {
                s_addr = 0x78;
            } else if (I2C1_Probe(0x7Au, 50u)) {
                s_addr = 0x7A;
            } else {
                return 0;               /* 总线上确实没有屏 */
            }
        }
    }

    if (!OLED_WrCmd(init_seq, sizeof(init_seq))) return 0;

    memset(s_buf, 0x00, sizeof(s_buf));
    s_ready = 1;
    return 1;
}

uint8_t OLED_IsReady(void) { return s_ready; }
uint8_t OLED_GetAddr(void) { return (uint8_t)(s_addr >> 1); }

/* ---------------- 推屏 ---------------- */
static uint8_t OLED_SetWindow(uint8_t c0, uint8_t c1, uint8_t p0, uint8_t p1)
{
    uint8_t seq[6] = { 0x21, c0, c1, 0x22, p0, p1 };
    return OLED_WrCmd(seq, 6u);
}

static void refresh(uint8_t page_start, uint8_t page_end, uint8_t full)
{
    uint8_t first = 0u, last = OLED_PAGES - 1u, left = 0u, right = OLED_W - 1u;
    if (!OLED_CanRefresh()) return;
    if (s_valid && full && memcmp(s_buf, s_sent, sizeof(s_buf)) == 0) return;
    if (s_valid && !full) {
        first = OLED_PAGES;
        left = OLED_W;
        right = 0u;
        for (uint8_t page = page_start; page <= page_end; ++page) {
            for (uint8_t col = 0; col < OLED_W; ++col) {
                if (s_buf[page][col] == s_sent[page][col]) continue;
                if (first == OLED_PAGES) first = page;
                last = page;
                if (col < left) left = col;
                if (col > right) right = col;
            }
        }
        if (first == OLED_PAGES) return;
        if (first != last) {
            left = 0u;
            right = OLED_W - 1u;
        }
    }
    if (!OLED_SetWindow(left, right, first, last)) {
        s_tx_state = TX_FAULT;
        return;
    }
    uint16_t count = (uint16_t)((last - first + 1u) * (right - left + 1u));
    unsigned offset = first * OLED_W + left;
    uint8_t *payload = (uint8_t *)s_sent + offset;
    memcpy(payload, (const uint8_t *)s_buf + offset, count);
    s_started = HAL_GetTick();
    s_sent_boundary = s_frame_boundary;
    s_sent_trace = s_frame_trace;
    s_tx_state = TX_ACTIVE;
    if (!I2C1_StartWriteDMA(s_addr, 0x40u, payload, count))
        s_tx_state = TX_FAULT;
}

void OLED_Refresh(void) { refresh(0u, OLED_PAGES - 1u, 0u); }
void OLED_TimingBoundary(uint32_t tick, uint8_t valid)
{
    s_frame_boundary = tick;
    s_frame_trace = valid;
}
void OLED_RefreshFull(void) { refresh(0u, OLED_PAGES - 1u, 1u); }

uint8_t (*OLED_Framebuffer(void))[OLED_W] { return s_buf; }

void OLED_CopyFrame(uint8_t frame[OLED_PAGES][OLED_W])
{
    memcpy(frame, s_buf, sizeof(s_buf));
}

void OLED_RefreshPage(uint8_t page)
{
    if (page < OLED_PAGES) refresh(page, page, 0u);
}

/* ---------------- 显存 ---------------- */
void OLED_Clear(void) { memset(s_buf, 0x00, sizeof(s_buf)); }
void OLED_Fill(uint8_t color) { memset(s_buf, color ? 0xFF : 0x00, sizeof(s_buf)); }

void OLED_SetPixel(uint8_t x, uint8_t y, uint8_t color)
{
    if (x >= OLED_W || y >= OLED_H) return;
    if (color) s_buf[y >> 3][x] |=  (uint8_t)(1u << (y & 7));
    else       s_buf[y >> 3][x] &= (uint8_t)~(1u << (y & 7));
}

uint8_t OLED_GetPixel(uint8_t x, uint8_t y)
{
    if (x >= OLED_W || y >= OLED_H) return 0;
    return (s_buf[y >> 3][x] >> (y & 7)) & 1;
}

void OLED_HLine(uint8_t x, uint8_t y, uint8_t w, uint8_t color)
{
    for (uint8_t i = 0; i < w; i++) OLED_SetPixel(x + i, y, color);
}

void OLED_VLine(uint8_t x, uint8_t y, uint8_t h, uint8_t color)
{
    for (uint8_t i = 0; i < h; i++) OLED_SetPixel(x, y + i, color);
}

void OLED_Rect(uint8_t x, uint8_t y, uint8_t w, uint8_t h, uint8_t color)
{
    if (w == 0 || h == 0) return;
    OLED_HLine(x, y, w, color);
    OLED_HLine(x, y + h - 1, w, color);
    OLED_VLine(x, y, h, color);
    OLED_VLine(x + w - 1, y, h, color);
}

void OLED_FillRect(uint8_t x, uint8_t y, uint8_t w, uint8_t h, uint8_t color)
{
    for (uint8_t j = 0; j < h; j++)
        for (uint8_t i = 0; i < w; i++)
            OLED_SetPixel(x + i, y + j, color);
}

/* Bresenham */
void OLED_Line(int16_t x0, int16_t y0, int16_t x1, int16_t y1, uint8_t color)
{
    int16_t dx = (x1 > x0) ? (x1 - x0) : (x0 - x1);
    int16_t dy = (y1 > y0) ? (y1 - y0) : (y0 - y1);
    int16_t sx = (x0 < x1) ? 1 : -1;
    int16_t sy = (y0 < y1) ? 1 : -1;
    int16_t err = dx - dy;

    for (;;) {
        OLED_SetPixel((uint8_t)x0, (uint8_t)y0, color);
        if (x0 == x1 && y0 == y1) break;
        {
            int16_t e2 = (int16_t)(err * 2);
            if (e2 > -dy) { err -= dy; x0 += sx; }
            if (e2 <  dx) { err += dx; y0 += sy; }
        }
    }
}

/* ---------------- 字模贴图 ---------------- */
/* g 为页优先布局：page*  w + x，bit0 = 该页最上一行 */
static void OLED_Blit(uint8_t x, uint8_t y, uint8_t w, uint8_t h,
                      const uint8_t *g, uint8_t color)
{
    uint8_t pages = (uint8_t)(h >> 3);
    for (uint8_t p = 0; p < pages; p++) {
        for (uint8_t cx = 0; cx < w; cx++) {
            uint8_t bits = g[p * w + cx];
            if (!bits) continue;
            for (uint8_t k = 0; k < 8; k++)
                if (bits & (1u << k))
                    OLED_SetPixel((uint8_t)(x + cx), (uint8_t)(y + p * 8 + k), color);
        }
    }
}

/* ---------------- 文字 ---------------- */
uint8_t OLED_Char8x16(uint8_t x, uint8_t y, char ch)
{
    if (ch < 32 || ch > 126) ch = '?';
    OLED_Blit(x, y, 8, 16, &OLED_F8x16[(uint8_t)(ch - 32) * 16], OLED_WHITE);
    return (uint8_t)(x + 8);
}

uint8_t OLED_Str8x16(uint8_t x, uint8_t y, const char *s)
{
    while (*s) x = OLED_Char8x16(x, y, *s++);
    return x;
}

/* 带颜色的 8x16 文字：列表选中行需要白底黑字 */
uint8_t OLED_Char8x16Color(uint8_t x, uint8_t y, char ch, uint8_t color)
{
    if (ch < 32 || ch > 126) ch = '?';
    OLED_Blit(x, y, 8, 16, &OLED_F8x16[(uint8_t)(ch - 32) * 16], color);
    return (uint8_t)(x + 8);
}

uint8_t OLED_Str8x16Color(uint8_t x, uint8_t y, const char *s, uint8_t color)
{
    while (*s) x = OLED_Char8x16Color(x, y, *s++, color);
    return x;
}
/* 定长数字，右对齐，pad='0' 补零 / ' ' 补空格 */
uint8_t OLED_Num8x16(uint8_t x, uint8_t y, int32_t v, uint8_t len, char pad)
{
    char tmp[12];
    uint8_t n = 0, neg = 0, i;

    if (len > 11) len = 11;
    if (v < 0) { neg = 1; v = -v; }

    do {
        tmp[n++] = (char)('0' + (v % 10));
        v /= 10;
    } while (v && n < 11);

    if (neg) {
        if (n < len) { while (n < len - 1) tmp[n++] = pad; tmp[n++] = '-'; }
        else          tmp[n++] = '-';
    } else {
        while (n < len) tmp[n++] = pad;
    }

    for (i = n; i > 0; i--) x = OLED_Char8x16(x, y, tmp[i - 1]);
    return x;
}

uint8_t OLED_CN16(uint8_t x, uint8_t y, uint8_t idx)
{
    if (idx >= OLED_CN_COUNT) return x;
    OLED_Blit(x, y, 16, 16, &OLED_FC16[(uint16_t)idx * 32], OLED_WHITE);
    return (uint8_t)(x + 16);
}

/* 在码点表里查汉字，返回索引，找不到返回 -1 */
int16_t OLED_CNIndexOf(uint16_t cp)
{
    for (uint8_t i = 0; i < OLED_CN_COUNT; i++)
        if (OLED_CN_CODE[i] == cp) return (int16_t)i;
    return -1;
}

/* 从 UTF-8 解一个码点，并把指针前移（调用者保证 *s != 0） */
static uint16_t OLED_Utf8Next(const char **s)
{
    const uint8_t *p = (const uint8_t *)*s;
    uint16_t cp;

    if (p[0] < 0x80)               { cp = p[0];         *s += 1; }
    else if ((p[0] & 0xE0) == 0xC0){ cp = (uint16_t)(((p[0] & 0x1F) << 6) | (p[1] & 0x3F));                 *s += 2; }
    else if ((p[0] & 0xF0) == 0xE0){ cp = (uint16_t)(((p[0] & 0x0F) << 12) | ((p[1] & 0x3F) << 6) | (p[2] & 0x3F)); *s += 3; }
    else                           { cp = 0x3F;         *s += 1; }   /* 非法字节按 '?' */
    return cp;
}

uint8_t OLED_CNStr16(uint8_t x, uint8_t y, const char *utf8)
{
    while (*utf8) {
        uint16_t cp = OLED_Utf8Next(&utf8);

        if (cp < 0x80) {                      /* ASCII 按 8x16 画 */
            x = OLED_Char8x16(x, y, (char)cp);
        } else {
            int16_t idx = OLED_CNIndexOf(cp);
            if (idx >= 0) x = OLED_CN16(x, y, (uint8_t)idx);
            else          x = (uint8_t)(x + 16);   /* 未收录的汉字留空 */
        }
    }
    return x;
}
