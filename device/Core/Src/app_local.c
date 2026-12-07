#include "main.h"
#include "FreeRTOS.h"
#include "task.h"
#include "app_clock.h"
#include "app_local.h"
#include "app_weather.h"
#include "app_keys.h"
#include "app_buzzer.h"
#include "app_comm.h"
#include "app_status_led.h"
#include "app_store.h"
#include "clock_assets.h"

#include <string.h>

/*
 * DS1302 后备 RAM 只有 31 字节，双槽各 15 字节：
 *   [0] magic  [1] generation  [2..11] 5 组闹钟（每组 2 字节）
 *   [12] flags  [13] 防烧屏开关（bit0）  [14] CRC8（覆盖 1..13）
 * 闹钟打包：低字节 hour(0-23)，高字节 minute(0-59) + enabled<<6。
 */
#define SETTINGS_MAGIC 0xA6u
#define SLOT_SIZE 15u
#define ALARM_BYTES (LOCAL_ALARM_COUNT * 2u)
#define HELP_KEY_MASK (1u << LOCAL_KEY_K6)
/* The upper bits of the five alarm-minute bytes store four font bits and one language bit. */
#define SETTINGS_FONT_MASK 0x0fu
#define SETTINGS_ENGLISH 0x10u
/* Older RAM slots use flags bits 5–6 for the last page. Bit 7 distinguishes the dial setting. */
#define SETTINGS_DIAL 0x80u

typedef struct {
    LocalAlarm alarms[LOCAL_ALARM_COUNT];
    uint8_t flash, format, dial, auto_index, font, tone, sound, burn, course;
} ClockSettings;

static LocalState s_state;
static uint8_t s_face, s_dial, s_auto_index;
static uint8_t s_font;
static uint8_t s_tone, s_sound;
static uint8_t s_burn;
static uint8_t s_course_on;       /* 1 = 课表闹钟启用，0 = 只显示课表不响铃 */
static int8_t s_direction;
static uint32_t s_face_at, s_notice_at;
static AppNotice s_notice;
static const uint8_t AUTO_SECONDS[4] = {0u, 5u, 10u, 20u};
static uint8_t s_test_ring;
static uint8_t s_course_due, s_course_ring, s_course_seen;
static volatile uint8_t s_course_revision;
static LocalAlarm s_course_alarm;
static uint32_t s_course_minute, s_course_probe, s_last_course_ring;
static uint8_t s_flash;
static uint8_t s_format;
static uint8_t s_led_manual;
static uint8_t s_led_mode;   /* 0 = 按连接状态自动，1 = 强制慢闪，2 = 强制呼吸 */
static uint8_t s_led_output;
static uint8_t s_storage;
static AppStoreDay s_days[APP_STORE_DAYS];   /* 7 天预报，随设置一起存进外接 Flash */
static AppStoreDay s_pending_days[APP_STORE_DAYS];
static uint32_t s_forecast_date, s_forecast_revision, s_saved_forecast_revision;
static uint8_t s_forecast_valid, s_forecast_day, s_pending_mask;
static uint8_t s_day_page;        /* 今日课表手动选页 */
static uint32_t s_day_page_at;    /* 最近一次手动翻页的时刻 */
#define APP_DAY_MANUAL_MS 6000u   /* 手动翻页后暂停自动翻页的时间 */

/* Restored at startup, then owned by SettingsTask. */
static ClockSettings s_saved;
static uint8_t s_saved_valid, s_saved_slot, s_generation, s_save_failed;
static uint32_t s_last_save_ms;

static uint8_t valid_font_settings(uint8_t value)
{
    uint8_t font = value & SETTINGS_FONT_MASK;
    return (uint8_t)((value & SETTINGS_ENGLISH) | (font < CLOCK_FONT_COUNT ? font : CLOCK_FONT_DEFAULT));
}

static void local_from_appclock(const AppClock_t *a, LocalNow *n)
{
    n->year = a->year;
    n->month = a->month;
    n->day = a->day;
    n->hour = a->hour;
    n->minute = a->minute;
    n->second = a->second;
    n->rtc_ok = (uint8_t)(a->rtc_ok || a->manual);
}

static void announce(AppNotice notice, uint32_t now)
{
    s_notice = notice;
    s_notice_at = s_face_at = now;
}

static void select_face(uint8_t face, int8_t direction, uint32_t now)
{
    s_day_page = 0u;
    s_day_page_at = 0u;
    s_face = face;
    s_direction = direction;
    s_face_at = now;
    s_notice = APP_NOTICE_NONE;
}

static void browse_step(LocalKey key, uint32_t now)
{
    int8_t step = key == LOCAL_KEY_K3 ? 1 : -1;
    if (s_face == APP_FACE_ALARM) {
        Local_MoveSelection(&s_state, step);
    } else if (s_face == APP_FACE_WEATHER && s_forecast_valid && s_forecast_day < APP_STORE_DAYS) {
        int day = (int)s_forecast_day + step;
        if ((unsigned)day < APP_STORE_DAYS) s_forecast_day = (uint8_t)day;
    } else if (s_face == APP_FACE_TODAY) {
        /* K3/K4 前后切换今天的课程页，6 秒后恢复自动翻页。 */
        uint8_t pages = AppStore_DayPages();
        if (!pages) pages = 1u;
        int page = (int)s_day_page + step;
        if (page < 0) page = (int)pages - 1;
        else if ((unsigned)page >= pages) page = 0;
        s_day_page = (uint8_t)page;
        s_day_page_at = now;
    }
    s_face_at = now;
}

