/*
 * main.h —— 标准外设库（SPL）版公共头文件
 *
 * 与 HAL 版保持相同的引脚名和应用层接口。应用层代码（app_*.c、local_core.c、
 * clock_assets.c 等）原样复用；这里提供少量 HAL 风格的兼容宏/内联函数，
 * 让按键、DS1302、DS18B20 这类只用到 GPIO 和毫秒计时的驱动无需改写。
 *
 * 硬件：STM32F103C8T6，HSE 8 MHz PLL 到 72 MHz（system_stm32f10x.c 默认配置）。
 */

#ifndef __MAIN_H
#define __MAIN_H

#ifdef __cplusplus
extern "C" {
#endif

#include "stm32f10x.h"
#include "stm32f10x_conf.h"

#include <stdint.h>

/* ---------------- 板上引脚映射（与 HAL 版一致） ---------------- */
#define DS1302_CE_Pin          GPIO_Pin_4
#define DS1302_CE_GPIO_Port    GPIOA
#define DS1302_IO_Pin          GPIO_Pin_5
#define DS1302_IO_GPIO_Port    GPIOA
#define DS1302_SCLK_Pin        GPIO_Pin_6
#define DS1302_SCLK_GPIO_Port  GPIOA
#define LED_1_Pin              GPIO_Pin_7
#define LED_1_GPIO_Port        GPIOA
#define LED_2_Pin              GPIO_Pin_10
#define LED_2_GPIO_Port        GPIOB
#define DS18B20_DQ_Pin         GPIO_Pin_8
#define DS18B20_DQ_GPIO_Port   GPIOA

#define W25Q_CS_GPIO_Port      GPIOB
#define W25Q_CS_Pin            GPIO_PIN_12

/* ---------------- HAL 风格兼容层（供原驱动/应用层原样复用） ---------------- */
/* HAL 用 GPIO_PIN_x，SPL 用 GPIO_Pin_x；为了不改应用层源码，这里做别名。 */
#define GPIO_PIN_0   GPIO_Pin_0
#define GPIO_PIN_1   GPIO_Pin_1
#define GPIO_PIN_2   GPIO_Pin_2
#define GPIO_PIN_3   GPIO_Pin_3
#define GPIO_PIN_4   GPIO_Pin_4
#define GPIO_PIN_5   GPIO_Pin_5
#define GPIO_PIN_6   GPIO_Pin_6
#define GPIO_PIN_7   GPIO_Pin_7
#define GPIO_PIN_8   GPIO_Pin_8
#define GPIO_PIN_9   GPIO_Pin_9
#define GPIO_PIN_10  GPIO_Pin_10
#define GPIO_PIN_11  GPIO_Pin_11
#define GPIO_PIN_12  GPIO_Pin_12
#define GPIO_PIN_13  GPIO_Pin_13
#define GPIO_PIN_14  GPIO_Pin_14
#define GPIO_PIN_15  GPIO_Pin_15

typedef enum {
    GPIO_PIN_RESET = 0,
    GPIO_PIN_SET = 1
} GPIO_PinState;

typedef enum {
    HAL_OK = 0,
    HAL_ERROR,
    HAL_BUSY,
    HAL_TIMEOUT
} HAL_StatusTypeDef;

static __inline void HAL_GPIO_WritePin(GPIO_TypeDef *GPIOx, uint16_t GPIO_Pin,
                                       GPIO_PinState PinState)
{
    GPIO_WriteBit(GPIOx, GPIO_Pin,
                  (PinState != GPIO_PIN_RESET) ? Bit_SET : Bit_RESET);
}

static __inline GPIO_PinState HAL_GPIO_ReadPin(GPIO_TypeDef *GPIOx, uint16_t GPIO_Pin)
{
    return (GPIO_ReadInputDataBit(GPIOx, GPIO_Pin) != 0u) ? GPIO_PIN_SET : GPIO_PIN_RESET;
}

/* 毫秒计时由 SysTick 维护（bsp.c），在 FreeRTOS 启动前后都可用。 */
uint32_t BSP_Millis(void);
void BSP_TickInc(void);
void BSP_DelayMs(uint32_t ms);

#define HAL_GetTick()   BSP_Millis()
#define HAL_Delay(ms)   BSP_DelayMs((uint32_t)(ms))

/* 仅供 main.c 的 Error_Handler 使用，等价于 HAL 的时钟使能查询。 */
#define __HAL_RCC_TIM2_IS_CLK_ENABLED() \
    ((RCC->APB1ENR & RCC_APB1ENR_TIM2EN) != 0u)

void Error_Handler(void);

#ifdef __cplusplus
}
#endif

#endif /* __MAIN_H */
