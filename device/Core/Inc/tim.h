/*
 * tim.h —— TIM2 初始化（PA0 = TIM2_CH1，蜂鸣器）
 *
 * 基础时基与引脚复用在这里配置；AppBuzzer 的 Buzzer_Init() 再把通道
 * 切成 PWM1 并按音高改 ARR/CCR（与 HAL 版的分工一致）。
 */

#ifndef __TIM_H__
#define __TIM_H__

#ifdef __cplusplus
extern "C" {
#endif

#include "main.h"

void MX_TIM2_Init(void);

#ifdef __cplusplus
}
#endif

#endif /* __TIM_H__ */