static uint32_t ring_duration(void)
{
    return s_test_ring ? APP_ALARM_TEST_MS : LOCAL_RING_TIMEOUT_MS;
}

/* All callers hold the state lock, or run before the scheduler starts.
 * PA7（LED1）是状态灯：未连上位机 1 Hz 慢闪，连上后 3 秒一轮呼吸（软 PWM）。
 * PB10（LED2）是闹钟灯：响铃时按 FLASH 档急促闪，串口 LED 1 可手动常亮。 */
static void update_led(uint32_t now_ms)
{
    uint16_t duty;
    uint8_t pb10 = 0u;

    if (s_state.ringing) {
        uint32_t elapsed = now_ms - s_state.ring_started_ms;
        switch (s_flash) {
        case 1u: pb10 = (uint8_t)((elapsed % 1000u) < 500u); break;
        case 2u: pb10 = (uint8_t)((elapsed % 400u) < 200u); break;
        case 3u: {
            uint32_t phase = elapsed % 1000u;
            pb10 = (uint8_t)(phase < 120u || (phase >= 240u && phase < 360u));
            break;
        }
        default: pb10 = 0u; break;
        }
    } else if (s_led_manual) {
        pb10 = 1u;                                     /* 串口 LED 1 手动常亮 */
    }

    if (s_led_mode == 2u || (s_led_mode == 0u && AppComm_Linked(now_ms))) {
        /* 上位机在线：3 秒一个来回的呼吸效果 */
        uint32_t phase = now_ms % 3000u;
        uint32_t level = phase < 1500u ? phase : (3000u - phase);
        duty = (uint16_t)(level * 1000u / 1500u);
    } else {
        duty = (uint16_t)((now_ms % 1000u) < 500u ? 1000u : 0u);   /* 未连接或强制慢闪：1 Hz */
    }

    StatusLed_SetDuty(duty);
    if (pb10 != s_led_output) {
        HAL_GPIO_WritePin(LED_2_GPIO_Port, LED_2_Pin, pb10 ? GPIO_PIN_SET : GPIO_PIN_RESET);
        s_led_output = pb10;
    }
}

static void settings_snapshot_locked(ClockSettings *value)
{
    for (uint8_t i = 0u; i < LOCAL_ALARM_COUNT; ++i) value->alarms[i] = s_state.alarms[i];
    value->flash = s_flash;
    value->format = s_format;
    value->dial = s_dial;
    value->auto_index = s_auto_index;
    value->font = s_font;
    value->tone = s_tone;
    value->sound = s_sound;
    value->burn = s_burn;
    value->course = s_course_on;
}

static ClockSettings settings_snapshot(void)
{
    ClockSettings value;
    taskENTER_CRITICAL();
    settings_snapshot_locked(&value);
    taskEXIT_CRITICAL();
    return value;
}

static uint8_t settings_equal(const ClockSettings *a, const ClockSettings *b)
{
    for (uint8_t i = 0u; i < LOCAL_ALARM_COUNT; ++i) {
        if (a->alarms[i].enabled != b->alarms[i].enabled ||
            a->alarms[i].hour != b->alarms[i].hour ||
            a->alarms[i].minute != b->alarms[i].minute) return 0u;
    }
    return (uint8_t)(a->flash == b->flash && a->format == b->format &&
                     a->dial == b->dial && a->auto_index == b->auto_index && a->font == b->font &&
                     a->tone == b->tone && a->sound == b->sound && a->burn == b->burn && a->course == b->course);
}

static uint8_t changed_storage_state(void)
{
    ClockSettings current;
    uint8_t result;

    taskENTER_CRITICAL();
    settings_snapshot_locked(&current);
    result = (uint8_t)(s_saved_valid && settings_equal(&current, &s_saved) &&
                      (!AppStore_Available() || s_forecast_revision == s_saved_forecast_revision));
    taskEXIT_CRITICAL();
    return result;
}

void AppLocal_Init(void)
{
    Local_Init(&s_state);
    s_face = s_dial = s_auto_index = 0u;
    s_sound = 0u;
    s_burn = 1u;
    s_course_on = 1u;
    s_font = CLOCK_FONT_DEFAULT;
    s_tone = 0u;
    s_direction = 1;
    s_face_at = HAL_GetTick();
    s_notice = APP_NOTICE_NONE;
    s_test_ring = 0u;
    s_course_due = s_course_ring = 0u;
    s_course_seen = s_course_revision = 0u;
    s_course_minute = s_course_probe = s_last_course_ring = 0u;
    s_flash = APP_FLASH_DEFAULT;
    s_format = 12u;
    s_led_manual = s_led_output = 0u;
    s_led_mode = 0u;
    s_storage = 0u;
    s_forecast_valid = s_forecast_day = s_pending_mask = 0u;
    s_forecast_date = s_forecast_revision = s_saved_forecast_revision = 0u;
    memset(s_days, 0, sizeof(s_days));
    s_saved_valid = s_saved_slot = s_generation = s_save_failed = 0u;
    HAL_GPIO_WritePin(LED_2_GPIO_Port, LED_2_Pin, GPIO_PIN_RESET);

    AppWeather_Init();
    AppKeys_Init();
    Buzzer_Init();
    StatusLed_Init();
    (void)AppStore_Init();   /* 外接 W25Q16：读不到 ID 时后续自动退化为不可用 */
    ClockAssets_Load();
}

