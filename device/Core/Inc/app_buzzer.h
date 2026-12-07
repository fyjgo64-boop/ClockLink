/*
 * app_buzzer.h —— PA0 / TIM2_CH1 无源蜂鸣器（MLT-5020，4 kHz）
 *
 * MLT-5020 是无源器件，靠外部方波驱动。原理图：PA0 -> R12 1k -> Q1 栅极
 * （BSS123NH6327 低边开关，R11 10k 下拉），蜂鸣器接 3.3V 与漏极之间，
 * D1 B5817WS 续流。PA0 高电平 = 导通 = 发声。
 *
 * TIM2 的 1 MHz 计数时钟同时用于持续音的 PWM 和走秒咔嗒的短脉冲。
 */

#ifndef APP_BUZZER_H
#define APP_BUZZER_H

#include <stdint.h>

#define BUZZER_TONE_COUNT 3u

void Buzzer_Init(void);
void Buzzer_Start(uint32_t now_ms, uint8_t tone);
void Buzzer_Stop(void);

/* 本地任务每 10 ms 推进响铃、开机音、整点报时和走秒触发。 */
void Buzzer_Tick(uint32_t now_ms, uint8_t ringing, uint8_t sound,
                 uint8_t minute, uint8_t second, uint32_t second_at_ms);
/* TIM2 更新中断只续发走秒咔嗒的后续脉冲。 */
void Buzzer_ClickIRQ(void);
/* 整点报时的载波音高。 */
uint16_t Buzzer_ClockToneAt(uint8_t sound, uint8_t minute, uint8_t second, uint32_t elapsed_ms);

/*
 * 响铃节奏（纯函数，无 HAL 依赖，可在 PC 上直接测）：
 *   0 ~ 10 s ：急促，响 200 ms / 停 200 ms（400 ms 一循环）
 *  10 s 以后 ：放缓，响 500 ms / 停 700 ms（1200 ms 一循环，相位从 10 s 重新起算）
 * 返回 1 表示该时刻应当发声。
 */
uint8_t Buzzer_PatternOn(uint32_t elapsed_ms);
uint16_t Buzzer_RingToneAt(uint8_t tone, uint32_t elapsed_ms);

/*
 * 开机音乐：上电后播一段短琶音，不阻塞启动，串口/闹钟响铃会抢占它。
 * 传入 HAL_GetTick() 的时刻作为起点。
 */
void Buzzer_PlayBoot(uint32_t now_ms);

/* 开机音乐在 elapsed_ms 时刻的音高（Hz）；0 = 静音（休止或已播完）。纯函数。 */
uint16_t Buzzer_BootToneAt(uint32_t elapsed_ms);

#endif /* APP_BUZZER_H */
