/*
 * app_store.h —— 掉电存储：闹钟、显示设置、7 天天气
 *
 * 外接 W25Q16 用两个 4 KB 扇区做 A/B 轮换：每次保存写另一个扇区并递增序号，
 * 断电写到一半时上一条记录仍然完整，和 DS1302 后备 RAM 的双槽思路一致。
 * 没有焊 Flash 时（W25Q_Init 读不到 ID）整套接口自动退化为“不可用”，
 * 固件继续用 DS1302 后备 RAM 存设置。
 */

#ifndef APP_STORE_H
#define APP_STORE_H

#include <stdint.h>
#include "local_core.h"

#define APP_STORE_DAYS 7u
/* Spare upper bits in alarm hours 1 and 2 store ringtone and clock sounds. */
#define APP_STORE_TONE_SHIFT 5u
#define APP_STORE_TONE_MASK 0x60u

typedef struct {
    int8_t low_c;      /* 当天最低温 */
    int8_t high_c;     /* 当天最高温 */
    uint8_t humidity;  /* 0-100 */
    uint8_t kind;      /* 与 app_weather.h 的天气类别一致 */
    uint16_t aqi;      /* 0-500，0xFFFF = 无数据 */
} AppStoreDay;

typedef struct {
    LocalAlarm alarms[LOCAL_ALARM_COUNT];
    uint8_t flash, format, dial, auto_index, font;
    AppStoreDay days[APP_STORE_DAYS];
    uint32_t forecast_date; /* YYYYMMDD on the board at reception, zero when unknown. */
    uint8_t forecast_valid;
    uint8_t tone, sound;
    uint8_t burn;           /* 1 = 防烧屏动画开，0 = 画面完全静止 */
    uint8_t course;         /* 1 = 课表闹钟启用，0 = 只存课表不响铃 */
} AppStoreData;

/* 初始化 Flash（读 JEDEC ID）；返回 1 表示芯片在线 */
uint8_t AppStore_Init(void);

/* 芯片是否可用 */
uint8_t AppStore_Available(void);

/* 读最新一条有效记录；返回 1 表示读到了 */
uint8_t AppStore_Load(AppStoreData *out);

/* 写一条新记录（自动选另一个扇区并递增序号）；返回 1 成功 */
uint8_t AppStore_Save(const AppStoreData *in);

/* Match a dated minute against the newest committed course schedule.
 * Returns -1 on an SPI error so the caller can retry. */
int8_t AppStore_CourseDue(uint32_t minute);
/* Frame reference for a real RTC date, or 0 / UINT32_MAX for missing / busy. */
uint32_t AppStore_DayFrame(uint32_t date, uint32_t page);
uint8_t AppStore_ReadDayFrame(uint32_t frame, uint8_t *pixels);
/* Older desktop clients do not know which compressed slot is active. */
uint8_t AppStore_AllowLegacyTermWrite(void);
uint8_t AppStore_DayPages(void);
uint16_t AppStore_NextCourse(uint32_t date, uint16_t minute, uint8_t *page);

#endif /* APP_STORE_H */