void AppLocal_CourseChanged(void)
{
    ++s_course_revision;
}

static uint8_t course_due(const AppClock_t *clock, uint32_t now_ms)
{
    if (!s_course_on) {          /* 课表闹钟关掉：只显示课表，不判点也不响 */
        s_course_due = 0u;
        return 0u;
    }
    if (!clock->rtc_ok || clock->manual || !AppStore_Available()) return 0u;
    /* PC and RTC use the same local date and minute. The keys sort chronologically. */
    uint32_t key = ((uint32_t)(clock->year - 2000u) << 20) | ((uint32_t)clock->month << 16) |
                   ((uint32_t)clock->day << 11) | (clock->hour * 60u + clock->minute);
    if (key == s_last_course_ring) return 0u;
    uint8_t revision = s_course_revision;
    if (key != s_course_minute || revision != s_course_seen) {
        if ((uint32_t)(now_ms - s_course_probe) < 200u) return 0u;
        s_course_probe = now_ms;
        int8_t due = AppStore_CourseDue(key);
        if (due < 0) return 0u;
        s_course_seen = revision;
        s_course_due = (uint8_t)due;
        s_course_minute = key;
    }
    return s_course_due;
}

void AppLocal_Task(void)
{
    AppClock_t a;
    LocalNow now;
    LocalKey key;
    uint32_t now_ms = HAL_GetTick();
    uint8_t was_ringing;
    LocalAction action;
    ClockSettings before;

    AppClock_Get(&a);
    local_from_appclock(&a, &now);
    uint8_t class_due = course_due(&a, now_ms);
    AppKeys_Scan(now_ms);
    uint8_t pressed = AppKeys_PressedMask();

    taskENTER_CRITICAL();
    now_ms = HAL_GetTick();
    settings_snapshot_locked(&before);
    was_ringing = s_state.ringing;
    LocalMode before_mode = s_state.mode;
    uint8_t before_face = s_face;
    if (s_state.ringing && (pressed & (uint8_t)~HELP_KEY_MASK)) {
        Local_StopRing(&s_state);
        AppKeys_ConsumeHeld();
    }
    while (AppKeys_Pop(&key)) {
        if (key == LOCAL_KEY_K1_HELD && !s_state.ringing &&
            (s_state.mode == LOCAL_MODE_NORMAL || Local_IsClockEdit(s_state.mode))) {
            Local_CancelEdit(&s_state);
            announce(AppClock_RestoreReal() ? APP_NOTICE_RTC : APP_NOTICE_SYNC, now_ms);
            AppClock_Get(&a);
            local_from_appclock(&a, &now);
        } else if (s_state.mode == LOCAL_MODE_NORMAL && s_face == APP_FACE_ALARM &&
                   key == LOCAL_KEY_K1) {
            /* 闹钟页按确定：进入光标那一组的时间设置 */
            Local_BeginAlarmEdit(&s_state);
        } else if (s_state.mode == LOCAL_MODE_NORMAL && key == LOCAL_KEY_K2) {
            /* K2 = 切换键：主界面翻表盘（不再用加减翻页） */
            uint8_t next = (uint8_t)((s_face + 1u) % APP_FACE_COUNT);
            if (next == APP_FACE_TODAY && !AppStore_Available()) next = APP_FACE_CLASSIC;
            select_face(next, 1, now_ms);
        } else if (s_state.mode == LOCAL_MODE_NORMAL &&
                   (key == LOCAL_KEY_K3 || key == LOCAL_KEY_K4)) {
            if (s_face == APP_FACE_CLASSIC) {
                s_font = (uint8_t)((s_font & SETTINGS_FONT_MASK) | (key == LOCAL_KEY_K4 ? SETTINGS_ENGLISH : 0u));
            } else browse_step(key, now_ms);
        } else if (s_state.mode == LOCAL_MODE_NORMAL && s_face == APP_FACE_WEATHER && key == LOCAL_KEY_K5) {
            if (s_forecast_valid) {
                s_forecast_day = s_forecast_day < APP_STORE_DAYS ? APP_STORE_DAYS : 0u;
                select_face(s_face, s_forecast_day ? -1 : 1, now_ms);
            }
        } else {
            action = Local_OnKey(&s_state, key, &now);
            if (action == LOCAL_ACTION_COMMIT_TIME) {
                /* 本地确认只更新内存时钟，物理 RTC 读写由 RtcTask 处理。 */
                announce(AppClock_SetManual(s_state.draft_hour, s_state.draft_minute,
                                            s_state.draft_second) ?
                         APP_NOTICE_MANUAL : APP_NOTICE_BUSY, now_ms);
                AppClock_Get(&a);
                local_from_appclock(&a, &now);
            }
            if (action == LOCAL_ACTION_SAVE_ALARM) {
                s_storage = changed_storage_state();
            }
            if (action == LOCAL_ACTION_STOP_RING) {
                AppKeys_ConsumeHeld();
                break;
            }
        }
    }
    uint8_t browsing = (uint8_t)(s_state.mode == LOCAL_MODE_NORMAL && s_face != APP_FACE_CLASSIC);
    if (AppKeys_RepeatAdjust(now_ms, (uint8_t)(s_state.mode == before_mode && s_face == before_face &&
                                              (browsing || Local_IsEditing(s_state.mode))), &key)) {
        if (browsing) browse_step(key, now_ms);
        else (void)Local_OnKey(&s_state, key, &now);
    }
    {
        ClockSettings after;
        settings_snapshot_locked(&after);
        if (!settings_equal(&before, &after)) s_storage = changed_storage_state();
    }
    if (s_test_ring && s_state.ringing && (now_ms - s_state.ring_started_ms) >= APP_ALARM_TEST_MS) {
        Local_StopRing(&s_state);
    }
    if (!s_state.ringing) {
        s_test_ring = s_course_ring = 0u;
    }
    action = Local_Tick(&s_state, &now, now_ms);
    if (class_due && s_course_seen == s_course_revision && a.rtc_ok && !a.manual && !s_test_ring &&
        (s_state.mode == LOCAL_MODE_NORMAL || s_state.ringing)) {
        s_course_due = 0u;
        s_last_course_ring = s_course_minute;
        if (!s_state.ringing || action == LOCAL_ACTION_START_RING) {
            s_course_alarm.hour = now.hour;
            s_course_alarm.minute = now.minute;
            s_course_ring = 1u;
            s_state.mode = LOCAL_MODE_RINGING;
            s_state.ringing = 1u;
            s_state.ring_started_ms = now_ms;
            action = LOCAL_ACTION_START_RING;
        }
    }
    if (action == LOCAL_ACTION_START_RING) Buzzer_Start(now_ms, s_tone);
    if (was_ringing && !s_state.ringing) Buzzer_Stop();
    update_led(now_ms);
    Buzzer_Tick(now_ms, s_state.ringing, s_sound, a.minute,
                (a.rtc_ok && !a.manual) ? a.second : 0xffu, a.second_at_ms);

    uint8_t interval = AUTO_SECONDS[s_auto_index];
    uint8_t pages = s_face == APP_FACE_TODAY ? AppStore_DayPages() : 1u;
    uint8_t next = APP_FACE_CLASSIC;
    if (s_face == APP_FACE_CLASSIC) next = APP_FACE_WEATHER;
    else if (s_face != APP_FACE_TODAY && AppStore_Available()) next = APP_FACE_TODAY;
    if (s_state.mode != LOCAL_MODE_NORMAL || before_mode != LOCAL_MODE_NORMAL) {
        s_face_at = now_ms;
    } else if (s_face == APP_FACE_WEATHER && s_forecast_valid && s_forecast_day < APP_STORE_DAYS) {
        /* Keep the forecast together when rotating faces. Manual browsing restarts s_face_at. */
        if (now_ms - s_face_at >= 5000u) {
            s_face_at = now_ms;
            if (++s_forecast_day == APP_STORE_DAYS) {
                s_forecast_day = 0u;
                if (interval) select_face(next, 1, now_ms);
            }
        }
    } else if (interval && now_ms - s_face_at >= (uint32_t)interval * 1000u * (pages ? pages : 1u)) {
        select_face(next, 1, now_ms);
    }
    taskEXIT_CRITICAL();
}

