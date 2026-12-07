/**
  ******************************************************************************
  * @file    ds1302.c
  * @brief   DS1302 实时时钟驱动实现（软件三线时序）
  * @note    IO 配置为开漏 + 上拉：写 1 = 释放总线，读之前也要先写 1。
  *          DS1302 在 SCLK 上升沿采样写入，在下降沿之后输出数据。
  ******************************************************************************
  */
#include "ds1302.h"
#include "bsp_delay.h"

/* ---------------- 引脚操作 ---------------- */
#define CE_H()    HAL_GPIO_WritePin(DS1302_CE_GPIO_Port,   DS1302_CE_Pin,   GPIO_PIN_SET)
#define CE_L()    HAL_GPIO_WritePin(DS1302_CE_GPIO_Port,   DS1302_CE_Pin,   GPIO_PIN_RESET)
#define SCLK_H()  HAL_GPIO_WritePin(DS1302_SCLK_GPIO_Port, DS1302_SCLK_Pin, GPIO_PIN_SET)
#define SCLK_L()  HAL_GPIO_WritePin(DS1302_SCLK_GPIO_Port, DS1302_SCLK_Pin, GPIO_PIN_RESET)
#define IO_H()    HAL_GPIO_WritePin(DS1302_IO_GPIO_Port,   DS1302_IO_Pin,   GPIO_PIN_SET)
#define IO_L()    HAL_GPIO_WritePin(DS1302_IO_GPIO_Port,   DS1302_IO_Pin,   GPIO_PIN_RESET)
#define IO_R()    HAL_GPIO_ReadPin (DS1302_IO_GPIO_Port,   DS1302_IO_Pin)

/* ---------------- BCD ---------------- */
static uint8_t Bcd2Bin(uint8_t v)
{
    uint8_t high = v >> 4, low = v & 0x0fu;
    if (high > 9u || low > 9u) return 0xffu;
    return (uint8_t)(high * 10u + low);
}
static uint8_t Bin2Bcd(uint8_t v) { return (uint8_t)(((v / 10) << 4) | (v % 10)); }

/* ---------------- 底层字节收发 ---------------- */
/* 写一个字节：DS1302 在 SCLK 上升沿采样，所以先摆数据再抬 SCLK */
static void start_transfer(void)
{
    CE_L();
    SCLK_L();
    BSP_DelayUs(4u);
    CE_H();
    BSP_DelayUs(4u);
}

static void end_transfer(void)
{
    BSP_DelayUs(1u);
    CE_L();
}

static void DS1302_WriteByte(uint8_t dat)
{
    for (uint8_t i = 0; i < 8; i++) {
        if (dat & 0x01) IO_H(); else IO_L();
        BSP_DelayUs(1);
        SCLK_H();
        BSP_DelayUs(1);
        SCLK_L();
        dat >>= 1;
    }
}

/* 读一个字节：SCLK 拉低后数据有效，先读再抬 SCLK */
static uint8_t DS1302_ReadByte(void)
{
    uint8_t dat = 0;
    /* The first data bit is driven after the command falling edge. */
    BSP_DelayUs(1u);
    for (uint8_t i = 0; i < 8; i++) {
        dat >>= 1;
        if (IO_R()) dat |= 0x80;
        SCLK_H();
        BSP_DelayUs(1);
        SCLK_L();
        BSP_DelayUs(1);
    }
    return dat;
}

/* ---------------- 寄存器读写 ---------------- */
uint8_t DS1302_ReadReg(uint8_t reg)
{
    uint8_t v;
    start_transfer();
    DS1302_WriteByte(reg | 0x01);
    v = DS1302_ReadByte();
    end_transfer();
    return v;
}

void DS1302_WriteReg(uint8_t reg, uint8_t val)
{
    start_transfer();
    DS1302_WriteByte(reg & 0xFE);
    DS1302_WriteByte(val);
    end_transfer();
}

void DS1302_BurstRead(uint8_t *buf, uint8_t len)
{
    start_transfer();
    DS1302_WriteByte(DS1302_REG_BURST | 0x01);
    for (uint8_t i = 0; i < len; i++) buf[i] = DS1302_ReadByte();
    end_transfer();
}

