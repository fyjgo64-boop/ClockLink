/*
 * app_keys.c —— 6 键扫描 + 消抖 + 事件队列
 *
 * 每次扫描只采样一次。以时间戳处理 40ms 消抖和 K1 的短按、长按。
 * K6 用消抖后的电平控制帮助页，其余按键按边沿入队。
 */

#include "main.h"
#include "app_keys.h"

#include <string.h>

typedef struct {
    GPIO_TypeDef *port;
    uint16_t pin;
} KeyPin;

/*
 * 面板上的按键名字是 K1~K6（OLED 提示、上位机都用这个名字），
 * 原理图位号是 SW2~SW7，对应关系：SW2=K1、SW3=K2、SW4=K3、SW5=K4、SW6=K5、SW7=K6。
 *
 * 原理图（ZX-QC66-7.5TP，1/2 脚接地、3 脚接 GPIO、4 脚悬空，按下拉低）给出的
 * 开关到引脚对应：
 *   SW2=PB0  SW3=PB5  SW4=PB1  SW5=PB11  SW6=PB7  SW7=PB6
 *
 * 因此固件里的 K1..K6 与开关、引脚是：
 *   K1=SW2=PB0   K2=SW3=PB5   K3=SW4=PB1
 *   K4=SW5=PB11  K5=SW6=PB7   K6=SW7=PB6
 *
 * 换面板或重新焊接后，先用串口 KEYS 命令确认位图（bit0=K1 ... bit5=K6），再改这张表。
 */
static const KeyPin KEY_PINS[LOCAL_KEY_COUNT] = {
    { GPIOB, GPIO_PIN_0  },   /* K1 = SW2：调时/下一步/保存，长按恢复 RTC */
    { GPIOB, GPIO_PIN_5  },   /* K2 = SW3：切页 / 取消 */
    { GPIOB, GPIO_PIN_1  },   /* K3 = SW4：加 / 光标下移 */
    { GPIOB, GPIO_PIN_11 },   /* K4 = SW5：减 / 光标上移 */
    { GPIOB, GPIO_PIN_7  },   /* K5 = SW6：闹钟开 / 关 */
    { GPIOB, GPIO_PIN_6  }    /* K6 = SW7：按住帮助 */
};

#define KEY_QUEUE_SIZE 8u
#define KEY_DEBOUNCE_MS 40u
#define K1_HOLD_MS 900u
#define ADJUST_REPEAT_START_MS 400u
#define ADJUST_REPEAT_STEP_MS 180u
#define ADJUST_PLUS (1u << LOCAL_KEY_K3)
#define ADJUST_MINUS (1u << LOCAL_KEY_K4)

static uint8_t s_raw[LOCAL_KEY_COUNT];
static uint8_t s_stable[LOCAL_KEY_COUNT];
static volatile uint8_t s_mask;
static uint8_t s_pressed;
static uint32_t s_changed_at[LOCAL_KEY_COUNT], s_k1_down_at;
static uint8_t s_k1_consumed;
static uint8_t s_repeat_mask;
static uint16_t s_repeat_delay;
static uint32_t s_repeat_since;

static LocalKey s_queue[KEY_QUEUE_SIZE];
static uint8_t s_head;
static uint8_t s_tail;

static void key_push(LocalKey key)
{
    uint8_t next = (uint8_t)((s_head + 1u) % KEY_QUEUE_SIZE);
    if (next != s_tail) {
        s_queue[s_head] = key;
        s_head = next;
    }
    /* 队列满：丢弃最新事件，避免覆盖尚未处理的事件 */
}

void AppKeys_Init(void)
{
    (void)memset(s_raw, 0, sizeof(s_raw));
    (void)memset(s_stable, 0, sizeof(s_stable));
    (void)memset(s_changed_at, 0, sizeof(s_changed_at));
    s_mask = s_pressed = 0u;
    s_k1_consumed = 0u;
    s_repeat_mask = 0u;
    s_head = 0u;
    s_tail = 0u;
}

void AppKeys_Scan(uint32_t now_ms)
{
    uint8_t mask = 0u;
    uint8_t i;

    s_pressed = 0u;

    for (i = 0u; i < LOCAL_KEY_COUNT; ++i) {
        uint8_t down = (HAL_GPIO_ReadPin(KEY_PINS[i].port, KEY_PINS[i].pin) == GPIO_PIN_RESET)
                           ? 1u : 0u;

        if (down != s_raw[i]) {
            s_raw[i] = down;
            s_changed_at[i] = now_ms;
        }
        if (s_stable[i] != down && now_ms - s_changed_at[i] >= KEY_DEBOUNCE_MS) {
            s_stable[i] = down;
            if (down) {
                s_pressed |= (uint8_t)(1u << i);
                if (i == LOCAL_KEY_K1) {
                    s_k1_consumed = 0u;
                    s_k1_down_at = now_ms;
                } else if (i != LOCAL_KEY_K6) key_push((LocalKey)i);
            } else if (i == LOCAL_KEY_K1 && !s_k1_consumed) {
                key_push(LOCAL_KEY_K1);
            }
        }
        if (s_stable[i]) mask |= (uint8_t)(1u << i);
    }
    if (s_stable[LOCAL_KEY_K1] && s_raw[LOCAL_KEY_K1] && !s_k1_consumed &&
        now_ms - s_k1_down_at >= K1_HOLD_MS) {
        key_push(LOCAL_KEY_K1_HELD);
        s_k1_consumed = 1u;
    }

    s_mask = mask;
}

uint8_t AppKeys_Pop(LocalKey *key)
{
    if (key == 0 || s_tail == s_head) {
        return 0u;
    }
    *key = s_queue[s_tail];
    s_tail = (uint8_t)((s_tail + 1u) % KEY_QUEUE_SIZE);
    return 1u;
}

uint8_t AppKeys_RawMask(void)
{
    return s_mask;
}


uint8_t AppKeys_PressedMask(void) { return s_pressed; }

uint8_t AppKeys_RepeatAdjust(uint32_t now_ms, uint8_t enabled, LocalKey *key)
{
    uint8_t held = s_mask & (ADJUST_PLUS | ADJUST_MINUS);
    if (!enabled || (held != ADJUST_PLUS && held != ADJUST_MINUS)) {
        s_repeat_mask = 0u;
        return 0u;
    }
    if (s_pressed & held) {
        s_repeat_mask = held;
        s_repeat_since = now_ms;
        s_repeat_delay = ADJUST_REPEAT_START_MS;
        return 0u; /* The press event already supplied the first step. */
    }
    LocalKey adjust = held == ADJUST_PLUS ? LOCAL_KEY_K3 : LOCAL_KEY_K4;
    if (s_repeat_mask != held || !s_raw[adjust] || now_ms - s_repeat_since < s_repeat_delay)
        return 0u;

    *key = adjust;
    s_repeat_since = now_ms;
    s_repeat_delay = ADJUST_REPEAT_STEP_MS;
    return 1u;
}

void AppKeys_ConsumeHeld(void)
{
    if (s_stable[LOCAL_KEY_K1]) s_k1_consumed = 1u;
    s_repeat_mask = 0u;
    s_tail = s_head;
}
