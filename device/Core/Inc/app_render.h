/*
 * app_render.h —— OLED 渲染：正常时钟 / 编辑界面 / 响铃界面
 *
 * DisplayTask 拥有渲染状态。通过 HAL tick 推进独立的翻页与页面动效。
 */

#ifndef APP_RENDER_H
#define APP_RENDER_H

#include "app_clock.h"
#include "app_local.h"

#define RENDER_SWITCH_MS 340u
#define RENDER_FRAME_MS 28u
#define RENDER_COLON_FULL 4u

typedef struct { uint8_t x, y, w, h; } RenderRect;

void Render_Reset(void);
uint8_t Render_ColonLevel(const LocalView *view, uint32_t now);
void Render_Frame(const AppClock_t *clock, const LocalView *view, uint8_t colon_level);
uint8_t Render_NeedsFrame(const AppClock_t *clock, const LocalView *view,
                         const AppClock_t *last_clock, const LocalView *last_view,
                         uint8_t force, uint8_t colon_or_weather_changed);

uint8_t Render_IsAnimating(void);
RenderRect Render_ClockBounds(void);

#endif /* APP_RENDER_H */