/* ---------------- 高层接口 ---------------- */
void DS1302_Init(void)
{
    BSP_DelayInit();
    CE_L();
    SCLK_L();
    IO_H();
    DS1302_WriteProtect(0);          /* 解除写保护 */
}

void DS1302_WriteProtect(uint8_t on)
{
    DS1302_WriteReg(DS1302_REG_WP, on ? 0x80 : 0x00);
}

uint8_t DS1302_IsRunning(void)
{
    return (DS1302_ReadReg(DS1302_REG_SEC) & 0x80) ? 0 : 1;   /* CH=0 表示在走 */
}

void DS1302_Start(void)
{
    uint8_t s = DS1302_ReadReg(DS1302_REG_SEC);
    DS1302_WriteProtect(0);
    DS1302_WriteReg(DS1302_REG_SEC, (uint8_t)(s & 0x7F));     /* 清 CH 位 */
}

uint8_t DS1302_GetTime(DS1302_Time_t *t)
{
    uint8_t b[8];

    DS1302_BurstRead(b, 8);          /* 秒 分 时 日 月 星期 年 ... */

    t->second = Bcd2Bin((uint8_t)(b[0] & 0x7F));
    t->minute = Bcd2Bin((uint8_t)(b[1] & 0x7F));

    /* 时寄存器 bit7=12/24 制，bit6(12 制下)=上下午 */
    if (b[2] & 0x80) {
        uint8_t h = Bcd2Bin((uint8_t)(b[2] & 0x1F));
        if (h < 1u || h > 12u) return 0u;
        t->hour = (uint8_t)(h % 12 + ((b[2] & 0x20) ? 12 : 0));
    } else {
        t->hour = Bcd2Bin((uint8_t)(b[2] & 0x3F));
    }

    t->day    = Bcd2Bin((uint8_t)(b[3] & 0x3F));
    t->month  = Bcd2Bin((uint8_t)(b[4] & 0x1F));
    t->week   = (uint8_t)(b[5] & 0x07);
    t->year   = (uint16_t)(2000 + Bcd2Bin(b[6]));

    /* Reject an RTC that is running but contains invalid / uninitialized BCD. */
    if ((b[0] & 0x80) || t->year > 2099 || t->second > 59 ||
        t->minute > 59 || t->hour > 23 || t->month < 1 ||
        t->month > 12 || t->week < 1 || t->week > 7) return 0;
    {
        static const uint8_t days[12] = {31,28,31,30,31,30,31,31,30,31,30,31};
        uint8_t max_day = days[t->month - 1];
        if (t->month == 2 && (t->year % 4) == 0) max_day = 29;
        if (t->day < 1 || t->day > max_day) return 0;
    }
    return 1;
}

void DS1302_SetTime(const DS1302_Time_t *t)
{
    DS1302_WriteProtect(0);
    start_transfer();
    DS1302_WriteByte(DS1302_REG_BURST);
    DS1302_WriteByte(Bin2Bcd(t->second));
    DS1302_WriteByte(Bin2Bcd(t->minute));
    DS1302_WriteByte(Bin2Bcd(t->hour));          /* 24 小时制，bit7=0 */
    DS1302_WriteByte(Bin2Bcd(t->day));
    DS1302_WriteByte(Bin2Bcd(t->month));
    DS1302_WriteByte((uint8_t)(t->week & 0x07));
    DS1302_WriteByte(Bin2Bcd((uint8_t)(t->year % 100)));
    DS1302_WriteByte(0x00);
    end_transfer();

    DS1302_WriteProtect(1);
}

/* ---------------- 片内 31 字节 RAM ---------------- */
uint8_t DS1302_ReadRAM(uint8_t idx)
{
    uint8_t v;
    if (idx > 30) idx = 30;
    start_transfer();
    DS1302_WriteByte((uint8_t)(0xC1 | (idx << 1)));
    v = DS1302_ReadByte();
    end_transfer();
    return v;
}

void DS1302_WriteRAM(uint8_t idx, uint8_t val)
{
    if (idx > 30) idx = 30;
    start_transfer();
    DS1302_WriteByte((uint8_t)(0xC0 | (idx << 1)));
    DS1302_WriteByte(val);
    end_transfer();
}