/* 距离当前时间最近的一组已启用闹钟（已过的按明天算），返回 1 表示找到。 */
static uint8_t nearest_alarm_index(const LocalNow *now, uint8_t *index)
{
    int best = 24 * 60;
    int chosen = -1;
    int now_min = (int)now->hour * 60 + (int)now->minute;

    for (uint8_t i = 0u; i < LOCAL_ALARM_COUNT; ++i) {
        int delta;
        if (!s_state.alarms[i].enabled) continue;
        delta = (int)s_state.alarms[i].hour * 60 + (int)s_state.alarms[i].minute - now_min;
        if (delta < 0) delta += 24 * 60;
        if (delta < best) {
            best = delta;
            chosen = (int)i;
        }
    }
    if (chosen < 0) return 0u;
    *index = (uint8_t)chosen;
    return 1u;
}

void AppLocal_GetView(LocalView *view)
{
    uint32_t elapsed;
    uint32_t duration;
    uint32_t now_ms;

    if (view == NULL) return;

    taskENTER_CRITICAL();
    now_ms = HAL_GetTick();
    Local_GetView(&s_state, &view->mode, &view->draft_hour, &view->draft_minute,
                  &view->draft_second, &view->blink_on, &view->selected, &view->alarm);
    for (uint8_t i = 0u; i < LOCAL_ALARM_COUNT; ++i) view->alarms[i] = s_state.alarms[i];
    view->alarm_count = LOCAL_ALARM_COUNT;
    if (s_state.ringing) {
        view->alarm = s_course_ring ? s_course_alarm : s_state.alarms[s_state.ring_index];
    } else {
        /* 主界面右下角显示“最近要响的那一组” */
        AppClock_t clock;
        LocalNow now;
        uint8_t index;
        AppClock_Get(&clock);
        local_from_appclock(&clock, &now);
        if (nearest_alarm_index(&now, &index)) view->alarm = s_state.alarms[index];
    }
    elapsed = now_ms - s_state.ring_started_ms;
    duration = ring_duration();
    view->ring = s_state.ringing ? (s_test_ring ? 2u : (s_course_ring ? 3u : 1u)) : 0u;
    view->remaining = (uint8_t)(view->ring && elapsed < duration ?
                               (duration - elapsed + 999u) / 1000u : 0u);
    view->format = s_format;
    view->flash = s_flash;
    view->led_manual = s_led_manual;
    view->led_output = s_led_output;   /* 软 PWM 下引脚一直在跳，回报“是否点亮” */
    view->face = s_face;
    view->dial = s_dial;
    view->auto_seconds = AUTO_SECONDS[s_auto_index];
    view->font = s_font & SETTINGS_FONT_MASK;
    view->english = (uint8_t)((s_font & SETTINGS_ENGLISH) != 0u);
    view->burn = s_burn;
    view->course_on = s_course_on;
    view->day_page = s_day_page;
    view->day_manual = (uint8_t)(now_ms - s_day_page_at < APP_DAY_MANUAL_MS);
    view->help = (uint8_t)((AppKeys_RawMask() & HELP_KEY_MASK) != 0u);
    view->direction = s_direction;
    view->notice = (now_ms - s_notice_at < 1600u) ? s_notice : APP_NOTICE_NONE;
    view->storage = s_storage;
    view->forecast_date = s_forecast_date;
    view->forecast_revision = s_forecast_revision;
    view->forecast_valid = s_forecast_valid;
    view->forecast_day = s_forecast_day;
    memcpy(view->forecast, s_days, sizeof(s_days));
    taskEXIT_CRITICAL();
}

