/*
 * local_core.c —— 本地按键 / 调时 / 多闹钟状态机（无 HAL、无 RTOS）
 *
 * 设计原则：
 * 1. 按键只产生“按下边沿”事件，长按不会连发；连发由上层决定（当前不做）。
 * 2. 编辑时只改 draft，不直接写 RTC；提交时返回 ACTION_COMMIT_TIME，
 *    由上层通过 AppClock_QueueTime() 交给 RtcTask，避免多任务同时碰 DS1302。
 * 3. 5 组闹钟各自记录“今天已触发”的日期，200ms 轮询不会漏，也不会在 59 秒内反复响。
 * 4. 响铃超时 60 秒自动停，避免无人值守时长鸣。
 * 5. 闹钟页的上下移动（K3/K4）在主界面完成，不改变 mode；K2 才进入编辑。
 */

#include "local_core.h"

#include <string.h>

static uint32_t local_ymd(const LocalNow *now)
{
    return (uint32_t)now->year * 10000u + (uint32_t)now->month * 100u + (uint32_t)now->day;
}

static uint8_t local_index_ok(uint8_t index)
{
    return (uint8_t)(index < LOCAL_ALARM_COUNT);
}

static void local_default_alarm(LocalAlarm *alarm)
{
    alarm->enabled = 0u;
    alarm->hour = 7u;
    alarm->minute = 0u;
}

static void local_clamp_alarm(LocalAlarm *alarm)
{
    if (alarm == 0) {
        return;
    }
    if (alarm->hour > 23u) {
        alarm->hour = 7u;
        alarm->enabled = 0u;
    }
    if (alarm->minute > 59u) {
        alarm->minute = 0u;
        alarm->enabled = 0u;
    }
    alarm->enabled = alarm->enabled ? 1u : 0u;
}

uint8_t Local_AlarmValid(const LocalAlarm *alarm)
{
    return (uint8_t)(alarm != 0 && alarm->hour <= 23u && alarm->minute <= 59u);
}

void Local_Init(LocalState *s)
{
    if (s == 0) {
        return;
    }
    (void)memset(s, 0, sizeof(*s));
    s->mode = LOCAL_MODE_NORMAL;
    s->blink_on = 1u;
    s->selected = 0u;
    s->editing = 0u;
    for (uint8_t i = 0u; i < LOCAL_ALARM_COUNT; ++i) {
        local_default_alarm(&s->alarms[i]);
    }
}

void Local_SetAlarm(LocalState *s, uint8_t index, const LocalAlarm *alarm)
{
    if (s == 0 || !local_index_ok(index)) {
        return;
    }
    if (alarm != 0 && Local_AlarmValid(alarm)) {
        s->alarms[index] = *alarm;
        local_clamp_alarm(&s->alarms[index]);
    } else {
        local_default_alarm(&s->alarms[index]);
    }
    s->last_trigger_ymd[index] = 0u;
}

void Local_SetAlarmConfig(LocalState *s, uint8_t index, const LocalAlarm *alarm, const LocalNow *now)
{
    if (s == 0 || alarm == 0 || !Local_AlarmValid(alarm) || !local_index_ok(index)) {
        return;
    }
    s->alarms[index] = *alarm;
    s->alarms[index].enabled = alarm->enabled ? 1u : 0u;
    if (s->alarms[index].enabled && now != 0 &&
        now->hour == s->alarms[index].hour && now->minute == s->alarms[index].minute) {
        /* 设成当前分钟：标记今天已触发，避免立刻响 */
        s->last_trigger_ymd[index] = local_ymd(now);
    } else {
        s->last_trigger_ymd[index] = 0u;
    }
}

void Local_GetAlarm(const LocalState *s, uint8_t index, LocalAlarm *out)
{
    if (out == 0) {
        return;
    }
    if (s == 0 || !local_index_ok(index)) {
        local_default_alarm(out);
        return;
    }
    *out = s->alarms[index];
}

uint8_t Local_MoveSelection(LocalState *s, int8_t delta)
{
    if (s == 0) {
        return 0u;
    }
    if (delta > 0) {
        if (s->selected + 1u < LOCAL_ALARM_COUNT) ++s->selected;
    } else if (delta < 0) {
        if (s->selected > 0u) --s->selected;
    }
    return s->selected;
}

