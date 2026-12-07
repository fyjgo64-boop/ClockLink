/*
 * usart.h —— USART2（PA2=TX, PA3=RX）底层接口（标准外设库）
 *
 * 协议帧的组帧/解析仍在 app_comm.c；这里只提供初始化和阻塞发送。
 * 接收使用 RXNE 中断，每字节进环形缓冲区（见 app_comm.c 的 USART2_IRQHandler）。
 */

#ifndef __USART_H__
#define __USART_H__

#ifdef __cplusplus
extern "C" {
#endif

#include "main.h"

void MX_USART2_Init(void);
uint8_t USART2_Send(const uint8_t *data, uint16_t len, uint32_t timeout_ms);

#ifdef __cplusplus
}
#endif

#endif /* __USART_H__ */
