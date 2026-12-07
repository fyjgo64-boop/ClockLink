#ifndef APP_LOCAL_H
#define APP_LOCAL_H

#include "local_core.h"
#include "app_store.h"
#include <ds1302.h>

#define APP_ALARM_TEST_MS 8000u
#define APP_FLASH_DEFAULT 2u
#define APP_FLASH_MAX 3u

/* K2 cycles through the clock, weather, alarms and today's schedule. */
#define APP_FACE_CLASSIC 0u
#define APP_FACE_WEATHER 1u
#define APP_FACE_ALARM   2u
#define APP_FACE_TODAY   3u
#define APP_FACE_COUNT   4u
#define APP_DIAL_COUNT   3u

typedef enum {
    APP_NOTICE_NONE, APP_NOTICE_MANUAL, APP_NOTICE_RTC, APP_NOTICE_SYNC,
    APP_NOTICE_AUTO, APP_NOTICE_BUSY
} AppNotice;

typedef struct {
    LocalMode mode;
    uint8_t draft_hour;
    uint8_t draft_minute;
    uint8_t draft_second;
    uint8_t blink_on;
    LocalAlarm alarm;      /* 当前高亮的闹钟（响铃时是正在响的那一组） */
    LocalAlarm alarms[LOCAL_ALARM_COUNT];
    uint8_t alarm_count;
    uint8_t selected;      /* 闹钟页高亮下标 */
    uint8_t format;
    uint8_t ring;          /* 0 = idle, 1 = daily alarm, 2 = test, 3 = course */
    uint8_t remaining;     /* seconds, rounded up */
    uint8_t flash;
    uint8_t led_manual;
    uint8_t led_output;
    uint8_t face, dial, auto_seconds, help, font, english;
    uint8_t burn;          /* 1 = 防烧屏动画开，0 = 画面完全静止 */
    uint8_t course_on;     /* 1 = 课表闹钟启用，0 = 只显示课表不响铃 */
    uint8_t day_page;      /* 今日课表手动选中的页（K3/K4 切换） */
    uint8_t day_manual;    /* 1 = 手动翻页保持中，自动翻页暂停 */
    int8_t direction;
    AppNotice notice;
    uint8_t storage;       /* 0 = pending, 1 = saved, 2 = verification failed */
    uint32_t forecast_date, forecast_revision;
    uint8_t forecast_valid, forecast_day; /* APP_STORE_DAYS displays current conditions */
    AppStoreDay forecast[APP_STORE_DAYS];
} LocalView;

void AppLocal_Init(void);
void AppLocal_Task(void);
void AppLocal_CourseChanged(void);
void AppLocal_GetView(LocalView *view);
void AppLocal_CancelEdit(void);
uint8_t AppLocal_QueuePcTime(const DS1302_Time_t *time);

/* 多闹钟：index = 0..LOCAL_ALARM_COUNT-1 */
void AppLocal_GetAlarm(uint8_t index, LocalAlarm *out);
uint8_t AppLocal_SetAlarm(uint8_t index, uint8_t enabled, uint8_t hour, uint8_t minute);
uint8_t AppLocal_ToggleAlarm(uint8_t index, uint8_t *enabled);

void AppLocal_StopRing(void);
uint8_t AppLocal_TestRing(void);
void AppLocal_SetManualLed(uint8_t on);
/* 0 = 按连接状态自动（未连慢闪 / 连上呼吸），1 = 强制慢闪，2 = 强制呼吸（用来验证 PWM） */
uint8_t AppLocal_SetLedMode(uint8_t mode);
uint8_t AppLocal_SetFlash(uint8_t mode);
uint8_t AppLocal_SetFormat(uint8_t format);
uint8_t AppLocal_SetFont(uint8_t font);
uint8_t AppLocal_GetFont(void);
uint8_t AppLocal_SetTone(uint8_t tone);
uint8_t AppLocal_GetTone(void);
uint8_t AppLocal_Sound(int8_t value); /* -1 reads; bits 0 and 1 enable ticks and hour signals. */
/* 防烧屏：-1 只读；0 = 关闭（画面完全静止），1 = 开启（分割线扫动）。 */
uint8_t AppLocal_Burn(int8_t value);
/* 课表闹钟开关：-1 只读；0 = 只存课表不响铃，1 = 到点响。 */
uint8_t AppLocal_Course(int8_t value);

uint8_t AppLocal_SetFace(uint8_t face);
uint8_t AppLocal_SetDial(uint8_t dial);
uint8_t AppLocal_GetDial(void); /* Dial index in bits 0–1, English in bit 2. */
uint8_t AppLocal_SetAutoSeconds(uint8_t seconds);
uint8_t AppLocal_RestoreReal(void);

/* 7 天预报（存进外接 Flash，掉电不丢）；day = 0..6，0 是今天 */
uint8_t AppLocal_SetForecastDay(uint8_t day, int8_t low_c, int8_t high_c,
                                uint8_t humidity, uint8_t kind, uint16_t aqi);
uint8_t AppLocal_GetForecastDay(uint8_t day, AppStoreDay *out);
uint8_t AppLocal_CommitForecast(void);

/* RtcTask owns the DS1302 bus, including backup RAM. */
void AppLocal_RestoreSettings(void);
void AppLocal_SaveSettings(void);

#endif
