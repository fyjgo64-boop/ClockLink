/**
  ******************************************************************************
  * @file    ds18b20.c
  * @brief   DS18B20 单总线驱动实现
  * @note    标准速度时序（非 Overdrive）。DQ 开漏：写 1 = 释放总线，
  *          由上拉电阻拉高；读之前同样要先释放。
  ******************************************************************************
  */
#include "ds18b20.h"
#include "bsp_delay.h"

#define DQ_L()  HAL_GPIO_WritePin(DS18B20_DQ_GPIO_Port, DS18B20_DQ_Pin, GPIO_PIN_RESET)
#define DQ_H()  HAL_GPIO_WritePin(DS18B20_DQ_GPIO_Port, DS18B20_DQ_Pin, GPIO_PIN_SET)
#define DQ_R()  HAL_GPIO_ReadPin (DS18B20_DQ_GPIO_Port, DS18B20_DQ_Pin)

/* ---------------- CRC8 (Dallas/Maxim, 多项式 x^8+x^5+x^4+1) ---------------- */
static uint8_t OW_Crc8(const uint8_t *d, uint8_t n)
{
    uint8_t crc = 0;
    for (uint8_t i = 0; i < n; i++) {
        uint8_t b = d[i];
        for (uint8_t j = 0; j < 8; j++) {
            uint8_t mix = (uint8_t)((crc ^ b) & 0x01);
            crc >>= 1;
            if (mix) crc ^= 0x8C;
            b >>= 1;
        }
    }
    return crc;
}

/* ---------------- 时隙 ---------------- */
static void OW_WriteBit(uint8_t b)
{
    DQ_L();
    if (b) {
        BSP_DelayUs(2);
        DQ_H();
        BSP_DelayUs(60);
    } else {
        BSP_DelayUs(60);
        DQ_H();
        BSP_DelayUs(2);
    }
}

static void OW_WriteByte(uint8_t v)
{
    for (uint8_t i = 0; i < 8; i++) {
        OW_WriteBit((uint8_t)(v & 0x01));
        v >>= 1;
    }
}

static uint8_t OW_ReadBit(void)
{
    uint8_t b;
    DQ_L();
    BSP_DelayUs(2);
    DQ_H();                 /* 释放，由上拉拉高 */
    BSP_DelayUs(10);        /* 必须在下降沿后 15us 内采样 */
    b = (DQ_R() == GPIO_PIN_SET) ? 1 : 0;
    BSP_DelayUs(50);
    return b;
}

static uint8_t OW_ReadByte(void)
{
    uint8_t v = 0;
    for (uint8_t i = 0; i < 8; i++) {
        v >>= 1;
        if (OW_ReadBit()) v |= 0x80;
    }
    return v;
}

/* ---------------- 对外接口 ---------------- */
uint8_t DS18B20_Reset(void)
{
    uint8_t present;

    BSP_DelayInit();

    DQ_L();
    BSP_DelayUs(750);       /* 复位脉冲 480~960us */
    DQ_H();
    BSP_DelayUs(70);        /* 等 15~60us 后采样应答 */
    present = (DQ_R() == GPIO_PIN_RESET) ? 1 : 0;
    BSP_DelayUs(430);       /* 走完整个时隙 */
    return present;
}

uint8_t DS18B20_StartConvert(void)
{
    if (!DS18B20_Reset()) return 0;
    OW_WriteByte(DS18B20_CMD_SKIP_ROM);
    OW_WriteByte(DS18B20_CMD_CONVERT_T);
    return 1;
}

uint8_t DS18B20_ReadTemp(int16_t *temp_x10)
{
    uint8_t sp[9];
    int16_t raw;

    if (!DS18B20_Reset()) return 0;
    OW_WriteByte(DS18B20_CMD_SKIP_ROM);
    OW_WriteByte(DS18B20_CMD_READ_SCRATCH);

    for (uint8_t i = 0; i < 9; i++) sp[i] = OW_ReadByte();

    if (OW_Crc8(sp, 8) != sp[8]) return 0;      /* 校验失败：总线干扰或没接 */

    raw = (int16_t)(((uint16_t)sp[1] << 8) | sp[0]);

    /* 12 位分辨率：1 LSB = 0.0625℃，换算成 0.1℃ 单位 */
    *temp_x10 = (int16_t)(((int32_t)raw * 625) / 1000);
    return 1;
}

uint8_t DS18B20_ReadTempBlocking(int16_t *temp_x10)
{
    if (!DS18B20_StartConvert()) return 0;
    BSP_DelayUs(750000);                    /* 12 位最长 750ms */
    return DS18B20_ReadTemp(temp_x10);
}