void AppLocal_CancelEdit(void)
{
    taskENTER_CRITICAL();
    Local_CancelEdit(&s_state);
    s_face_at = HAL_GetTick();
    taskEXIT_CRITICAL();
}

uint8_t AppLocal_QueuePcTime(const DS1302_Time_t *time)
{
    uint8_t queued = AppClock_QueueTime(time);

    if (queued) AppLocal_CancelEdit();
    return queued;
}

uint8_t AppLocal_SetForecastDay(uint8_t day, int8_t low_c, int8_t high_c,
                                uint8_t humidity, uint8_t kind, uint16_t aqi)
{
    if (day >= APP_STORE_DAYS || low_c < -40 || high_c > 60 || low_c > high_c ||
        humidity > 100u || kind > APP_WEATHER_KIND_MAX || (aqi != APP_AQI_UNKNOWN && aqi > APP_AQI_MAX)) return 0u;
    taskENTER_CRITICAL();
    if (day == 0u) s_pending_mask = 0u;
    s_pending_days[day] = (AppStoreDay){low_c, high_c, humidity, kind, aqi};
    s_pending_mask |= (uint8_t)(1u << day);
    taskEXIT_CRITICAL();
    return 1u;
}

uint8_t AppLocal_CommitForecast(void)
{
    AppClock_t now;
    AppClock_Get(&now);
    uint32_t date = now.rtc_ok ? (uint32_t)now.year * 10000u + now.month * 100u + now.day : 0u;
    taskENTER_CRITICAL();
    uint8_t complete = (uint8_t)(s_pending_mask == (1u << APP_STORE_DAYS) - 1u);
    if (complete) {
        s_pending_mask = 0u;
        if (!s_forecast_valid || date != s_forecast_date ||
            memcmp(s_days, s_pending_days, sizeof(s_days)) != 0) {
            if ((!s_forecast_valid || date != s_forecast_date) && s_forecast_day < APP_STORE_DAYS) {
                s_forecast_day = 0u;
                if (s_face == APP_FACE_WEATHER) s_face_at = HAL_GetTick();
            }
            memcpy(s_days, s_pending_days, sizeof(s_days));
            s_forecast_date = date;
            s_forecast_valid = 1u;
            ++s_forecast_revision;
            if (AppStore_Available()) s_storage = 0u;
        }
    }
    taskEXIT_CRITICAL();
    return complete;
}

uint8_t AppLocal_GetForecastDay(uint8_t day, AppStoreDay *out)
{
    if (day >= APP_STORE_DAYS || out == 0) return 0u;
    taskENTER_CRITICAL();
    uint8_t valid = s_forecast_valid;
    if (valid) *out = s_days[day];
    taskEXIT_CRITICAL();
    return valid;
}

void AppLocal_GetAlarm(uint8_t index, LocalAlarm *out)
{
    taskENTER_CRITICAL();
    Local_GetAlarm(&s_state, index, out);
    taskEXIT_CRITICAL();
}

uint8_t AppLocal_SetAlarm(uint8_t index, uint8_t enabled, uint8_t hour, uint8_t minute)
{
    LocalAlarm alarm = {enabled, hour, minute};
    AppClock_t clock;
    LocalNow now;

    if (!Local_AlarmValid(&alarm) || index >= LOCAL_ALARM_COUNT) return 0u;
    AppClock_Get(&clock);
    local_from_appclock(&clock, &now);
    taskENTER_CRITICAL();
    Local_SetAlarmConfig(&s_state, index, &alarm, &now);
    if (!s_course_ring && index == s_state.ring_index) {
        Local_StopRing(&s_state);
        Buzzer_Stop();
        s_test_ring = 0u;
    }
    s_storage = changed_storage_state();
    update_led(HAL_GetTick());
    taskEXIT_CRITICAL();
    return 1u;
}

uint8_t AppLocal_ToggleAlarm(uint8_t index, uint8_t *enabled)
{
    AppClock_t clock;
    LocalNow now;
    uint8_t value;

    if (index >= LOCAL_ALARM_COUNT) return 0u;
    AppClock_Get(&clock);
    local_from_appclock(&clock, &now);
    taskENTER_CRITICAL();
    value = Local_ToggleAlarm(&s_state, index, &now);
    if (!value && !s_course_ring && index == s_state.ring_index) {
        Local_StopRing(&s_state);
        Buzzer_Stop();
        s_test_ring = 0u;
    }
    s_storage = changed_storage_state();
    update_led(HAL_GetTick());
    taskEXIT_CRITICAL();
    if (enabled) *enabled = value;
    return 1u;
}

