/*
 * spi.h —— SPI2 主模式底层接口（标准外设库）
 *
 * W25Q16 接在 SPI2：PB13=SCK，PB14=MISO，PB15=MOSI，PB12=CS。
 * 片选由 w25q16.c 用 GPIO 控制，这里只负责总线收发。
 */

#ifndef __SPI_H__
#define __SPI_H__

#ifdef __cplusplus
extern "C" {
#endif

#include "main.h"

void MX_SPI2_Init(void);
void SPI2_SetPrescaler(uint16_t prescaler);

uint8_t SPI2_Transmit(const uint8_t *data, uint16_t len, uint32_t timeout_ms);
uint8_t SPI2_TransmitReceive(const uint8_t *tx, uint8_t *rx, uint16_t len,
                             uint32_t timeout_ms);

#ifdef __cplusplus
}
#endif

#endif /* __SPI_H__ */
