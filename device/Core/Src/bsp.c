/*
 * bsp.c —— 板级基础服务（毫秒计时、毫秒忙等）
 *
 * HAL 版用 HAL_GetTick()/HAL_Delay()；标准库版由 main.h 里的兼容宏
 * 映射到这两个函数。SysTick 的 1 ms 中断（stm32f10x_it.c）调用
 * BSP_TickInc()，调度器启动前后都能获得单调递增的毫秒数。
 */

#include "main.h"
#include "bsp_delay.h"

static volatile uint32_t s_ms;

uint32_t BSP_Millis(void)
{
    return s_ms;
}

void BSP_TickInc(void)
{
    ++s_ms;
}

void BSP_DelayMs(uint32_t ms)
{
    BSP_DelayInit();
    while (ms-- != 0u) {
        BSP_DelayUs(1000u);
    }
}
