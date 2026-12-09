#ifndef __APP_CLOCK_H
#define __APP_CLOCK_H
#include "main.h"
#include "ds1302.h"

typedef struct {
    uint16_t year;
    uint8_t month, day, week; /* 0 Sunday */
    uint8_t hour, minute, second;
    int16_t temp_x10;
    uint8_t temp_valid, rtc_ok, manual;
    uint32_t second_at_ms;
} AppClock_t;

/* The DS1302 calendar is 2000–2099. August restarts the alternating long months. */
static inline uint8_t AppClock_MonthDays(uint16_t year, uint8_t month)
{
    if (month == 2u) return (uint8_t)((year % 4u == 0u) ? 29u : 28u);
    uint8_t slot = month <= 7u ? month : month - 1u;
    return (uint8_t)(30u + (slot & 1u));
}
void AppClock_Init(void);
uint8_t AppClock_SetFromRtc(const DS1302_Time_t *t, uint8_t running);
void AppClock_SetTemp(int16_t temp_x10);
void AppClock_Get(AppClock_t *out);
uint8_t AppClock_Weekday(uint32_t date); /* YYYYMMDD, zero is Sunday, seven means unknown. */
void AppClock_InvalidateTemp(void);
void AppClock_SetRtcFault(void);
uint8_t AppClock_QueueTime(const DS1302_Time_t *t);
uint8_t AppClock_TakeQueuedTime(DS1302_Time_t *out);
void AppClock_FinishSync(uint8_t verified);
uint8_t AppClock_SetManual(uint8_t hour, uint8_t minute, uint8_t second);
uint8_t AppClock_RestoreReal(void);

#define APP_TIMING_BATCH 3u
typedef struct {
    uint32_t rtc_second; /* Local calendar seconds since 2000-01-01. */
    uint32_t tick_ms;
    uint16_t click_ms, oled_ms; /* Delays from tick_ms. UINT16_MAX means absent. */
} AppTiming;
void AppTiming_Mark(uint32_t boundary, uint32_t now, uint8_t oled);
uint8_t AppTiming_Read(uint32_t *cursor, uint32_t *now, AppTiming samples[APP_TIMING_BATCH]);
#endif
