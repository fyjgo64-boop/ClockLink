/**
  ******************************************************************************
  * @file    bsp_delay.c
  * @brief   微秒级延时实现
  * @note    用 Cortex-M3 的 DWT 周期计数器，72 MHz 下不用校准。
  *          多个驱动共用，重复调用 Init 是安全的。
  ******************************************************************************
  */
#include "bsp_delay.h"

/* SPL V3.5 ? core_cm3.h ?? DWT ??,????????????????? */
#if !defined(DWT_BASE)
typedef struct {
    __IO uint32_t CTRL;
    __IO uint32_t CYCCNT;
} DWT_Type;
#define DWT_BASE  (0xE0001000UL)
#define DWT       ((DWT_Type *)DWT_BASE)
#ifndef DWT_CTRL_CYCCNTENA_Msk
#define DWT_CTRL_CYCCNTENA_Msk (1UL << 0)
#endif
#endif

static uint8_t s_ok = 0;

static inline void keep_cycle_counter_running(void)
{
    /* Debugger detach can clear TRCENA or disable the cycle counter. */
    if (!(CoreDebug->DEMCR & CoreDebug_DEMCR_TRCENA_Msk))
        CoreDebug->DEMCR |= CoreDebug_DEMCR_TRCENA_Msk;
    if (!(DWT->CTRL & DWT_CTRL_CYCCNTENA_Msk))
        DWT->CTRL |= DWT_CTRL_CYCCNTENA_Msk;
}

void BSP_DelayInit(void)
{
    if (s_ok) return;
    CoreDebug->DEMCR |= CoreDebug_DEMCR_TRCENA_Msk;
    DWT->CYCCNT = 0;
    DWT->CTRL  |= DWT_CTRL_CYCCNTENA_Msk;
    s_ok = (DWT->CTRL & DWT_CTRL_CYCCNTENA_Msk) ? 1 : 0;
}

void BSP_DelayUs(uint32_t us)
{
    if (us == 0) return;

    if (!s_ok) {                       /* DWT 不可用时退化成空转 */
        volatile uint32_t n = us * 12;
        while (n--) { }
        return;
    }

    {
        uint32_t ticks = us * (SystemCoreClock / 1000000U);
        keep_cycle_counter_running();
        uint32_t start = DWT->CYCCNT;
        while ((DWT->CYCCNT - start) < ticks)
            keep_cycle_counter_running();
    }
}