uint8_t Local_ToggleAlarm(LocalState *s, uint8_t index, const LocalNow *now)
{
    if (s == 0 || !local_index_ok(index)) {
        return 0u;
    }
    s->alarms[index].enabled = s->alarms[index].enabled ? 0u : 1u;
    if (s->alarms[index].enabled && now != 0 &&
        now->hour == s->alarms[index].hour && now->minute == s->alarms[index].minute) {
        s->last_trigger_ymd[index] = local_ymd(now);
    } else {
        s->last_trigger_ymd[index] = 0u;
    }
    return s->alarms[index].enabled;
}

void Local_StopRing(LocalState *s)
{
    if (s != 0 && s->mode == LOCAL_MODE_RINGING) {
        s->mode = LOCAL_MODE_NORMAL;
        s->ringing = 0u;
    }
}

void Local_CancelEdit(LocalState *s)
{
    if (s == 0) {
        return;
    }
    if (Local_IsEditing(s->mode)) {
        s->mode = LOCAL_MODE_NORMAL;
    }
}

void Local_BeginAlarmEdit(LocalState *s)
{
    if (s == 0 || !local_index_ok(s->selected)) {
        return;
    }
    s->editing = s->selected;
    s->draft_hour = s->alarms[s->editing].hour;
    s->draft_minute = s->alarms[s->editing].minute;
    s->draft_second = 0u;
    s->mode = LOCAL_MODE_SET_ALARM_HOUR;
}

static uint8_t step_draft(uint8_t value, uint8_t limit, LocalKey key)
{
    if (key == LOCAL_KEY_K3) return (uint8_t)((value + 1u) % limit);
    if (key == LOCAL_KEY_K4) return (uint8_t)((value + limit - 1u) % limit);
    return value;
}

LocalAction Local_OnKey(LocalState *s, LocalKey key, const LocalNow *now)
{
    if (s == 0 || now == 0 || key >= LOCAL_KEY_K6) {
        return LOCAL_ACTION_NONE;
    }

    /* K1–K5 在响铃时优先止铃。 */
    if (s->mode == LOCAL_MODE_RINGING) {
        s->mode = LOCAL_MODE_NORMAL;
        s->ringing = 0u;
        return LOCAL_ACTION_STOP_RING;
    }
    if (key == LOCAL_KEY_K2 && Local_IsEditing(s->mode)) {
        Local_CancelEdit(s);
        return LOCAL_ACTION_NONE;
    }

    switch (s->mode) {
    case LOCAL_MODE_NORMAL:
        /* 主界面只有“确定”和时间设置，翻页与闹钟页光标由 AppLocal 处理 */
        if (key == LOCAL_KEY_K1) {
            s->draft_hour = now->hour;
            s->draft_minute = now->minute;
            s->draft_second = now->second;
            s->mode = LOCAL_MODE_SET_HOUR;
        } else if (key == LOCAL_KEY_K5) {
            /* K5：一键开/关当前高亮的闹钟，不影响草稿 */
            (void)Local_ToggleAlarm(s, s->selected, now);
            return LOCAL_ACTION_SAVE_ALARM;
        }
        break;

    case LOCAL_MODE_SET_HOUR:
    case LOCAL_MODE_SET_ALARM_HOUR:
        s->draft_hour = step_draft(s->draft_hour, 24u, key);
        if (key == LOCAL_KEY_K1)
            s->mode = s->mode == LOCAL_MODE_SET_HOUR ? LOCAL_MODE_SET_MINUTE : LOCAL_MODE_SET_ALARM_MINUTE;
        break;

    case LOCAL_MODE_SET_MINUTE:
        s->draft_minute = step_draft(s->draft_minute, 60u, key);
        if (key == LOCAL_KEY_K1) s->mode = LOCAL_MODE_SET_SECOND;
        else if (key == LOCAL_KEY_K5) s->mode = LOCAL_MODE_SET_HOUR;
        break;

    case LOCAL_MODE_SET_SECOND:
        s->draft_second = step_draft(s->draft_second, 60u, key);
        if (key == LOCAL_KEY_K1) {
            s->mode = LOCAL_MODE_NORMAL;
            return LOCAL_ACTION_COMMIT_TIME;
        }
        if (key == LOCAL_KEY_K5) s->mode = LOCAL_MODE_SET_MINUTE;
        break;

    case LOCAL_MODE_SET_ALARM_MINUTE:
        s->draft_minute = step_draft(s->draft_minute, 60u, key);
        if (key == LOCAL_KEY_K1) {
            if (local_index_ok(s->editing)) {
                LocalAlarm alarm = {1u, s->draft_hour, s->draft_minute};
                Local_SetAlarmConfig(s, s->editing, &alarm, now);
                s->selected = s->editing;
            }
            s->mode = LOCAL_MODE_NORMAL;
            return LOCAL_ACTION_SAVE_ALARM;
        }
        if (key == LOCAL_KEY_K5) s->mode = LOCAL_MODE_SET_ALARM_HOUR;
        break;

    case LOCAL_MODE_RINGING:
    default:
        break;
    }

    return LOCAL_ACTION_NONE;
}

