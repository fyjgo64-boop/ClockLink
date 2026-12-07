/*
 * local_core.h —— 本地按键 / 调时 / 多闹钟的纯 C 状态机
 *
 * 这个文件不包含 HAL、不包含 FreeRTOS、不碰任何外设，所以可以在 PC 上
 * 用 gcc 直接编译测试。HAL 胶水在 app_local.c / app_keys.c / app_buzzer.c。
 *
 * 键位约定（可改，见 app_keys.c）：
 *   K1 = 确定：主界面进调时，闹钟页进所选闹钟的时间设置，编辑中下一步 / 保存
 *   K2 = 切换：主界面翻表盘，编辑中取消
 *   K3 = 加 / 光标下移      K4 = 减 / 光标上移
 *   K5 = 闹钟开关（切换闹钟页高亮的那一组）
 *   K6 = 按住显示帮助，松开恢复当前界面
 *
 * 闹钟页（第三个表盘，取代原来的"精确"界面）：
 *   K3/K4 在 5 组之间移动光标，停留项整行反白并闪烁；
 *   K1 进入该项时间设置，K5 直接开关该项，K2 翻页离开。
 *
 * 操作流程：
 *   调时：K1 依次进入小时、分钟、秒、保存，K3/K4 调当前字段，K2 取消
 *   调闹钟：K1 进入（闹钟页）-> K3/K4 调 -> K1 下一步 -> K1 保存并启用，K2 取消
 *   响铃：K1–K5 停止；60 秒自动停止
 */

#ifndef LOCAL_CORE_H
#define LOCAL_CORE_H

#include <stdint.h>

#define LOCAL_KEY_COUNT 6u
#define LOCAL_RING_TIMEOUT_MS 60000u
#define LOCAL_BLINK_MS 500u

/* 闹钟组数：闹钟页最多显示这么多项 */
#define LOCAL_ALARM_COUNT 5u

typedef enum {
    LOCAL_KEY_K1 = 0,
    LOCAL_KEY_K2,
    LOCAL_KEY_K3,
    LOCAL_KEY_K4,
    LOCAL_KEY_K5,
    LOCAL_KEY_K6,
    LOCAL_KEY_K1_HELD
} LocalKey;

typedef enum {
    LOCAL_MODE_NORMAL = 0,
    LOCAL_MODE_SET_HOUR,
    LOCAL_MODE_SET_MINUTE,
    LOCAL_MODE_SET_ALARM_HOUR,
    LOCAL_MODE_SET_ALARM_MINUTE,
    LOCAL_MODE_RINGING,
    LOCAL_MODE_SET_SECOND
} LocalMode;

static inline uint8_t Local_IsClockEdit(LocalMode mode)
{
    return (uint8_t)(mode == LOCAL_MODE_SET_HOUR || mode == LOCAL_MODE_SET_MINUTE ||
                     mode == LOCAL_MODE_SET_SECOND);
}

static inline uint8_t Local_IsEditing(LocalMode mode)
{
    return (uint8_t)(Local_IsClockEdit(mode) || mode == LOCAL_MODE_SET_ALARM_HOUR ||
                     mode == LOCAL_MODE_SET_ALARM_MINUTE);
}

typedef struct {
    uint8_t enabled;   /* 0/1 */
    uint8_t hour;      /* 0-23 */
    uint8_t minute;    /* 0-59 */
} LocalAlarm;

typedef struct {
    uint16_t year;
    uint8_t month;
    uint8_t day;
    uint8_t hour;
    uint8_t minute;
    uint8_t second;
    uint8_t rtc_ok;
} LocalNow;

typedef struct {
    LocalMode mode;
    LocalAlarm alarms[LOCAL_ALARM_COUNT];
    uint8_t selected;      /* 闹钟页高亮项 0..LOCAL_ALARM_COUNT-1 */
    uint8_t editing;       /* 正在编辑的闹钟下标 */
    uint8_t draft_hour;
    uint8_t draft_minute;
    uint8_t draft_second;
    uint8_t blink_on;
    uint8_t ringing;
    uint8_t ring_index;    /* 正在响的闹钟下标 */
    uint32_t ring_started_ms;
    uint32_t last_trigger_ymd[LOCAL_ALARM_COUNT];   /* 0 = 今天还没触发 */
} LocalState;

typedef enum {
    LOCAL_ACTION_NONE = 0,
    LOCAL_ACTION_COMMIT_TIME,    /* 提交本地临时时钟 */
    LOCAL_ACTION_SAVE_ALARM,     /* 保存并启用当前编辑的闹钟 */
    LOCAL_ACTION_START_RING,
    LOCAL_ACTION_STOP_RING
} LocalAction;

/* 初始化：5 组闹钟全部关闭，时间 07:00。 */
void Local_Init(LocalState *s);

/* 外部（例如从 DS1302 RAM）恢复某一组闹钟。非法值会被修正为关闭。 */
void Local_SetAlarm(LocalState *s, uint8_t index, const LocalAlarm *alarm);

/* 上位机设置闹钟：校验后写入；若设成当前分钟，标记今天已触发。 */
void Local_SetAlarmConfig(LocalState *s, uint8_t index, const LocalAlarm *alarm, const LocalNow *now);

/* 读取某一组闹钟；index 越界返回关闭的 07:00。 */
void Local_GetAlarm(const LocalState *s, uint8_t index, LocalAlarm *out);

/* 列表选择：delta=+1 下一项，-1 上一项，首尾循环。返回新的下标。 */
uint8_t Local_MoveSelection(LocalState *s, int8_t delta);

/* 直接切换某一组闹钟的启用状态（K5 / 上位机），返回切换后的 enabled。 */
uint8_t Local_ToggleAlarm(LocalState *s, uint8_t index, const LocalNow *now);

/* 停止响铃（不改变闹钟开关）。 */
void Local_StopRing(LocalState *s);

/* PC 校时等外部操作发生时调用：取消正在进行的编辑，但不打断响铃。 */
void Local_CancelEdit(LocalState *s);

/* 闹钟页按“确定”时调用：把光标所在那组装进草稿，进入 SET_ALARM_HOUR。 */
void Local_BeginAlarmEdit(LocalState *s);

/* 处理一次消抖后的按键事件或一次加减连发。 */
LocalAction Local_OnKey(LocalState *s, LocalKey key, const LocalNow *now);

/* 每 10ms~100ms 调用：更新闪烁、闹钟触发、60 秒自动停。 */
LocalAction Local_Tick(LocalState *s, const LocalNow *now, uint32_t now_ms);

/* 给显示任务用的只读快照。 */
void Local_GetView(const LocalState *s, LocalMode *mode, uint8_t *draft_hour,
                   uint8_t *draft_minute, uint8_t *draft_second, uint8_t *blink_on,
                   uint8_t *selected, LocalAlarm *alarm);

/* 配置是否合法（小时/分钟范围 + enabled 归一化）。 */
uint8_t Local_AlarmValid(const LocalAlarm *alarm);

#endif /* LOCAL_CORE_H */
