/*
 * stm32f10x_it.c —— 异常与 SysTick 中断（标准外设库版）
 *
 * SVC/PendSV/SysTick 的入口由 FreeRTOS 的 RVDS/ARM_CM3 端口提供：
 *   - SVC_Handler / PendSV_Handler 由 port.c 定义
 *   - SysTick_Handler 由这里实现：先累加板级毫秒计数，再交给 FreeRTOS
 * I2C1/DMA 采用任务轮询方式，不占用中断；USART2 中断在 app_comm.c。
 */

#include "main.h"
#include "FreeRTOS.h"
#include "task.h"
#include "app_buzzer.h"

void NMI_Handler(void)
{
    while (1) {
    }
}

void HardFault_Handler(void)
{
    Error_Handler();
}

void MemManage_Handler(void)
{
    while (1) {
    }
}

void BusFault_Handler(void)
{
    while (1) {
    }
}

void UsageFault_Handler(void)
{
    while (1) {
    }
}

void DebugMon_Handler(void)
{
}

void SysTick_Handler(void)
{
    /* 清 COUNTFLAG，避免 CMSIS-RTOS 计时抖动（与 HAL 版一致）。 */
#if (configUSE_TICKLESS_IDLE == 0)
    (void)SysTick->CTRL;
#endif
    BSP_TickInc();
#if (INCLUDE_xTaskGetSchedulerState == 1)
    if (xTaskGetSchedulerState() != taskSCHEDULER_NOT_STARTED) {
#endif
        xPortSysTickHandler();
#if (INCLUDE_xTaskGetSchedulerState == 1)
    }
#endif
}

/* TIM2 更新中断：走秒咔哒的四段脉冲在这里接力（HAL 版放在 stm32f1xx_it.c）。 */
void TIM2_IRQHandler(void)
{
    Buzzer_ClickIRQ();
}
