#include "app_clock.h"
#include "FreeRTOS.h"
#include "task.h"

#define DAY_SECONDS 86400u
#define EPOCH_SECONDS (36525u * DAY_SECONDS)

static AppClock_t rtc;
static DS1302_Time_t queued;
static uint8_t pending, syncing, manual;
static uint32_t manual_seconds, manual_tick;
#define TIMING_CAPACITY 64u
static AppTiming timing[TIMING_CAPACITY];
static uint32_t timing_head;

static uint16_t year_days(uint16_t year)
{
    return (uint16_t)(year % 4u ? 365u : 366u);
}

static uint32_t encode_day(uint16_t year, uint8_t month, uint8_t day)
{
    uint32_t years = year - 2000u;
    uint32_t total = years * 365u + (years + 3u) / 4u + day - 1u;
    for (uint8_t m = 1u; m < month; ++m) total += AppClock_MonthDays(year, m);
    return total;
}

uint8_t AppClock_Weekday(uint32_t date)
{
    uint16_t year = (uint16_t)(date / 10000u);
    uint8_t month = (uint8_t)(date / 100u % 100u);
    uint8_t day = (uint8_t)(date % 100u);
    if (year < 2000u || year > 2099u || !day || day > AppClock_MonthDays(year, month)) return 7u;
    return (uint8_t)((encode_day(year, month, day) + 6u) % 7u);
}

static void decode_time(AppClock_t *clock, uint32_t seconds)
{
    uint32_t day = seconds / DAY_SECONDS;
    uint32_t time = seconds % DAY_SECONDS;
    uint16_t year = 2000u;
    uint8_t month = 1u;
    clock->week = (uint8_t)((day + 6u) % 7u);
    while (day >= year_days(year)) day -= year_days(year++);
    while (day >= AppClock_MonthDays(year, month)) day -= AppClock_MonthDays(year, month++);
    clock->year = year;
    clock->month = month;
    clock->day = (uint8_t)(day + 1u);
    clock->hour = (uint8_t)(time / 3600u);
    clock->minute = (uint8_t)((time / 60u) % 60u);
    clock->second = (uint8_t)(time % 60u);
}

/* RTC polling keeps the anchor fresh across the 32-bit HAL tick wrap. */
static void tick_manual(uint32_t now)
{
    if (manual) {
        uint32_t elapsed = (now - manual_tick) / 1000u;
        manual_seconds = (manual_seconds + elapsed) % EPOCH_SECONDS;
        manual_tick += elapsed * 1000u;
    }
}

void AppClock_Init(void)
{
    rtc = (AppClock_t){.year=2000u, .month=1u, .day=1u, .week=6u};
    pending = syncing = manual = 0u;
}

uint8_t AppClock_SetFromRtc(const DS1302_Time_t *t, uint8_t running)
{
    taskENTER_CRITICAL();
    uint32_t now = HAL_GetTick();
    tick_manual(now);
    uint8_t changed = (uint8_t)(syncing || rtc.rtc_ok != running ||
                       rtc.year != t->year || rtc.month != t->month || rtc.day != t->day ||
                       rtc.hour != t->hour || rtc.minute != t->minute || rtc.second != t->second);
    if (changed) {
        rtc.second_at_ms = now;
        if (running && !manual) {
            AppTiming *sample = &timing[timing_head++ % TIMING_CAPACITY];
            sample->rtc_second = encode_day(t->year, t->month, t->day) * DAY_SECONDS +
                                 (uint32_t)t->hour * 3600u + t->minute * 60u + t->second;
            sample->tick_ms = now;
            sample->click_ms = sample->oled_ms = UINT16_MAX;
        }
    }
    rtc.year = t->year; rtc.month = t->month; rtc.day = t->day;
    rtc.week = (uint8_t)((t->week >= 1u && t->week <= 7u) ? t->week - 1u : 0u);
    rtc.hour = t->hour; rtc.minute = t->minute; rtc.second = t->second;
    rtc.rtc_ok = running;
    taskEXIT_CRITICAL();
    return changed;
}

