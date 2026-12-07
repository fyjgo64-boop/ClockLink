/*
 * i2c.h —— I2C1 底层接口（标准外设库，阻塞式发送）
 *
 * OLED 驱动只需要这里的几个入口：
 *   - I2C1_WriteBlocking()  小段命令，阻塞发送
 *   - I2C1_StartWriteDMA()  整屏数据；名字沿用 HAL 版，实际在函数内一次发完
 *   - I2C1_PollDMA()        返回上一次发送结果（DONE / ERROR），供状态机使用
 *   - I2C1_Probe()          探测 SSD1306 的 0x78 / 0x7A 地址
 *   - I2C1_Recover()        总线异常时打 9 个时钟 + 复位外设并重新初始化
 *
 * 说明：这里刻意不用 I2C 中断和 DMA。F1 的硬件 I2C 事件标志（SB/ADDR/BTF）
 * 必须逐个按手册顺序清除，漏清一个就会中断风暴，CPU 被 ISR 占满导致黑屏。
 * 阻塞式发送的整屏耗时（400kHz 下约 25ms）与 DMA 完全相同，因为瓶颈是总线。
 */

#ifndef __I2C_H__
#define __I2C_H__

#ifdef __cplusplus
extern "C" {
#endif

#include "main.h"

#ifndef CLOCKLINK_OLED_I2C_HZ
#define CLOCKLINK_OLED_I2C_HZ 400000u
#endif

/* I2C1_PollDMA() 返回值 */
#define I2C1_DMA_BUSY   0u
#define I2C1_DMA_DONE   1u
#define I2C1_DMA_ERROR  2u

void MX_I2C1_Init(void);
void I2C1_Recover(void);

uint8_t I2C1_Probe(uint8_t addr8, uint32_t timeout_ms);
uint8_t I2C1_WriteBlocking(uint8_t addr8, uint8_t control,
                           const uint8_t *data, uint16_t len, uint32_t timeout_ms);

uint8_t I2C1_StartWriteDMA(uint8_t addr8, uint8_t control,
                           const uint8_t *data, uint16_t len);
uint8_t I2C1_PollDMA(void);

#ifdef __cplusplus
}
#endif

#endif /* __I2C_H__ */
