/*
 * app_buzzer.c —— TIM2_CH1 PWM 无源蜂鸣器（MLT-5020，4 kHz）
 *
 * 电路：PA0 → R12 1k → Q1(BSS123NH6327) 栅极，R11 10k 下拉；Q1 漏极接
 *       BZ1 负极，BZ1 正极接 3.3V，D1(B5817WS) 跨接续流。PA0 高 = 发声。
 *
 * TIM2 为蜂鸣器独占。闹钟、整点报时和开机音使用 PWM1。
 * 走秒咔嗒用 PWM2 单脉冲模式，每个脉冲在硬件溢出后回到低电平。
 */

#include "main.h"
#include "tim.h"
#include "app_buzzer.h"
#include "app_clock.h"

#define BUZZER_TIMER_HZ    1000000u   /* 72MHz / (71+1) */
#define CLICK_WINDOW_MS   100u
#define CLICK_MIN_GAP_MS  500u

/* 响铃节奏：先急促把人叫醒，10 秒后放缓，避免长时间尖锐连续音。 */
#define RING_FAST_MS      10000u

typedef struct {
    uint16_t hz;   /* 0 = 休止符 */
    uint16_t ms;
} Note;

typedef struct {
    const Note *notes;
    uint16_t period_ms;
    uint8_t count;
} TonePattern;

#include "clocklink_alarm_tones.h"

/* 开机音乐：G6 - C7 - E7 - G7 上行琶音，约 0.66 s（含休止）。 */
static const Note BOOT_MELODY[] = {
    { 1568u, 110u }, {    0u,  40u },
    { 2093u, 110u }, {    0u,  40u },
    { 2637u, 110u }, {    0u,  40u },
    { 3136u, 260u },
};
#define BOOT_NOTES ((uint8_t)(sizeof(BOOT_MELODY) / sizeof(BOOT_MELODY[0])))

static uint8_t s_active;      /* 提醒音（响铃）已启动 */
static uint8_t s_ring_tone;
static uint32_t s_start_ms;
static uint8_t s_melody_on;   /* 开机音乐正在播 */
static uint32_t s_melody_ms;
static uint8_t s_clock_second = 0xffu;
static uint32_t s_clock_ms;
static uint32_t s_last_click_ms;
static volatile uint8_t s_click_next;

static const struct {
    uint16_t gap_us;
    uint16_t drive_us;
} CLICK_PULSES[] = {
    /* Start at ~4 kHz and taper the pulse width to give the click a short decay. */
    { 1u, 156u }, { 94u, 96u }, { 154u, 52u },
};
#define CLICK_PULSE_COUNT (sizeof(CLICK_PULSES) / sizeof(CLICK_PULSES[0]))

/* PWM2 drives high only from CCR1 to ARR. OPM stops at CNT=0 after rollover. */
static void arm_click_pulse(void)
{
    TIM_TypeDef *timer = TIM2;
    unsigned pulse = s_click_next++;
    timer->CR1 = TIM_CR1_OPM | TIM_CR1_URS;
    timer->CCR1 = CLICK_PULSES[pulse].gap_us;
    timer->ARR = CLICK_PULSES[pulse].gap_us + CLICK_PULSES[pulse].drive_us - 1u;
    timer->EGR = TIM_EGR_UG;
    timer->SR = 0u;
    timer->CCER = TIM_CCER_CC1E;
    timer->DIER = s_click_next < CLICK_PULSE_COUNT ? TIM_DIER_UIE : 0u;
    timer->CR1 = TIM_CR1_OPM | TIM_CR1_URS | TIM_CR1_CEN;
}

static void play_click(void)
{
    TIM_TypeDef *timer = TIM2;
    timer->DIER = 0u;
    timer->CCER = 0u;
    timer->CR1 = 0u;
    timer->CCMR1 = TIM_OCMode_PWM2 | TIM_CCMR1_OC1PE;
    s_click_next = 0u;
    arm_click_pulse();
}

void Buzzer_ClickIRQ(void)
{
    TIM_TypeDef *timer = TIM2;
    if ((timer->DIER & TIM_DIER_UIE) && (timer->SR & TIM_SR_UIF))
        arm_click_pulse();
}

/* ---------------------------------------------------------------- 音高 */

/* Return to PWM1 at zero duty before starting a steady tone. */
static void set_tone(uint16_t hz)
{
    TIM_TypeDef *timer = TIM2;
    uint32_t period;

    if (timer->CR1 & TIM_CR1_OPM) {
        timer->DIER = 0u;
        timer->CCER = 0u;
        timer->CR1 = 0u;
        timer->CCMR1 = TIM_OCMode_PWM1 | TIM_CCMR1_OC1PE;
        timer->CCR1 = 0u;
        timer->EGR = TIM_EGR_UG;
        timer->SR = 0u;
        timer->CCER = TIM_CCER_CC1E;
        timer->CR1 = TIM_CR1_CEN;
    }
    if (hz == 0u) {
        TIM_SetCompare1(TIM2, 0u);
        return;
    }

    period = BUZZER_TIMER_HZ / hz;
    if (period < 2u) period = 2u;
    if (TIM2->ARR != period - 1u) {
        TIM_SetAutoreload(TIM2, period - 1u);
        TIM_SetCounter(TIM2, 0u);
    }
    TIM_SetCompare1(TIM2, period / 2u);                          /* 50% 占空比 */
}

