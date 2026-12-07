/*
 * usart.c —— USART2 初始化与阻塞发送（标准外设库）
 *
 * 115200 8N1，无硬件流控；接收中断在 AppComm_Init() 里打开。
 */

#include "usart.h"

void MX_USART2_Init(void)
{
    GPIO_InitTypeDef gpio;
    USART_InitTypeDef uart;

    RCC_APB2PeriphClockCmd(RCC_APB2Periph_GPIOA, ENABLE);
    RCC_APB1PeriphClockCmd(RCC_APB1Periph_USART2, ENABLE);

    gpio.GPIO_Pin = GPIO_Pin_2;             /* TX 复用推挽 */
    gpio.GPIO_Mode = GPIO_Mode_AF_PP;
    gpio.GPIO_Speed = GPIO_Speed_50MHz;
    GPIO_Init(GPIOA, &gpio);

    gpio.GPIO_Pin = GPIO_Pin_3;             /* RX 浮空输入 */
    gpio.GPIO_Mode = GPIO_Mode_IN_FLOATING;
    GPIO_Init(GPIOA, &gpio);

    USART_DeInit(USART2);
    USART_StructInit(&uart);
    uart.USART_BaudRate = 115200u;
    uart.USART_WordLength = USART_WordLength_8b;
    uart.USART_StopBits = USART_StopBits_1;
    uart.USART_Parity = USART_Parity_No;
    uart.USART_HardwareFlowControl = USART_HardwareFlowControl_None;
    uart.USART_Mode = USART_Mode_Rx | USART_Mode_Tx;
    USART_Init(USART2, &uart);
    USART_Cmd(USART2, ENABLE);
}

uint8_t USART2_Send(const uint8_t *data, uint16_t len, uint32_t timeout_ms)
{
    uint16_t i;
    uint32_t start = BSP_Millis();

    if (data == 0) return 0u;
    for (i = 0u; i < len; ++i) {
        while (USART_GetFlagStatus(USART2, USART_FLAG_TXE) == RESET) {
            if ((BSP_Millis() - start) >= timeout_ms) return 0u;
        }
        USART_SendData(USART2, data[i]);
    }
    while (USART_GetFlagStatus(USART2, USART_FLAG_TC) == RESET) {
        if ((BSP_Millis() - start) >= timeout_ms) return 0u;
    }
    return 1u;
}
