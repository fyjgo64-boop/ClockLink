/*
 * main.c —— ClockLink 标准外设库版主程序
 *
 * 启动流程与 HAL 版一一对应：
 *   系统时钟 72 MHz（HSE 8MHz × 9）→ NVIC 分组 → 毫秒时基
 *   → GPIO / TIM2 / USART2 / I2C1 / SPI2 → 应用初始化
 *   → CMSIS-RTOS2（FreeRTOS）启动，任务逻辑在 freertos.c 中保持不变。
 *
 * 【重要】时钟必须显式配到 72 MHz：
 *   标准库 system_stm32f10x.c 的 SetSysClockTo72() 也会做同样的事，但它等 HSE
 *   起振只用 HSE_STARTUP_TIMEOUT(0x0500) 次循环（约 1ms），对本板 8MHz 晶振偏短；
 *   一旦超时就**静默**留在 HSI 8MHz。实测本板就是这样：RCC_CFGR=0、FLASH 0 等待
 *   周期，SysTick 仍按 72000 装载却只有 8MHz 主频 → 节拍变成 9ms，FreeRTOS 所有
 *   延时慢 9 倍，界面看起来"极卡"。所以这里自己做一遍，且把起振等待放宽到约 100ms。
 */

#include "main.h"
#include "FreeRTOS.h"
#include "task.h"
#include "cmsis_os.h"

#include "bsp_delay.h"
#include "gpio.h"
#include "i2c.h"
#include "spi.h"
#include "tim.h"
#include "usart.h"

#include "app_comm.h"
#include "app_local.h"

void MX_FREERTOS_Init(void);

/* ------------------------------------------------------------------------- */
/* 系统时钟：HSE 8MHz → PLL ×9 → SYSCLK/HCLK 72MHz，PCLK1 36MHz，PCLK2 72MHz    */
/* 返回 1 表示成功跑到 72MHz，0 表示 HSE 没起来、退回 HSI 8MHz。               */
/* ------------------------------------------------------------------------- */
static uint8_t SystemClock_Config(void)
{
    volatile uint32_t timeout;
    uint8_t ok72;

    RCC_DeInit();                       /* 复位到 HSI 8MHz，清掉全部分频/时钟源 */

    /* 1) 打开 HSE 并等待起振：约 100 ms 超时（宁可多等，也不能静默降频） */
    RCC_HSEConfig(RCC_HSE_ON);
    timeout = 0x00100000u;
    while ((RCC_GetFlagStatus(RCC_FLAG_HSERDY) == RESET) && (--timeout != 0u)) {
    }
    if (RCC_GetFlagStatus(RCC_FLAG_HSERDY) == RESET) {
        SystemCoreClockUpdate();        /* 承认现实：跑 8MHz HSI */
        return 0u;
    }

    /* 2) Flash：72 MHz 需要 2 个等待周期，并打开预取缓冲。
          等价于 SPL 的 FLASH_PrefetchBufferCmd(ENABLE) + FLASH_SetLatency(FLASH_Latency_2)，
          这里直接写 ACR，免得为了两行代码再把 stm32f10x_flash.c 拉进工程。
          必须在切到 72MHz **之前** 设置，否则会取指错误直接跑飞。 */
    FLASH->ACR = (FLASH->ACR & ~FLASH_ACR_LATENCY) | FLASH_ACR_LATENCY_2 | FLASH_ACR_PRFTBE;

    /* 3) 总线分频：HCLK=72M，PCLK2=72M（APB2），PCLK1=36M（APB1：I2C1/USART2） */
    RCC_HCLKConfig(RCC_SYSCLK_Div1);
    RCC_PCLK2Config(RCC_HCLK_Div1);
    RCC_PCLK1Config(RCC_HCLK_Div2);

    /* 4) PLL = HSE × 9 = 72 MHz */
    RCC_PLLConfig(RCC_PLLSource_HSE_Div1, RCC_PLLMul_9);
    RCC_PLLCmd(ENABLE);
    timeout = 0x00040000u;
    while ((RCC_GetFlagStatus(RCC_FLAG_PLLRDY) == RESET) && (--timeout != 0u)) {
    }
    if (RCC_GetFlagStatus(RCC_FLAG_PLLRDY) == RESET) {
        RCC_PLLCmd(DISABLE);
        SystemCoreClockUpdate();
        return 0u;
    }

    /* 5) 切换系统时钟到 PLL，并确认真的切过去了 */
    RCC_SYSCLKConfig(RCC_SYSCLKSource_PLLCLK);
    timeout = 0x00040000u;
    while ((RCC_GetSYSCLKSource() != 0x08u) && (--timeout != 0u)) {
    }
    ok72 = (RCC_GetSYSCLKSource() == 0x08u) ? 1u : 0u;

    /* 6) 让 SystemCoreClock 反映真实频率：SysTick、DWT 延时、串口波特率、
          I2C 的 FREQ/CCR/TRISE 全部依赖它 */
    SystemCoreClockUpdate();
    return ok72;
}

int main(void)
{
    /* 先把主频拉到 72MHz，再配 NVIC / 时基 / 外设（顺序不能反：
       外设时钟与波特率计算都依赖真实主频）。 */
    (void)SystemClock_Config();

    /* HAL_Init() 的等价物：4 位抢占优先级 + 1 ms SysTick。 */
    NVIC_PriorityGroupConfig(NVIC_PriorityGroup_4);
    BSP_DelayInit();
    if (SysTick_Config(SystemCoreClock / 1000u) != 0u) Error_Handler();

    MX_GPIO_Init();
    MX_TIM2_Init();
    MX_USART2_Init();
    MX_I2C1_Init();
    MX_SPI2_Init();

    AppLocal_Init();
    AppComm_Init();       /* USART2 接收中断在调度器启动前就绪 */

    osKernelInitialize();
    MX_FREERTOS_Init();
    osKernelStart();

    for (;;) {
    }
}

void Error_Handler(void)
{
    __disable_irq();
    if (__HAL_RCC_TIM2_IS_CLK_ENABLED()) {
        TIM2->CCR1 = 0u;              /* 先把蜂鸣器静音，再停机 */
    }
    for (;;) {
    }
}
