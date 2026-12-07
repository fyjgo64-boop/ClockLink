/*
 * gpio.c —— 板上 GPIO 初始化（标准外设库）
 *
 * 与 HAL 版 mx gpio 配置逐项对应：
 *   PA4/PA6  DS1302 CE/SCLK      推挽输出
 *   PA5      DS1302 IO           开漏输出（外部 4.7 k 上拉）
 *   PA7      LED1                TIM3_CH2 复用推挽（由 app_status_led.c 切换）
 *   PA8      DS18B20 DQ          开漏输出（外部 4.7 k 上拉）
 *   PB10     LED2                推挽输出
 *   PB12     W25Q16 /CS          推挽输出，默认高
 *   PB0/1/5/6/7/11  六个按键      上拉输入
 *   PA0      TIM2_CH1 蜂鸣器      复用推挽（由 tim.c 配置）
 *   PB8/PB9  I2C1 SCL/SDA         复用开漏 + I2C1 重映射（由 i2c.c 配置）
 *   PB13/14/15 SPI2               由 spi.c 配置
 *   PA2/PA3  USART2               由 usart.c 配置
 */

#include "gpio.h"

void MX_GPIO_Init(void)
{
    GPIO_InitTypeDef gpio;

    RCC_APB2PeriphClockCmd(RCC_APB2Periph_GPIOA | RCC_APB2Periph_GPIOB |
                           RCC_APB2Periph_AFIO, ENABLE);

    /* 先给出安全电平：CS 拉高、CE/SCLK 低、数据线释放为高。 */
    GPIO_SetBits(GPIOB, W25Q_CS_Pin);
    GPIO_ResetBits(GPIOA, DS1302_CE_Pin | DS1302_SCLK_Pin | LED_1_Pin);
    GPIO_SetBits(GPIOA, DS1302_IO_Pin | DS18B20_DQ_Pin);
    GPIO_ResetBits(GPIOB, LED_2_Pin);

    /* DS1302 CE / SCLK：推挽输出 */
    gpio.GPIO_Pin = DS1302_CE_Pin | DS1302_SCLK_Pin;
    gpio.GPIO_Mode = GPIO_Mode_Out_PP;
    gpio.GPIO_Speed = GPIO_Speed_50MHz;
    GPIO_Init(GPIOA, &gpio);

    /* DS1302 IO / DS18B20 DQ：开漏输出，外部上拉 */
    gpio.GPIO_Pin = DS1302_IO_Pin | DS18B20_DQ_Pin;
    gpio.GPIO_Mode = GPIO_Mode_Out_OD;
    GPIO_Init(GPIOA, &gpio);

    /* LED1 先按普通输出，StatusLed_Init() 再切成 TIM3_CH2 复用 */
    gpio.GPIO_Pin = LED_1_Pin;
    gpio.GPIO_Mode = GPIO_Mode_Out_PP;
    GPIO_Init(GPIOA, &gpio);

    /* 六个按键：上拉输入，按下为低 */
    gpio.GPIO_Pin = GPIO_Pin_0 | GPIO_Pin_1 | GPIO_Pin_5 | GPIO_Pin_6 |
                    GPIO_Pin_7 | GPIO_Pin_11;
    gpio.GPIO_Mode = GPIO_Mode_IPU;
    GPIO_Init(GPIOB, &gpio);

    /* LED2 */
    gpio.GPIO_Pin = LED_2_Pin;
    gpio.GPIO_Mode = GPIO_Mode_Out_PP;
    GPIO_Init(GPIOB, &gpio);

    /* W25Q16 片选 */
    gpio.GPIO_Pin = W25Q_CS_Pin;
    gpio.GPIO_Mode = GPIO_Mode_Out_PP;
    GPIO_Init(GPIOB, &gpio);

    /* SWD 调试口保留，关闭 JTAG（与 HAL 版 MspInit 一致）。 */
    GPIO_PinRemapConfig(GPIO_Remap_SWJ_JTAGDisable, ENABLE);
}
