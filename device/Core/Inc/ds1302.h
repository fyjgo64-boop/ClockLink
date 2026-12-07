/**
  ******************************************************************************
  * @file    ds1302.h
  * @brief   DS1302 实时时钟驱动（三线：CE / SCLK / IO）
  * @note    接线：CE=PA4(推挽)  IO=PA5(开漏+上拉)  SCLK=PA6(推挽)
  ******************************************************************************
  */
#ifndef __DS1302_H
#define __DS1302_H

#ifdef __cplusplus
extern "C" {
#endif

#include "main.h"

typedef struct {
    uint16_t year;        /* 2000 ~ 2099 */
    uint8_t  month;       /* 1 ~ 12 */
    uint8_t  day;         /* 1 ~ 31 */
    uint8_t  week;        /* 1 ~ 7，1=周日 */
    uint8_t  hour;        /* 0 ~ 23（24 小时制） */
    uint8_t  minute;      /* 0 ~ 59 */
    uint8_t  second;      /* 0 ~ 59 */
} DS1302_Time_t;

/* 寄存器地址（写地址，读地址 = 写地址 | 0x01） */
#define DS1302_REG_SEC      0x80
#define DS1302_REG_MIN      0x82
#define DS1302_REG_HOUR     0x84
#define DS1302_REG_DATE     0x86
#define DS1302_REG_MONTH    0x88
#define DS1302_REG_DAY      0x8A
#define DS1302_REG_YEAR     0x8C
#define DS1302_REG_WP       0x8E
#define DS1302_REG_BURST    0xBE

void    DS1302_Init(void);
void    DS1302_SetTime(const DS1302_Time_t *t);
uint8_t DS1302_GetTime(DS1302_Time_t *t);     /* 返回 1=数据有效，0=振荡器停 */
uint8_t DS1302_IsRunning(void);
void    DS1302_Start(void);

uint8_t DS1302_ReadReg(uint8_t reg);
void    DS1302_WriteReg(uint8_t reg, uint8_t val);
void    DS1302_BurstRead(uint8_t *buf, uint8_t len);
void    DS1302_WriteProtect(uint8_t on);

uint8_t DS1302_ReadRAM(uint8_t idx);          /* idx 0~30 */
void    DS1302_WriteRAM(uint8_t idx, uint8_t val);

#ifdef __cplusplus
}
#endif

#endif /* __DS1302_H */
