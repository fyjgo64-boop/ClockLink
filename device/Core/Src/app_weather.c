#include "main.h"
#include "FreeRTOS.h"
#include "task.h"
#include "app_weather.h"

static AppWeather_t weather;
static uint32_t received, lifetime, revision;

static void expire_weather(void)
{
    if (weather.valid && HAL_GetTick() - received >= lifetime) {
        weather.valid = 0u;
        ++revision;
    }
}

void AppWeather_Init(void)
{
    weather = (AppWeather_t){0};
    weather.aqi = APP_AQI_UNKNOWN;
    revision = 0u;
}

uint8_t AppWeather_SetDetail(int16_t temp, uint8_t humidity, uint8_t kind, uint16_t age, uint16_t aqi)
{
    if (temp < -40 || temp > 60 || humidity > 100u || kind > APP_WEATHER_KIND_MAX || age > 1800u ||
        (aqi != APP_AQI_UNKNOWN && aqi > APP_AQI_MAX)) return 0u;
    taskENTER_CRITICAL();
    weather = (AppWeather_t){temp, humidity, age < 1800u, kind, aqi};
    received = HAL_GetTick();
    lifetime = (1800u - age) * 1000u;
    ++revision;
    taskEXIT_CRITICAL();
    return 1u;
}

uint8_t AppWeather_Set(int16_t temp, uint8_t humidity)
{
    return AppWeather_SetDetail(temp, humidity, 0u, 0u, APP_AQI_UNKNOWN);
}

uint8_t AppWeather_Get(AppWeather_t *out)
{
    if (!out) return 0u;
    taskENTER_CRITICAL();
    expire_weather();
    *out = weather;
    taskEXIT_CRITICAL();
    return out->valid;
}

uint32_t AppWeather_Revision(void)
{
    uint32_t value;
    taskENTER_CRITICAL();
    expire_weather();
    value = revision;
    taskEXIT_CRITICAL();
    return value;
}