void AppLocal_StopRing(void)
{
    taskENTER_CRITICAL();
    Local_StopRing(&s_state);
    Buzzer_Stop();
    s_test_ring = 0u;
    update_led(HAL_GetTick());
    taskEXIT_CRITICAL();
}

uint8_t AppLocal_TestRing(void)
{
    uint8_t started = 0u;

    taskENTER_CRITICAL();
    if (s_state.mode == LOCAL_MODE_NORMAL) {
        s_test_ring = 1u;
        s_course_ring = 0u;
        s_state.mode = LOCAL_MODE_RINGING;
        s_state.ringing = 1u;
        s_state.ring_started_ms = HAL_GetTick();
        update_led(s_state.ring_started_ms);
        Buzzer_Start(s_state.ring_started_ms, s_tone);
        started = 1u;
    }
    taskEXIT_CRITICAL();
    return started;
}

uint8_t AppLocal_SetLedMode(uint8_t mode)
{
    if (mode > 2u) return 0u;
    taskENTER_CRITICAL();
    s_led_mode = mode;
    update_led(HAL_GetTick());
    taskEXIT_CRITICAL();
    return 1u;
}

void AppLocal_SetManualLed(uint8_t on)
{
    taskENTER_CRITICAL();
    s_led_manual = on ? 1u : 0u;
    update_led(HAL_GetTick());
    taskEXIT_CRITICAL();
}

uint8_t AppLocal_SetFlash(uint8_t mode)
{
    if (mode > APP_FLASH_MAX) return 0u;
    taskENTER_CRITICAL();
    s_flash = mode;
    s_storage = changed_storage_state();
    update_led(HAL_GetTick());
    taskEXIT_CRITICAL();
    return 1u;
}

uint8_t AppLocal_SetFormat(uint8_t format)
{
    if (format != 12u && format != 24u) return 0u;
    taskENTER_CRITICAL();
    s_format = format;
    s_storage = changed_storage_state();
    taskEXIT_CRITICAL();
    return 1u;
}

uint8_t AppLocal_SetFace(uint8_t face)
{
    if (face >= APP_FACE_COUNT || (face == APP_FACE_TODAY && !AppStore_Available())) return 0u;
    taskENTER_CRITICAL();
    int8_t direction = ((face + 1u) % APP_FACE_COUNT == s_face) ? -1 : 1;
    select_face(face, direction, HAL_GetTick());
    taskEXIT_CRITICAL();
    return 1u;
}

uint8_t AppLocal_SetDial(uint8_t dial)
{
    if (dial >= APP_DIAL_COUNT) return 0u;
    taskENTER_CRITICAL();
    if (s_state.mode == LOCAL_MODE_NORMAL) {
        select_face(APP_FACE_CLASSIC, dial < s_dial ? -1 : 1, HAL_GetTick());
    }
    if (dial != s_dial) {
        s_dial = dial;
        s_storage = changed_storage_state();
    }
    taskEXIT_CRITICAL();
    return 1u;
}

uint8_t AppLocal_GetDial(void)
{
    taskENTER_CRITICAL();
    uint8_t result = (uint8_t)(s_dial | ((s_font & SETTINGS_ENGLISH) >> 2));
    taskEXIT_CRITICAL();
    return result;
}

uint8_t AppLocal_SetAutoSeconds(uint8_t seconds)
{
    for (uint8_t i = 0u; i < 4u; ++i) {
        if (AUTO_SECONDS[i] == seconds) {
            taskENTER_CRITICAL();
            s_auto_index = i;
            announce(APP_NOTICE_AUTO, HAL_GetTick());
            s_storage = changed_storage_state();
            taskEXIT_CRITICAL();
            return 1u;
        }
    }
    return 0u;
}

uint8_t AppLocal_RestoreReal(void)
{
    taskENTER_CRITICAL();
    uint8_t restored = AppClock_RestoreReal();
    if (restored && Local_IsClockEdit(s_state.mode)) {
        Local_CancelEdit(&s_state);
    }
    announce(restored ? APP_NOTICE_RTC : APP_NOTICE_SYNC, HAL_GetTick());
    taskEXIT_CRITICAL();
    return restored;
}

uint8_t AppLocal_SetFont(uint8_t font)
{
    if (font >= CLOCK_FONT_COUNT) return 0u;
    taskENTER_CRITICAL();
    if ((s_font & SETTINGS_FONT_MASK) != font) {
        s_font = (uint8_t)((s_font & SETTINGS_ENGLISH) | font);
        s_storage = changed_storage_state();
    }
    taskEXIT_CRITICAL();
    return 1u;
}

uint8_t AppLocal_GetFont(void)
{
    taskENTER_CRITICAL();
    uint8_t font = s_font & SETTINGS_FONT_MASK;
    taskEXIT_CRITICAL();
    return font;
}

uint8_t AppLocal_SetTone(uint8_t tone)
{
    if (tone >= BUZZER_TONE_COUNT) return 0u;
    taskENTER_CRITICAL();
    if (s_tone != tone) {
        s_tone = tone;
        s_storage = changed_storage_state();
    }
    taskEXIT_CRITICAL();
    return 1u;
}

uint8_t AppLocal_GetTone(void)
{
    taskENTER_CRITICAL();
    uint8_t tone = s_tone;
    taskEXIT_CRITICAL();
    return tone;
}

uint8_t AppLocal_Sound(int8_t value)
{
    taskENTER_CRITICAL();
    if (value >= 0 && (uint8_t)value != s_sound) {
        s_sound = (uint8_t)value;
        s_storage = changed_storage_state();
    }
    uint8_t sound = s_sound;
    taskEXIT_CRITICAL();
    return sound;
}

