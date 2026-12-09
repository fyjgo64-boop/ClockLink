/**
  ******************************************************************************
  * @file    oled.h
  * @brief   SSD1306 128x64 OLED 驱动（I2C1 重映射：PB8=SCL, PB9=SDA）
  * @note    整屏显存 1KB，所有绘制先写显存，调用 OLED_Refresh() 才推屏。
  ******************************************************************************
  */
#ifndef __OLED_H
#define __OLED_H

#ifdef __cplusplus
extern "C" {
#endif

#include "main.h"

/* ---------- 屏幕参数 ---------- */
#define OLED_W        128
#define OLED_H        64
#define OLED_PAGES    (OLED_H / 8)

#define OLED_BLACK    0
#define OLED_WHITE    1

/* ---------- 初始化 / 状态 ---------- */
uint8_t OLED_Init(void);          /* 返回 1=成功, 0=找不到屏 */
uint8_t OLED_IsReady(void);
uint8_t OLED_GetAddr(void);       /* 返回 7 位地址（0x3C 或 0x3D） */
uint8_t OLED_CanRefresh(void);   /* 显示任务轮询完成状态并处理总线恢复 */

/* ---------- 显存操作 ---------- */
void OLED_Clear(void);                /* 全黑 */
void OLED_Fill(uint8_t color);        /* 全白/全黑 */
void OLED_Refresh(void);              /* 通过 DMA 提交变化的窗口 */
void OLED_TimingBoundary(uint32_t tick, uint8_t valid);
void OLED_RefreshFull(void);          /* 转场时以一个 DMA 数据事务提交完整新帧 */
uint8_t (*OLED_Framebuffer(void))[OLED_W]; /* CPU 绘制区，DMA 不读取此区 */
void OLED_CopyFrame(uint8_t frame[OLED_PAGES][OLED_W]);
void OLED_RefreshPage(uint8_t page);  /* 提交指定页，首次刷新仍同步整屏 */

/* ---------- 基本图形 ---------- */
void OLED_SetPixel(uint8_t x, uint8_t y, uint8_t color);
uint8_t OLED_GetPixel(uint8_t x, uint8_t y);
void OLED_HLine(uint8_t x, uint8_t y, uint8_t w, uint8_t color);
void OLED_VLine(uint8_t x, uint8_t y, uint8_t h, uint8_t color);
void OLED_Rect(uint8_t x, uint8_t y, uint8_t w, uint8_t h, uint8_t color);
void OLED_FillRect(uint8_t x, uint8_t y, uint8_t w, uint8_t h, uint8_t color);
void OLED_Line(int16_t x0, int16_t y0, int16_t x1, int16_t y1, uint8_t color);

/* ---------- 文字 ---------- */
uint8_t OLED_Char8x16(uint8_t x, uint8_t y, char ch);
uint8_t OLED_Str8x16(uint8_t x, uint8_t y, const char *s);
uint8_t OLED_Num8x16(uint8_t x, uint8_t y, int32_t v, uint8_t len, char pad);
/* 带颜色的 8x16 文字，用于反白高亮（列表选中行） */
uint8_t OLED_Char8x16Color(uint8_t x, uint8_t y, char ch, uint8_t color);
uint8_t OLED_Str8x16Color(uint8_t x, uint8_t y, const char *s, uint8_t color);
uint8_t OLED_CN16(uint8_t x, uint8_t y, uint8_t idx);      /* 汉字索引，见 oled_font.h */
uint8_t OLED_CNStr16(uint8_t x, uint8_t y, const char *utf8);
int16_t OLED_CNIndexOf(uint16_t codepoint);

#ifdef __cplusplus
}
#endif

#endif /* __OLED_H */
