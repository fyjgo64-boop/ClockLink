/**
  ******************************************************************************
  * @file    ds18b20.h
  * @brief   DS18B20 单总线温度传感器驱动
  * @note    接线：DQ = PA8（开漏 + 上拉），板上 R6 4.7k 已做外部上拉。
  ******************************************************************************
  */
#ifndef __DS18B20_H
#define __DS18B20_H

#ifdef __cplusplus
extern "C" {
#endif

#include "main.h"

#define DS18B20_CMD_SKIP_ROM     0xCC
#define DS18B20_CMD_CONVERT_T    0x44
#define DS18B20_CMD_READ_SCRATCH 0xBE

/* 返回 1 = 总线上有器件应答 */
uint8_t DS18B20_Reset(void);

/* 发起一次温度转换（12 位，最长 750ms） */
uint8_t DS18B20_StartConvert(void);

/* 读温度，单位 0.1℃。返回 1 = 成功且 CRC 正确 */
uint8_t DS18B20_ReadTemp(int16_t *temp_x10);

/* 一步到位：转换 + 等待 + 读取（阻塞约 800ms） */
uint8_t DS18B20_ReadTempBlocking(int16_t *temp_x10);

#ifdef __cplusplus
}
#endif

#endif /* __DS18B20_H */
