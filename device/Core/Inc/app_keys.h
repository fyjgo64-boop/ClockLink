/*
 * app_keys.h —— 6 个按键的扫描 / 消抖 / 事件队列
 *
 * 硬件：PB0、PB1、PB5、PB6、PB7、PB11，按下接地，内部上拉。
 * 面板按键名 K1~K6；原理图位号 SW2~SW7：SW2=K1、SW3=K2、SW4=K3、SW5=K4、SW6=K5、SW7=K6。
 * 引脚：K1=PB0  K2=PB5  K3=PB1  K4=PB11  K5=PB7  K6=PB6
 * 表在 app_keys.c 的 KEY_PINS；用 app_comm 的 KEYS 命令可打印当前按下的键，
 * bit0=K1 … bit5=K6，按实物顺序核对后再改这张表。
 */

#ifndef APP_KEYS_H
#define APP_KEYS_H

#include "local_core.h"

void AppKeys_Init(void);

/* Scan every 10 ms. K1 emits a short event on release or one long event. */
void AppKeys_Scan(uint32_t now_ms);

/* 取出一个消抖后的“按下”事件；返回 1 表示有事件。 */
uint8_t AppKeys_Pop(LocalKey *key);

/* 当前稳定按下的位图，bit0=K1 ... bit5=K6；用于 KEYS 诊断命令。 */
uint8_t AppKeys_RawMask(void);

uint8_t AppKeys_PressedMask(void);  /* New debounced presses. */
/* One held K3/K4 step, armed by a fresh press in the current edit field. */
uint8_t AppKeys_RepeatAdjust(uint32_t now_ms, uint8_t enabled, LocalKey *key);
void AppKeys_ConsumeHeld(void);

#endif /* APP_KEYS_H */
