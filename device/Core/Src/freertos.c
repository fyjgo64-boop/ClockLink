/* USER CODE BEGIN Header */
/**
  ******************************************************************************
  * File Name          : freertos.c
  * Description        : Code for freertos applications
  ******************************************************************************
  */
/* USER CODE END Header */

#include "FreeRTOS.h"
#include "task.h"
#include "main.h"
#include "cmsis_os.h"

/* USER CODE BEGIN Includes */
#include "oled.h"
#include "ds1302.h"
#include "app_clock.h"
#include "ds18b20.h"
#include "app_comm.h"
#include "app_local.h"
#include "app_buzzer.h"
#include "app_render.h"
#include "app_weather.h"
#include "fw_update.h"
#include <string.h>
/* USER CODE END Includes */

#define RTC_SAMPLE_MS 10u
#define RTC_FAILED_READS 3u

/* Private variables ---------------------------------------------------------*/
osThreadId_t RtcTaskHandle;
const osThreadAttr_t RtcTask_attributes = {
  .name = "RtcTask",
  /* Keil reports a 720-byte W25Q16 restore path, before exception stacking. */
  .stack_size = 1024u,
  .priority = (osPriority_t) osPriorityAboveNormal,
};

osThreadId_t DisplayTaskHandle;
const osThreadAttr_t DisplayTask_attributes = {
  .name = "DisplayTask",
  .stack_size = 256 * 4,
  .priority = (osPriority_t) osPriorityNormal,
};

osThreadId_t SensorTaskHandle;
const osThreadAttr_t SensorTask_attributes = {
  .name = "SensorTask",
  .stack_size = 128 * 4,
  .priority = (osPriority_t) osPriorityHigh,
};

static osThreadId_t CommTaskHandle;
static const osThreadAttr_t CommTask_attributes = {
  .name = "CommTask",
  /* 持续串口读写实测需要为协议格式化、Flash 调用和任务切换留出栈余量。 */
  .stack_size = 1152u,
  .priority = (osPriority_t) osPriorityNormal,
};

static osThreadId_t LocalTaskHandle;
static const osThreadAttr_t LocalTask_attributes = {
  .name = "LocalTask",
  .stack_size = 192 * 4,
  .priority = (osPriority_t) osPriorityNormal,
};

static osThreadId_t SettingsTaskHandle;
static StaticTask_t SettingsTaskControl;
static StackType_t SettingsTaskStack[256];
static const osThreadAttr_t SettingsTask_attributes = {
  .name = "SettingsTask",
  .cb_mem = &SettingsTaskControl,
  .cb_size = sizeof(SettingsTaskControl),
  .stack_mem = SettingsTaskStack,
  .stack_size = sizeof(SettingsTaskStack),
  .priority = (osPriority_t) osPriorityBelowNormal,
};

static void StartCommTask(void *argument);
static void StartLocalTask(void *argument);
static void StartSettingsTask(void *argument);

/* Private function prototypes -----------------------------------------------*/
void StartRtcTask(void *argument);
void StartDisplayTask(void *argument);
void StartSensorTask(void *argument);

void MX_FREERTOS_Init(void);

void MX_FREERTOS_Init(void)
{
  AppClock_Init();

  RtcTaskHandle = osThreadNew(StartRtcTask, NULL, &RtcTask_attributes);
  DisplayTaskHandle = osThreadNew(StartDisplayTask, NULL, &DisplayTask_attributes);
  SensorTaskHandle = osThreadNew(StartSensorTask, NULL, &SensorTask_attributes);
  CommTaskHandle = osThreadNew(StartCommTask, NULL, &CommTask_attributes);
  LocalTaskHandle = osThreadNew(StartLocalTask, NULL, &LocalTask_attributes);
  SettingsTaskHandle = osThreadNew(StartSettingsTask, NULL, &SettingsTask_attributes);

  if (!RtcTaskHandle || !DisplayTaskHandle || !SensorTaskHandle ||
      !CommTaskHandle || !LocalTaskHandle || !SettingsTaskHandle) Error_Handler();
}

void vApplicationStackOverflowHook(TaskHandle_t task, char *name)
{
  (void)task;
  (void)name;
  Error_Handler();
}