uint8_t AppLocal_Burn(int8_t value)
{
    taskENTER_CRITICAL();
    if (value >= 0 && (uint8_t)(value ? 1u : 0u) != s_burn) {
        s_burn = (uint8_t)(value ? 1u : 0u);
        s_storage = changed_storage_state();
    }
    uint8_t burn = s_burn;
    taskEXIT_CRITICAL();
    return burn;
}

uint8_t AppLocal_Course(int8_t value)
{
    uint8_t stop = 0u;
    taskENTER_CRITICAL();
    if (value >= 0 && (uint8_t)(value ? 1u : 0u) != s_course_on) {
        s_course_on = (uint8_t)(value ? 1u : 0u);
        s_storage = changed_storage_state();
        stop = (uint8_t)(!s_course_on && s_course_ring);   /* 正响着课表铃时关掉 → 停铃 */
    }
    uint8_t course = s_course_on;
    taskEXIT_CRITICAL();
    if (stop) AppLocal_StopRing();
    return course;
}

/* ---------------------------------------------------------------- 存储 */

static uint8_t settings_crc(const uint8_t *data, uint8_t from, uint8_t to)
{
    uint8_t crc = 0u;
    for (uint8_t i = from; i <= to; ++i) {
        crc ^= data[i];
        for (uint8_t bit = 0u; bit < 8u; ++bit) {
            crc = (uint8_t)((crc << 1) ^ ((crc & 0x80u) ? 0x07u : 0u));
        }
    }
    return crc;
}

static uint8_t read_slot(uint8_t slot, ClockSettings *out, uint8_t data[SLOT_SIZE])
{
    uint8_t base = (uint8_t)(slot * SLOT_SIZE);

    for (uint8_t i = 0u; i < SLOT_SIZE; ++i) {
        data[i] = DS1302_ReadRAM((uint8_t)(base + i));
    }
    if (data[0] != SETTINGS_MAGIC || data[SLOT_SIZE - 1u] != settings_crc(data, 1u, SLOT_SIZE - 2u)) {
        return 0u;
    }
    out->font = 0u;
    out->tone = (data[2] & APP_STORE_TONE_MASK) >> APP_STORE_TONE_SHIFT;
    out->sound = (data[4] & APP_STORE_TONE_MASK) >> APP_STORE_TONE_SHIFT;
    for (uint8_t i = 0u; i < LOCAL_ALARM_COUNT; ++i) {
        uint8_t hour = data[2u + i * 2u];
        if (i < 2u) hour &= (uint8_t)~APP_STORE_TONE_MASK;
        uint8_t minute = (uint8_t)(data[3u + i * 2u] & 0x3Fu);
        uint8_t enabled = (uint8_t)((data[3u + i * 2u] & 0x40u) ? 1u : 0u);
        if (hour > 23u || minute > 59u) return 0u;
        out->alarms[i].enabled = enabled;
        out->alarms[i].hour = hour;
        out->alarms[i].minute = minute;
        out->font |= (uint8_t)((data[3u + i * 2u] >> 7) << i);
    }
    out->flash = (uint8_t)(data[12] & 3u);
    out->format = (uint8_t)((data[12] & 4u) ? 24u : 12u);
    out->auto_index = (uint8_t)((data[12] >> 3) & 3u);
    out->dial = (uint8_t)((data[12] & SETTINGS_DIAL) ? (data[12] >> 5) & 3u : 0u);
    if (out->dial >= APP_DIAL_COUNT) out->dial = 0u;
    out->burn = (uint8_t)(data[13] & 1u);
    out->course = (uint8_t)((data[13] >> 1) & 1u);
    out->font = valid_font_settings(out->font);
    return 1u;
}

void AppLocal_RestoreSettings(void)
{
    ClockSettings a, b;
    uint8_t data_a[SLOT_SIZE], data_b[SLOT_SIZE];
    uint8_t valid_a = read_slot(0u, &a, data_a);
    uint8_t valid_b = read_slot(1u, &b, data_b);
    uint8_t difference = (uint8_t)(data_b[1] - data_a[1]);
    s_saved_slot = (uint8_t)(valid_b && (!valid_a || (difference && difference < 128u)));
    const ClockSettings *chosen = s_saved_slot ? &b : &a;
    AppStoreData stored;
    if (valid_a || valid_b) s_generation = s_saved_slot ? data_b[1] : data_a[1];

    /* 优先用外接 Flash 里的记录；没有 Flash 或记录无效时才退回 DS1302 后备 RAM */
    if (AppStore_Load(&stored)) {
        taskENTER_CRITICAL();
        for (uint8_t i = 0u; i < LOCAL_ALARM_COUNT; ++i) {
            Local_SetAlarm(&s_state, i, &stored.alarms[i]);
        }
        memcpy(s_days, stored.days, sizeof(s_days));
        s_forecast_date = stored.forecast_date;
        s_forecast_valid = stored.forecast_valid;
        s_saved_forecast_revision = ++s_forecast_revision;
        s_flash = stored.flash;
        s_format = stored.format;
        s_auto_index = stored.auto_index;
        s_font = valid_font_settings(stored.font);
        s_tone = stored.tone < BUZZER_TONE_COUNT ? stored.tone : 0u;
        s_sound = stored.sound;
        s_burn = stored.burn ? 1u : 0u;
        s_course_on = stored.course ? 1u : 0u;
        s_face = APP_FACE_CLASSIC;
        s_dial = stored.dial < APP_DIAL_COUNT ? stored.dial : 0u;
        s_direction = 1;
        s_face_at = HAL_GetTick();
        settings_snapshot_locked(&s_saved);
        s_saved_valid = s_storage = 1u;
        taskEXIT_CRITICAL();
        return;
    }

    if (!valid_a && !valid_b) return;

    taskENTER_CRITICAL();
    for (uint8_t i = 0u; i < LOCAL_ALARM_COUNT; ++i) {
        Local_SetAlarm(&s_state, i, &chosen->alarms[i]);
    }
    s_flash = chosen->flash;
    s_format = chosen->format;
    s_auto_index = chosen->auto_index;
    s_font = chosen->font;
    s_tone = chosen->tone < BUZZER_TONE_COUNT ? chosen->tone : 0u;
    s_sound = chosen->sound;
    s_burn = chosen->burn ? 1u : 0u;
    s_course_on = chosen->course ? 1u : 0u;
    /* 复位回到主页面，并恢复主表盘样式。 */
    s_face = APP_FACE_CLASSIC;
    s_dial = chosen->dial;
    s_direction = 1;
    s_face_at = HAL_GetTick();
    s_saved = *chosen;
    s_saved_valid = s_storage = (uint8_t)!AppStore_Available();
    taskEXIT_CRITICAL();
}

