/**
  ******************************************************************************
  * @file    oled_demo.c
  * @brief   OLED 显示例程实现
  * @note    128x64 按 4 行 x 16 像素排版：
  *            y=0   上午/下午 + HH:MM:SS
  *            y=16  日期 2026-11-20 + 星期
  *            y=32  温度 25.6C
  *            y=48  秒进度条
  ******************************************************************************
  */
#include "oled.h"
#include "oled_demo.h"
#include <stdio.h>

/* ---------------------------------------------------------------- */
/* 小工具                                                            */
/* ---------------------------------------------------------------- */

/* 带符号定点温度，例如 256 -> "25.6"，-35 -> "-3.5" */
static uint8_t Demo_Temp(uint8_t x, uint8_t y, int16_t t10)
{
    if (t10 < 0) { x = OLED_Char8x16(x, y, '-'); t10 = (int16_t)-t10; }
    else         { x = OLED_Char8x16(x, y, ' '); }

    if (t10 >= 100) x = OLED_Num8x16(x, y, t10 / 10, 2, ' ');
    else            x = OLED_Num8x16(x, y, t10 / 10, 1, ' ');
    x = OLED_Char8x16(x, y, '.');
    x = OLED_Char8x16(x, y, (char)('0' + (t10 % 10)));
    x = OLED_Char8x16(x, y, 'C');
    return x;
}

/* 水平进度条：外框 + 按比例填充 */
static void Demo_Bar(uint8_t x, uint8_t y, uint8_t w, uint8_t h,
                     uint8_t val, uint8_t max)
{
    uint8_t fill;
    OLED_Rect(x, y, w, h, OLED_WHITE);
    if (max == 0) return;
    fill = (uint8_t)(((uint16_t)(w - 2) * val) / max);
    if (val && fill == 0) fill = 1;
    OLED_FillRect((uint8_t)(x + 1), (uint8_t)(y + 1), fill, (uint8_t)(h - 2), OLED_WHITE);
}

/* ---------------------------------------------------------------- */
/* 开机画面                                                          */
/* ---------------------------------------------------------------- */
void OLED_Demo_Boot(void)
{
    uint8_t x;

    OLED_Clear();
    OLED_Rect(0, 0, OLED_W, OLED_H, OLED_WHITE);
    OLED_Rect(1, 1, OLED_W - 2, OLED_H - 2, OLED_WHITE);

    OLED_Str8x16(10, 8, "  OLED 128x64  ");
    OLED_HLine(10, 26, 108, OLED_WHITE);

    if (OLED_IsReady()) {
        OLED_Str8x16(10, 30, "I2C addr: 0x");
        x = OLED_Str8x16(10 + 11 * 8, 30, "");
        OLED_Num8x16((uint8_t)(10 + 11 * 8), 30, OLED_GetAddr(), 2, '0');
        (void)x;
        OLED_Str8x16(10, 46, "Init : OK");
    } else {
        OLED_Str8x16(10, 30, "I2C addr: --");
        OLED_Str8x16(10, 46, "Init : FAIL");
    }
    OLED_Refresh();
}

/* ---------------------------------------------------------------- */
/* 图形 / 像素映射自检                                               */
/* ---------------------------------------------------------------- */
void OLED_Demo_TestPattern(void)
{
    uint8_t i;

    OLED_Clear();

    /* 外框 */
    OLED_Rect(0, 0, OLED_W, OLED_H, OLED_WHITE);

    /* 四角十字，用来确认没有镜像/偏移 */
    for (i = 0; i < 7; i++) {
        OLED_SetPixel(3 + i, 3, 1);  OLED_SetPixel(3, 3 + i, 1);
        OLED_SetPixel(124 - i, 3, 1); OLED_SetPixel(124, 3 + i, 1);
        OLED_SetPixel(3 + i, 60, 1); OLED_SetPixel(3, 60 - i, 1);
        OLED_SetPixel(124 - i, 60, 1); OLED_SetPixel(124, 60 - i, 1);
    }

    /* 两条对角线：若上下/左右反了，这两条会表现异常 */
    OLED_Line(8, 8, 119, 55, OLED_WHITE);
    OLED_Line(8, 55, 119, 8, OLED_WHITE);

    /* 棋盘格：验证像素级寻址 */
    for (i = 0; i < 32; i++) {
        uint8_t bx = (uint8_t)(48 + (i % 16) * 2);
        uint8_t by = (uint8_t)(24 + (i / 16) * 2);
        OLED_SetPixel(bx, by, 1);
        OLED_SetPixel((uint8_t)(bx + 1), (uint8_t)(by + 1), 1);
    }

    OLED_Str8x16(34, 46, "TEST");
    OLED_Refresh();
}

/* ---------------------------------------------------------------- */
/* 电子钟界面                                                        */
/* ---------------------------------------------------------------- */
void OLED_Demo_Clock(const OLED_Clock_t *c, uint8_t colon_on)
{
    static const char *WK = "SUMOTUWETHFRSA";

    OLED_Clear();

    /* ---- 第 1 行：上午/下午 + HH:MM:SS ---- */
    if (c->pm) { OLED_CN16(0, 0, CN_XIA); OLED_CN16(16, 0, CN_WU); }
    else       { OLED_CN16(0, 0, CN_SHANG); OLED_CN16(16, 0, CN_WU); }

    {
        uint8_t x = 36;
        x = OLED_Num8x16(x, 0, c->hour,   2, '0');
        x = OLED_Char8x16(x, 0, colon_on ? ':' : ' ');
        x = OLED_Num8x16(x, 0, c->minute, 2, '0');
        x = OLED_Char8x16(x, 0, colon_on ? ':' : ' ');
        x = OLED_Num8x16(x, 0, c->second, 2, '0');
    }

    /* ---- 第 2 行：日期 + 星期 ---- */
    {
        uint8_t x = 0;
        x = OLED_Num8x16(x, 16, c->year,   4, '0');
        x = OLED_Char8x16(x, 16, '-');
        x = OLED_Num8x16(x, 16, c->month,  2, '0');
        x = OLED_Char8x16(x, 16, '-');
        x = OLED_Num8x16(x, 16, c->day,    2, '0');
        x = OLED_Char8x16(x, 24, ' ');           (void)x;

        OLED_Char8x16(88, 16, 'W');
        if (c->week < 7) {
            OLED_Char8x16(96, 16, WK[(uint8_t)c->week * 2]);
            OLED_Char8x16(104, 16, WK[(uint8_t)c->week * 2 + 1]);
        }
    }

    /* ---- 第 3 行：温度 ---- */
    OLED_CN16(0, 32, CN_WEN);
    OLED_CN16(16, 32, CN_DU);
    if (c->temp_valid) Demo_Temp(40, 32, c->temp_x10);
    else               OLED_Str8x16(40, 32, "--.-C");

    if (c->rtc_ok) OLED_Str8x16(104, 32, "OK");
    else           OLED_Str8x16(104, 32, "--");

    /* ---- 第 4 行：秒进度条 ---- */
    OLED_HLine(0, 50, OLED_W, OLED_WHITE);
    Demo_Bar(0, 53, OLED_W, 9, c->second, 59);

    OLED_Refresh();
}