void AppTiming_Mark(uint32_t boundary, uint32_t now, uint8_t oled)
{
    uint32_t elapsed = now - boundary;
    if (elapsed >= 1000u) return;
    taskENTER_CRITICAL();
    if (timing_head && rtc.rtc_ok && !manual) {
        AppTiming *sample = &timing[(timing_head - 1u) % TIMING_CAPACITY];
        uint16_t *delay = oled ? &sample->oled_ms : &sample->click_ms;
        if (sample->tick_ms == boundary && *delay == UINT16_MAX) *delay = (uint16_t)elapsed;
    }
    taskEXIT_CRITICAL();
}

uint8_t AppTiming_Read(uint32_t *cursor, uint32_t *now, AppTiming samples[APP_TIMING_BATCH])
{
    taskENTER_CRITICAL();
    uint32_t head = timing_head;
    uint32_t end = head ? head - 1u : 0u; /* Give the newest second time to finish. */
    uint32_t first = head > TIMING_CAPACITY ? head - TIMING_CAPACITY : 0u;
    uint8_t count = 0u;
    if (*cursor > end) *cursor = end;
    if (*cursor < first) *cursor = first;
    *now = HAL_GetTick();
    while (count < APP_TIMING_BATCH && *cursor + count < end) {
        samples[count] = timing[(*cursor + count) % TIMING_CAPACITY];
        ++count;
    }
    taskEXIT_CRITICAL();
    return count;
}

void AppClock_Get(AppClock_t *out)
{
    uint32_t seconds;
    taskENTER_CRITICAL();
    tick_manual(HAL_GetTick());
    *out = rtc;
    out->manual = manual;
    seconds = manual_seconds;
    if (manual) out->second_at_ms = manual_tick;
    taskEXIT_CRITICAL();
    if (out->manual) decode_time(out, seconds);
}

uint8_t AppClock_SetManual(uint8_t hour, uint8_t minute, uint8_t second)
{
    uint8_t applied = 0u;
    if (hour > 23u || minute > 59u || second > 59u) return 0u;
    taskENTER_CRITICAL();
    if (!pending && !syncing) {
        uint32_t now = HAL_GetTick();
        tick_manual(now);
        uint32_t day = manual ? manual_seconds / DAY_SECONDS : encode_day(rtc.year, rtc.month, rtc.day);
        manual_seconds = day * DAY_SECONDS + hour * 3600u + minute * 60u + second;
        manual_tick = now;
        manual = applied = 1u;
    }
    taskEXIT_CRITICAL();
    return applied;
}

uint8_t AppClock_RestoreReal(void)
{
    uint8_t valid;
    taskENTER_CRITICAL();
    valid = rtc.rtc_ok;
    if (valid) manual = 0u;
    taskEXIT_CRITICAL();
    return valid;
}

uint8_t AppClock_QueueTime(const DS1302_Time_t *t)
{
    if (!t) return 0u;
    taskENTER_CRITICAL();
    queued = *t;
    pending = 1u;
    taskEXIT_CRITICAL();
    return 1u;
}

uint8_t AppClock_TakeQueuedTime(DS1302_Time_t *out)
{
    uint8_t available = 0u;
    if (!out) return 0u;
    taskENTER_CRITICAL();
    if (pending) {
        *out = queued;
        pending = 0u;
        syncing = available = 1u;
    }
    taskEXIT_CRITICAL();
    return available;
}

void AppClock_FinishSync(uint8_t verified)
{
    taskENTER_CRITICAL();
    if (verified) manual = 0u;
    syncing = 0u;
    taskEXIT_CRITICAL();
}

void AppClock_SetTemp(int16_t value)
{
    taskENTER_CRITICAL();
    rtc.temp_x10 = value;
    rtc.temp_valid = 1u;
    taskEXIT_CRITICAL();
}

void AppClock_InvalidateTemp(void)
{
    taskENTER_CRITICAL();
    rtc.temp_valid = 0u;
    taskEXIT_CRITICAL();
}

void AppClock_SetRtcFault(void)
{
    taskENTER_CRITICAL();
    tick_manual(HAL_GetTick());
    rtc.rtc_ok = 0u;
    taskEXIT_CRITICAL();
}
