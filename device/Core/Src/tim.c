/*
 * tim.c —— TIM2 基础配置（PA0 = TIM2_CH1，无源蜂鸣器）
 *
 * 标准外设库版本，寄存器级配置与 HAL 版 tim.c 逐项一致：
 *   72 MHz / (71+1) = 1 MHz 计数时钟，上电 ARR = 249（4 kHz 方波），
 *   CH1 先按 PWM1 输出、占空比 0（静音），走秒咔哒的 PWM2 单脉冲由
 *   app_buzzer.c 在运行时改写 CCMR1/CCER/CR1。
 *
 * TIM2 更新中断只续发短脉冲。优先级高于 FreeRTOS 调用阈值，避免任务临界区拉长脉冲间隔。
 */

#include "tim.h"
#include "main.h"
#include "FreeRTOS.h"

void MX_TIM2_Init(void)
{
    GPIO_InitTypeDef gpio;
    NVIC_InitTypeDef nvic;

    RCC_APB2PeriphClockCmd(RCC_APB2Periph_GPIOA, ENABLE);
    RCC_APB1PeriphClockCmd(RCC_APB1Periph_TIM2, ENABLE);

    /* PA0 交给 TIM2_CH1（复用推挽） */
    gpio.GPIO_Pin = GPIO_Pin_0;
    gpio.GPIO_Mode = GPIO_Mode_AF_PP;
    gpio.GPIO_Speed = GPIO_Speed_50MHz;
    GPIO_Init(GPIOA, &gpio);

    TIM2->PSC = 71u;                          /* 1 MHz 计数 */
    TIM2->ARR = 249u;                         /* 4 kHz 载波 */
    TIM2->CCR1 = 0u;                          /* 占空比 0 = 静音 */
    TIM2->CCMR1 = TIM_OCMode_PWM1 | TIM_CCMR1_OC1PE;
    TIM2->EGR = TIM_EGR_UG;                   /* 立刻装载 PSC/ARR */
    TIM2->CCER = TIM_CCER_CC1E;
    TIM2->CR1 = TIM_CR1_CEN;

    nvic.NVIC_IRQChannel = TIM2_IRQn;
    nvic.NVIC_IRQChannelPreemptionPriority = configLIBRARY_MAX_SYSCALL_INTERRUPT_PRIORITY - 1u;
    nvic.NVIC_IRQChannelSubPriority = 0u;
    nvic.NVIC_IRQChannelCmd = ENABLE;
    NVIC_Init(&nvic);
}