/* ------------------------------------------------------------------------- */
/* RTC 任务以固定频率读取 DS1302，换秒时唤醒蜂鸣器和显示任务。                  */
/* ------------------------------------------------------------------------- */
void StartRtcTask(void *argument)
{
  DS1302_Time_t t;

  (void)argument;
  DS1302_Init();
  AppLocal_RestoreSettings();
  xTaskNotifyGive((TaskHandle_t)SettingsTaskHandle);
  const TickType_t sample_ticks = pdMS_TO_TICKS(RTC_SAMPLE_MS);
  TickType_t last_wake = xTaskGetTickCount();
  uint8_t failed_reads = 0u;

  for (;;)
  {
    DS1302_Time_t request;
    uint8_t changed = 0u;
    uint8_t requested = AppClock_TakeQueuedTime(&request);

    if (requested)
    {
      DS1302_SetTime(&request);
    }

    uint8_t running = DS1302_GetTime(&t);
    if (running)
    {
      failed_reads = 0u;
      changed = AppClock_SetFromRtc(&t, 1);
    }
    else if (failed_reads < RTC_FAILED_READS && ++failed_reads == RTC_FAILED_READS)
    {
      AppClock_SetRtcFault();
      changed = 1u;
    }

    if (requested)
    {
      AppClock_FinishSync((uint8_t)(running && t.year == request.year && t.month == request.month &&
                            t.day == request.day && t.hour == request.hour &&
                            t.minute == request.minute && t.second == request.second));
    }
    if (changed) {
      xTaskNotifyGive((TaskHandle_t)LocalTaskHandle);
      xTaskNotifyGive((TaskHandle_t)DisplayTaskHandle);
    }
    TickType_t now = xTaskGetTickCount();
    /* Skip missed polls so a delayed RTC task lets the other tasks run. */
    if ((TickType_t)(now - last_wake) >= sample_ticks) last_wake = now;
    vTaskDelayUntil(&last_wake, sample_ticks);
  }
}

static void StartSettingsTask(void *argument)
{
  (void)argument;
  (void)ulTaskNotifyTake(pdTRUE, portMAX_DELAY);
  for (;;)
  {
    AppLocal_SaveSettings();
    AppFw_Service();
    osDelay(200);
  }
}

/* ------------------------------------------------------------------------- */
/* 显示任务：OLED 唯一写入者                                                  */
/* ------------------------------------------------------------------------- */
void StartDisplayTask(void *argument)
{
  AppClock_t clock;
  AppClock_t last_clock = {0};
  LocalView view;
  LocalView last_view = {(LocalMode)0};   /* 首成员是枚举，显式转换避免 armcc 告警 */
  uint8_t last_colon = 0xffu;
  uint32_t last_weather = 0u;

  (void)argument;

  while (!OLED_Init()) osDelay(1000);
  Render_Reset();
  AppFw_DisplayReady();

  for (;;)
  {
    if (!OLED_CanRefresh())
    {
      if (!OLED_IsReady())
      {
        osDelay(250u);
        if (OLED_Init()) last_colon = 0xffu;
      }
      else osDelay(2u);  /* DMA 在飞行中，CPU 留给时钟、串口和按键任务。 */
      continue;
    }
    uint32_t frame_start = osKernelGetTickCount();
    uint32_t weather = AppWeather_Revision();
    AppClock_Get(&clock);
    AppLocal_GetView(&view);

    uint32_t tick = HAL_GetTick();
    uint32_t phase = clock.rtc_ok || clock.manual ? tick - clock.second_at_ms : tick;
    uint8_t colon = Render_ColonLevel(&view, phase);
    if (Render_NeedsFrame(&clock, &view, &last_clock, &last_view, (uint8_t)(last_colon == 0xffu),
                          (uint8_t)(colon != last_colon || weather != last_weather)))
    {
      OLED_TimingBoundary(clock.second_at_ms, (uint8_t)(clock.rtc_ok && !clock.manual));
      Render_Frame(&clock, &view, colon);
      last_clock = clock;
      last_view = view;
      last_colon = colon;
      last_weather = weather;
    }

    uint32_t wait = 32u;
    if (Render_IsAnimating()) {
      uint32_t elapsed = osKernelGetTickCount() - frame_start;
      wait = elapsed < RENDER_FRAME_MS ? RENDER_FRAME_MS - elapsed : 1u;
    }
    (void)ulTaskNotifyTake(pdTRUE, pdMS_TO_TICKS(wait));
  }
}

/* ------------------------------------------------------------------------- */
/* 温度任务                                                                   */
/* ------------------------------------------------------------------------- */
void StartSensorTask(void *argument)
{
  int16_t t10;

  (void)argument;
  osDelay(1000);

  for (;;)
  {
    if (DS18B20_StartConvert())
    {
      osDelay(800);
      if (DS18B20_ReadTemp(&t10))
      {
        AppClock_SetTemp(t10);
      }
      else
      {
        AppClock_InvalidateTemp();
      }
    }
    else
    {
      AppClock_InvalidateTemp();
    }
    osDelay(200);
  }
}

/* ------------------------------------------------------------------------- */
/* 串口命令任务                                                               */
/* ------------------------------------------------------------------------- */
static void StartCommTask(void *argument)
{
  (void)argument;
  for (;;)
  {
    AppComm_Poll();
    osDelay(10);
  }
}

/* ------------------------------------------------------------------------- */
/* 本地按键/闹钟任务                                                          */
/* ------------------------------------------------------------------------- */
static void StartLocalTask(void *argument)
{
  (void)argument;
  Buzzer_PlayBoot(HAL_GetTick());
  for (;;)
  {
    AppLocal_Task();       /* 内部做按键扫描、状态机、闹钟触发、蜂鸣器节拍 */
    (void)ulTaskNotifyTake(pdTRUE, pdMS_TO_TICKS(10u));
  }
}
