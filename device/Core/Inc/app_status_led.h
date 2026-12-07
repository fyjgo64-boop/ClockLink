/*
 * app_status_led.h —— PA7（LED1）状态灯：慢闪 / 呼吸
 *
 * PA7 默认复用功能是 TIM3_CH2，直接做硬件 PWM：
 *   72MHz / 72 = 1MHz，ARR = 999 -> 1 kHz 载波，CCR2 = 0~1000 调亮度。
 * 主任务每 10 ms 给一个目标占空比，硬件负责输出，不占用中断。
 */

#ifndef APP_STATUS_LED_H
#define APP_STATUS_LED_H

#include <stdint.h>

/* 配置 TIM3_CH2 硬件 PWM（PA7），并把闹钟灯 PB10 置灭。 */
void StatusLed_Init(void);

/* 设置亮度：0 = 全灭，1000 = 全亮（呼吸/慢闪都由调用方给出占空比）。 */
void StatusLed_SetDuty(uint16_t duty);

#endif /* APP_STATUS_LED_H */
