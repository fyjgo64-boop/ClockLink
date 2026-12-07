#ifndef APP_COMM_H
#define APP_COMM_H

#include <stdint.h>

/* 连续这么久没有收到有效命令，就当上位机已经断开（用于 PB10 的连接指示） */
#define APP_COMM_LINK_TIMEOUT_MS 5000u

/* USB Type-C -> CH32V203 DAPLink CDC -> USART2 PA2/PA3 -> STM32F103. */
void AppComm_Init(void);
void AppComm_Poll(void);

/* 最近 APP_COMM_LINK_TIMEOUT_MS 内收到过有效命令，返回 1。 */
uint8_t AppComm_Linked(uint32_t now_ms);

#endif