void AppLocal_SaveSettings(void)
{
    ClockSettings value = settings_snapshot();
    uint8_t data[SLOT_SIZE], check[SLOT_SIZE];
    uint8_t slot = (uint8_t)(s_saved_slot ^ 1u);
    uint8_t base = (uint8_t)(slot * SLOT_SIZE);
    uint32_t now_ms = HAL_GetTick();
    uint8_t need_settings = (uint8_t)(!s_saved_valid || !settings_equal(&value, &s_saved));
    uint8_t use_flash = AppStore_Available();
    AppStoreData stored;
    uint32_t revision;
    taskENTER_CRITICAL();
    revision = s_forecast_revision;
    stored.forecast_valid = s_forecast_valid;
    stored.forecast_date = s_forecast_date;
    memcpy(stored.days, s_days, sizeof(s_days));
    taskEXIT_CRITICAL();
    if ((!need_settings && (!use_flash || revision == s_saved_forecast_revision)) ||
        (s_save_failed && (now_ms - s_last_save_ms) < 2000u)) return;

    data[0] = SETTINGS_MAGIC;
    data[1] = (uint8_t)(s_generation + 1u);
    for (uint8_t i = 0u; i < LOCAL_ALARM_COUNT; ++i) {
        data[2u + i * 2u] = value.alarms[i].hour;
        /* Minute bits 0–5 and enable bit 6 retain their original format. */
        data[3u + i * 2u] = (uint8_t)((value.alarms[i].minute & 0x3Fu) |
                                      (value.alarms[i].enabled ? 0x40u : 0u) |
                                      (((value.font >> i) & 1u) << 7));
    }
    data[2] |= (uint8_t)(value.tone << APP_STORE_TONE_SHIFT);
    data[4] |= (uint8_t)(value.sound << APP_STORE_TONE_SHIFT);
    data[12] = (uint8_t)(value.flash | (value.format == 24u ? 4u : 0u) |
                         (value.auto_index << 3) | (value.dial << 5) | SETTINGS_DIAL);
    data[13] = (uint8_t)((value.burn & 1u) | ((value.course & 1u) << 1));
    data[14] = settings_crc(data, 1u, 13u);

    /* Commit marker last, preserving the previous slot during a power loss. */
    uint8_t rtc_saved = 0u;
    if (need_settings) {
        /* Only the higher-priority RTC task shares this bus. No RTOS wait is
           used until the short DS1302 RAM transaction has finished. */
        vTaskSuspendAll();
        DS1302_WriteProtect(0u);
        DS1302_WriteRAM(base, 0u);
        for (uint8_t i = 1u; i < SLOT_SIZE; ++i) {
            DS1302_WriteRAM((uint8_t)(base + i), data[i]);
        }
        DS1302_WriteRAM(base, SETTINGS_MAGIC);
        DS1302_WriteProtect(1u);
        ClockSettings verified;
        rtc_saved = (uint8_t)(read_slot(slot, &verified, check) && memcmp(data, check, SLOT_SIZE) == 0);
        (void)xTaskResumeAll();
    }
    s_last_save_ms = now_ms;
    if (use_flash) {
        memcpy(stored.alarms, value.alarms, sizeof(value.alarms));
        stored.flash = value.flash;
        stored.format = value.format;
        stored.dial = value.dial;
        stored.auto_index = value.auto_index;
        stored.font = value.font;
        stored.tone = value.tone;
        stored.sound = value.sound;
        stored.burn = value.burn;
        stored.course = value.course;
        s_save_failed = (uint8_t)!AppStore_Save(&stored);
    } else {
        s_save_failed = (uint8_t)!rtc_saved;
    }
    taskENTER_CRITICAL();
    if (!s_save_failed) {
        s_saved = value;
        s_saved_valid = 1u;
        s_saved_forecast_revision = revision;
    }
    if (rtc_saved) {
        s_saved_slot = slot;
        s_generation = data[1];
    }
    s_storage = changed_storage_state();
    if (!s_storage && s_save_failed) s_storage = 2u;
    taskEXIT_CRITICAL();
}
