/*
 * app_status_led.c —— PA7（LED1）硬件 PWM 调光（TIM3_CH2）
 *
 * PA7 的默认复用功能就是 TIM3_CH2，所以直接用它做硬件 PWM：
 *   72 MHz / (71+1) = 1 MHz 计数，ARR = 999 -> 1 kHz 载波，CCR2 = 0~1000 就是占空比。
 * 载波 1 kHz 远高于人眼闪烁阈值，占空比从 0 变到 1000 就是连续的明暗渐变，
 * 主任务每 10 ms 调一次 CCR2 就得到 3 秒一轮的呼吸效果。
 *
 * 注：早期版本用 TIM3 定时中断做软件 PWM，实测在板上不生效，改为硬件通道后
 * 不依赖任何中断，只要寄存器写对了就一定有输出。
 */

#include "main.h"
#include "app_status_led.h"

#define LED_PWM_STEPS 1000u

void StatusLed_Init(void)
{
    GPIO_InitTypeDef gpio;

    /* PA7 交给 TIM3_CH2（AF 推挽），gpio.c 里原本是普通输出 */
    RCC_APB2PeriphClockCmd(RCC_APB2Periph_GPIOA, ENABLE);
    gpio.GPIO_Pin = LED_1_Pin;
    gpio.GPIO_Mode = GPIO_Mode_AF_PP;
    gpio.GPIO_Speed = GPIO_Speed_50MHz;
    GPIO_Init(LED_1_GPIO_Port, &gpio);

    RCC_APB1PeriphClockCmd(RCC_APB1Periph_TIM3, ENABLE);
    TIM3->PSC = 72u - 1u;             /* 1 MHz */
    TIM3->ARR = LED_PWM_STEPS - 1u;   /* 1 kHz */
    TIM3->CCR2 = 0u;

    /*
     * CH2 配成 PWM1 输出。
     * 注意位域：CCMR1 里 CH2 的 OC2M 在 bit12-14（不是 bit8-10，那是 CC2S/OC2FE，
     * 写错会把这个通道变成输入捕获，引脚就完全没有输出了）。
     */
    {
        uint32_t ccmr = TIM3->CCMR1;
        ccmr &= ~(TIM_CCMR1_OC2M | TIM_CCMR1_CC2S);
        ccmr |= (uint32_t)(6u << 12);                   /* 110 = PWM mode 1 */
        ccmr |= TIM_CCMR1_OC2PE;                        /* CCR2 预装载 */
        TIM3->CCMR1 = ccmr;
    }
    TIM3->CCER |= TIM_CCER_CC2E;

    TIM3->CNT = 0u;
    TIM3->CR1 = (uint32_t)(TIM_CR1_ARPE | TIM_CR1_CEN);
    TIM3->EGR = TIM_EGR_UG;           /* 立刻把 PSC/ARR 装进影子寄存器 */
    TIM3->SR = 0u;

    HAL_GPIO_WritePin(LED_2_GPIO_Port, LED_2_Pin, GPIO_PIN_RESET);   /* 闹钟灯先灭 */
}

void StatusLed_SetDuty(uint16_t duty)
{
    TIM3->CCR2 = (uint32_t)(duty > LED_PWM_STEPS ? LED_PWM_STEPS : duty);
}
