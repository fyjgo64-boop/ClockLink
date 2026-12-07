/**
  ******************************************************************************
  * @file    oled_demo.h
  * @brief   OLED 显示例程（开机自检 / 图形测试 / 电子钟界面）
  ******************************************************************************
  */
#ifndef __OLED_DEMO_H
#define __OLED_DEMO_H

#ifdef __cplusplus
extern "C" {
#endif

#include "main.h"

/* 汉字索引（对应 oled_font.h 里的 OLED_CN_TEXT = "上午下年月日时温度分秒"） */
#define CN_SHANG  0
#define CN_WU     1
#define CN_XIA    2
#define CN_NIAN   3
#define CN_YUE    4
#define CN_RI     5
#define CN_SHI    6
#define CN_WEN    7
#define CN_DU     8
#define CN_FEN    9
#define CN_MIAO   10

typedef struct {
    uint16_t year;
    uint8_t  month, day, week;   /* week: 0=周日 */
    uint8_t  hour, minute, second;
    uint8_t  pm;                 /* 0=上午 1=下午 */
    int16_t  temp_x10;           /* 温度 x10，例如 256 = 25.6℃ */
    uint8_t  temp_valid;         /* 0 = 无温度数据，显示 --.- */
    uint8_t  rtc_ok;             /* 1=DS1302 正常 */
} OLED_Clock_t;

void OLED_Demo_Boot(void);                              /* 开机画面（含自检结果） */
void OLED_Demo_TestPattern(void);                       /* 图形/像素测试图案 */
void OLED_Demo_Clock(const OLED_Clock_t *c, uint8_t colon_on);  /* 电子钟界面 */

#ifdef __cplusplus
}
#endif

#endif /* __OLED_DEMO_H */