/* ---------------------------------------------------------------- 节奏 */

static uint16_t note_at(const Note *notes, uint8_t count, uint32_t elapsed_ms)
{
    for (uint8_t i = 0u; i < count; ++i) {
        if (elapsed_ms < notes[i].ms) return notes[i].hz;
        elapsed_ms -= notes[i].ms;
    }
    return 0u;
}

uint16_t Buzzer_RingToneAt(uint8_t tone, uint32_t elapsed_ms)
{
    if (tone >= BUZZER_TONE_COUNT) tone = 0u;
    unsigned slow = elapsed_ms >= RING_FAST_MS;
    const TonePattern *pattern = &alarm_patterns[tone][slow];
    if (slow) elapsed_ms -= RING_FAST_MS;
    return note_at(pattern->notes, pattern->count, elapsed_ms % pattern->period_ms);
}

uint8_t Buzzer_PatternOn(uint32_t elapsed_ms)
{
    return (uint8_t)(Buzzer_RingToneAt(0u, elapsed_ms) != 0u);
}

static uint32_t melody_total_ms(void)
{
    uint32_t total = 0u;
    for (uint8_t i = 0u; i < BOOT_NOTES; ++i) total += BOOT_MELODY[i].ms;
    return total;
}

uint16_t Buzzer_BootToneAt(uint32_t elapsed_ms)
{
    return note_at(BOOT_MELODY, BOOT_NOTES, elapsed_ms);
}

/* ---------------------------------------------------------------- 对外 */

void Buzzer_Init(void)
{
    set_tone(0u);
    s_active = 0u;
    s_melody_on = 0u;
    s_start_ms = 0u;
    s_melody_ms = 0u;
    s_clock_second = 0xffu;
    s_last_click_ms = HAL_GetTick() - CLICK_MIN_GAP_MS;
}

void Buzzer_PlayBoot(uint32_t now_ms)
{
    if (s_active) return;            /* 正在响铃时不要打断 */
    s_melody_on = 1u;
    s_melody_ms = now_ms;
    set_tone(Buzzer_BootToneAt(0u));
}

void Buzzer_Start(uint32_t now_ms, uint8_t tone)
{
    s_melody_on = 0u;                /* 闹钟优先：掐掉没播完的开机音乐 */
    s_active = 1u;
    s_ring_tone = tone;
    s_start_ms = now_ms;
    /* 起手先响一声，不等下一次 Tick */
    set_tone(Buzzer_RingToneAt(s_ring_tone, 0u));
}

void Buzzer_Stop(void)
{
    s_active = 0u;
    s_melody_on = 0u;
    set_tone(0u);
}

uint16_t Buzzer_ClockToneAt(uint8_t sound, uint8_t minute, uint8_t second, uint32_t elapsed_ms)
{
    if (second >= 60u) return 0u;
    if (sound & 2u) {
        if (minute == 59u && second >= 55u) return elapsed_ms < 90u ? 800u : 0u;
        if (minute == 0u && second == 0u) return elapsed_ms < 270u ? 1600u : 0u;
    }
    return 0u;
}

void Buzzer_Tick(uint32_t now_ms, uint8_t ringing, uint8_t sound,
                 uint8_t minute, uint8_t second, uint32_t second_at_ms)
{
    uint8_t changed = (uint8_t)(second != s_clock_second);
    if (changed) {
        uint8_t next = s_clock_second == 59u ? 0u : (uint8_t)(s_clock_second + 1u);
        s_clock_ms = second == next && s_clock_second < 60u ? second_at_ms : now_ms - 1000u;
        s_clock_second = second;
    }
    if (ringing && s_active) {
        s_melody_on = 0u;
        set_tone(Buzzer_RingToneAt(s_ring_tone, now_ms - s_start_ms));
        return;
    }

    if (s_melody_on) {
        uint32_t elapsed = now_ms - s_melody_ms;
        if (elapsed >= melody_total_ms()) {
            s_melody_on = 0u;
            set_tone(0u);
            return;
        }
        set_tone(Buzzer_BootToneAt(elapsed));
        return;
    }

    uint32_t age = now_ms - s_clock_ms;
    uint16_t chime = Buzzer_ClockToneAt(sound, minute, second, age);
    if (!chime && (sound & 1u) && second < 60u) {
        if (changed && age < CLICK_WINDOW_MS && now_ms - s_last_click_ms >= CLICK_MIN_GAP_MS) {
            s_last_click_ms = now_ms;
            play_click();
            AppTiming_Mark(second_at_ms, HAL_GetTick(), 0u);
        } else if (!(TIM2->CR1 & TIM_CR1_OPM)) set_tone(0u);
    } else set_tone(chime);
}