LocalAction Local_Tick(LocalState *s, const LocalNow *now, uint32_t now_ms)
{
    if (s == 0 || now == 0) {
        return LOCAL_ACTION_NONE;
    }

    /* 500ms 闪烁相位：0~499ms 亮，500~999ms 灭 */
    s->blink_on = (uint8_t)(((now_ms / LOCAL_BLINK_MS) & 1u) == 0u ? 1u : 0u);

    if (s->mode == LOCAL_MODE_RINGING) {
        if ((uint32_t)(now_ms - s->ring_started_ms) >= LOCAL_RING_TIMEOUT_MS) {
            s->mode = LOCAL_MODE_NORMAL;
            s->ringing = 0u;
            return LOCAL_ACTION_STOP_RING;
        }
        return LOCAL_ACTION_NONE;
    }

    /* 编辑中不触发闹钟，避免用户正在调时时被突然响铃打断 */
    if (s->mode != LOCAL_MODE_NORMAL) {
        return LOCAL_ACTION_NONE;
    }

    if (!now->rtc_ok) {
        return LOCAL_ACTION_NONE;
    }

    for (uint8_t i = 0u; i < LOCAL_ALARM_COUNT; ++i) {
        if (!s->alarms[i].enabled) continue;
        if (now->hour != s->alarms[i].hour || now->minute != s->alarms[i].minute) continue;
        {
            uint32_t ymd = local_ymd(now);
            if (s->last_trigger_ymd[i] == ymd) continue;
            s->last_trigger_ymd[i] = ymd;
            s->ring_index = i;
            s->selected = i;
            s->mode = LOCAL_MODE_RINGING;
            s->ringing = 1u;
            s->ring_started_ms = now_ms;
            return LOCAL_ACTION_START_RING;
        }
    }

    return LOCAL_ACTION_NONE;
}

void Local_GetView(const LocalState *s, LocalMode *mode, uint8_t *draft_hour,
                   uint8_t *draft_minute, uint8_t *draft_second, uint8_t *blink_on,
                   uint8_t *selected, LocalAlarm *alarm)
{
    if (s == 0) {
        if (mode) *mode = LOCAL_MODE_NORMAL;
        if (draft_hour) *draft_hour = 0u;
        if (draft_minute) *draft_minute = 0u;
        if (draft_second) *draft_second = 0u;
        if (blink_on) *blink_on = 1u;
        if (selected) *selected = 0u;
        if (alarm) local_default_alarm(alarm);
        return;
    }
    if (mode) *mode = s->mode;
    if (draft_hour) *draft_hour = s->draft_hour;
    if (draft_minute) *draft_minute = s->draft_minute;
    if (draft_second) *draft_second = s->draft_second;
    if (blink_on) *blink_on = s->blink_on;
    if (selected) *selected = s->selected;
    if (alarm) {
        if (local_index_ok(s->selected)) *alarm = s->alarms[s->selected];
        else local_default_alarm(alarm);
    }
}
