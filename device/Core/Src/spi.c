/*
 * spi.c —— SPI2（PB13/PB14/PB15）主模式，软件片选
 *
 * 与 HAL 版一致：模式 0、8 位、MSB first、NSS 软件。上电默认 /2（36 MHz），
 * W25Q_Init() 会把预分频改成 /8（9 MHz）以匹配原调试通过的速率。
 */

#include "spi.h"

static uint8_t spi_wait_flag(uint16_t flag, uint32_t timeout_ms)
{
    uint32_t start = BSP_Millis();
    while (SPI_I2S_GetFlagStatus(SPI2, flag) == RESET) {
        if ((BSP_Millis() - start) >= timeout_ms) return 0u;
    }
    return 1u;
}

void MX_SPI2_Init(void)
{
    GPIO_InitTypeDef gpio;
    SPI_InitTypeDef spi;

    RCC_APB2PeriphClockCmd(RCC_APB2Periph_GPIOB, ENABLE);
    RCC_APB1PeriphClockCmd(RCC_APB1Periph_SPI2, ENABLE);

    /* SCK / MOSI 复用推挽；MISO 浮空输入。 */
    gpio.GPIO_Pin = GPIO_Pin_13 | GPIO_Pin_15;
    gpio.GPIO_Mode = GPIO_Mode_AF_PP;
    gpio.GPIO_Speed = GPIO_Speed_50MHz;
    GPIO_Init(GPIOB, &gpio);

    gpio.GPIO_Pin = GPIO_Pin_14;
    gpio.GPIO_Mode = GPIO_Mode_IN_FLOATING;
    GPIO_Init(GPIOB, &gpio);

    SPI_I2S_DeInit(SPI2);
    SPI_StructInit(&spi);
    spi.SPI_Direction = SPI_Direction_2Lines_FullDuplex;
    spi.SPI_Mode = SPI_Mode_Master;
    spi.SPI_DataSize = SPI_DataSize_8b;
    spi.SPI_CPOL = SPI_CPOL_Low;
    spi.SPI_CPHA = SPI_CPHA_1Edge;
    spi.SPI_NSS = SPI_NSS_Soft;
    spi.SPI_BaudRatePrescaler = SPI_BaudRatePrescaler_2;
    spi.SPI_FirstBit = SPI_FirstBit_MSB;
    spi.SPI_CRCPolynomial = 10u;
    SPI_Init(SPI2, &spi);
    SPI_Cmd(SPI2, ENABLE);
}

void SPI2_SetPrescaler(uint16_t prescaler)
{
    SPI_Cmd(SPI2, DISABLE);
    SPI2->CR1 = (uint16_t)((SPI2->CR1 & (uint16_t)~SPI_CR1_BR) | prescaler);
    SPI_Cmd(SPI2, ENABLE);
}

uint8_t SPI2_Transmit(const uint8_t *data, uint16_t len, uint32_t timeout_ms)
{
    uint16_t i;
    volatile uint16_t flush;

    if (data == 0) return 0u;
    for (i = 0u; i < len; ++i) {
        if (!spi_wait_flag(SPI_I2S_FLAG_TXE, timeout_ms)) return 0u;
        SPI_I2S_SendData(SPI2, data[i]);
    }
    if (!spi_wait_flag(SPI_I2S_FLAG_TXE, timeout_ms)) return 0u;
    {
        uint32_t start = BSP_Millis();
        while (SPI_I2S_GetFlagStatus(SPI2, SPI_I2S_FLAG_BSY) != RESET) {
            if ((BSP_Millis() - start) >= timeout_ms) return 0u;
        }
    }
    flush = SPI_I2S_ReceiveData(SPI2);   /* 清掉接收缓冲区，避免 OVR */
    (void)flush;
    return 1u;
}

uint8_t SPI2_TransmitReceive(const uint8_t *tx, uint8_t *rx, uint16_t len,
                             uint32_t timeout_ms)
{
    uint16_t i;

    if (tx == 0 || rx == 0) return 0u;
    for (i = 0u; i < len; ++i) {
        if (!spi_wait_flag(SPI_I2S_FLAG_TXE, timeout_ms)) return 0u;
        SPI_I2S_SendData(SPI2, tx[i]);
        if (!spi_wait_flag(SPI_I2S_FLAG_RXNE, timeout_ms)) return 0u;
        rx[i] = (uint8_t)SPI_I2S_ReceiveData(SPI2);
    }
    return 1u;
}
