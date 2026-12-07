#ifndef APP_WEATHER_H
#define APP_WEATHER_H

#include <stdint.h>

/* aqi 用这个值表示"还没收到空气质量数据" */
#define APP_AQI_UNKNOWN 0xFFFFu
#define APP_AQI_MAX     500u
#define APP_WEATHER_KIND_MAX 9u

typedef struct {
    int16_t temp_c;      /* 室外温度，整数摄氏度 */
    uint8_t humidity;    /* 室外湿度 % */
    uint8_t valid, kind; /* 0 未知，1 晴，2 局部多云，3 雨，4 雪，5 雾，6 雷雨，7 阴，8 晴间少云，9 多云 */
    uint16_t aqi;        /* 室外空气质量指数 0~500，APP_AQI_UNKNOWN 表示无数据 */
} AppWeather_t;

void AppWeather_Init(void);
uint8_t AppWeather_Set(int16_t temp_c, uint8_t humidity);
uint8_t AppWeather_SetDetail(int16_t temp_c, uint8_t humidity, uint8_t kind, uint16_t age, uint16_t aqi);
uint32_t AppWeather_Revision(void);
uint8_t AppWeather_Get(AppWeather_t *out);

#endif
