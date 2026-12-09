#include "main.h"
#include "usart.h"
#include "app_clock.h"
#include "app_comm.h"
#include "app_local.h"
#include "app_buzzer.h"
#include "app_weather.h"
#include "clock_assets.h"
#include "w25q16.h"
#include "app_keys.h"

#include <stdio.h>
#include <string.h>
#include <stdint.h>
#include "fw_update.h"

#ifdef FW_FACTORY_IMAGE
#define FW_VERSION "1.7.5-factory"
#else
#define FW_VERSION "1.7.5"
#endif

#define RX_MASK 255u
#define FLASH_CHUNK 96u
#define LINE_MAX (13u + 2u * FLASH_CHUNK)

static uint8_t rx_one;
static volatile uint16_t rx_head = 0, rx_tail = 0;
static volatile uint32_t rx_dropped = 0;
static uint8_t rx_buffer[256];

static uint8_t streaming = 0;
static uint32_t tx_failures;
static uint32_t last_activity;   /* 最近一次收到有效命令的 tick，用来判断是否还在连上位机 */
static uint32_t last_stream_tick = 0;
static uint32_t rx_seen_drops;
static char rx_line[LINE_MAX + 1];
static uint8_t rx_line_len, rx_line_overflow, rx_resync;

/* ------------------------------------------------------------------ */
/* 接收：单字节中断 + 256 字节环形缓冲                                  */
/* ------------------------------------------------------------------ */

/*
 * USART2 的 RXNE 中断（分散在 app_comm.c，与 HAL 版的回调写法等价）。
 *
 * 标准库没有 HAL 那套收发状态机：
 *   - 正常字节：读 SR 见 RXNE，取 DR 后压进 256 字节环形缓冲；
 *   - 错误（ORE/NE/FE/PE）：读 SR 后读 DR 即清除，出错字节直接丢弃并计入 RXDROP。
 * 这里绝不能调用任何 RTOS API。
 */
void USART2_IRQHandler(void)
{
    uint16_t sr = USART2->SR;

    if ((sr & (USART_FLAG_ORE | USART_FLAG_NE | USART_FLAG_FE | USART_FLAG_PE)) != 0u) {
        (void)USART2->DR;            /* SR+DR 读取序列清除 F1 的接收错误标志 */
        rx_dropped++;
        return;
    }
    if ((sr & USART_FLAG_RXNE) != 0u) {
        uint16_t next = (uint16_t)((rx_head + 1u) & RX_MASK);
        rx_one = (uint8_t)USART_ReceiveData(USART2);
        if (next != rx_tail) {
            rx_buffer[rx_head] = rx_one;
            rx_head = next;
        } else {
            rx_dropped++;            /* 缓冲满：丢弃新字节，由 INFO LINK 上报 */
        }
    }
}

/* ------------------------------------------------------------------ */
/* 发送                                                                */
/* ------------------------------------------------------------------ */

/* 115200 8N1 下 100 字节约 8.7ms。CommTask 每 10ms 轮询一次，
   当前 1Hz 上报 + 单条命令的场景足够；不要在中断里调用本函数。 */
static void send_line(const char *line)
{
    size_t n = strlen(line);
    if (n == 0) {
        return;
    }
    if (!USART2_Send((const uint8_t *)line, (uint16_t)n, 30u)) {
        tx_failures++;
    }
}

/* ------------------------------------------------------------------ */
/* 组帧                                                                */
/* ------------------------------------------------------------------ */

static void send_data(void)
{
    char out[108];
    AppClock_t a;
    LocalView view;

    AppClock_Get(&a);
    AppLocal_GetView(&view);
    (void)snprintf(out, sizeof(out),
                   "DATA,%04u-%02u-%02u,%02u:%02u:%02u,%d,%u,%u,%u\r\n",
                   (unsigned)a.year, (unsigned)a.month, (unsigned)a.day,
                   (unsigned)a.hour, (unsigned)a.minute, (unsigned)a.second,
                   (int)a.temp_x10,
                   (unsigned)a.temp_valid,
                   (unsigned)a.rtc_ok,
                   (unsigned)view.led_manual);
    send_line(out);
}

/* STATUS supplements the legacy DATA and ALARM replies. */
static void send_status(void)
{
    LocalView v;
    char line[56];
    AppLocal_GetView(&v);
    (void)snprintf(line, sizeof(line), "STATUS,%u,%02u,%u,%u,%u,%u,%u\r\n",
                   (unsigned)v.ring, (unsigned)v.remaining, (unsigned)v.flash,
                   (unsigned)v.format, (unsigned)v.led_manual,
                   (unsigned)v.led_output, (unsigned)v.storage);
    send_line(line);
}

/* ------------------------------------------------------------------ */
/* 校验与解析                                                          */
/* ------------------------------------------------------------------ */

static int parse_num(const char *s, uint8_t n);

static uint8_t parse_signed(const char **pp, int *out)
{
    const char *p = *pp;
    int sign = 1;
    int val = 0;
    uint8_t n = 0u;

    while (*p == ' ') {
        p++;
    }
    if (*p == '-') {
        sign = -1;
        p++;
    } else if (*p == '+') {
        p++;
    }
    while (*p >= '0' && *p <= '9') {
        if (n == 4u) {
            return 0u;
        }
        val = val * 10 + (*p - '0');
        p++;
        n++;
    }
    if (n == 0u) {
        return 0u;
    }
    *out = sign * val;
    *pp = p;
    return 1u;
}

/* HH:MM，必须 5 字符、小时 0-23、分钟 0-59 */
static uint8_t parse_hhmm(const char *s, uint8_t *hour, uint8_t *minute)
{
    int h, m;

    if (strlen(s) != 5u || s[2] != ':') {
        return 0u;
    }
    h = parse_num(s, 2);
    m = parse_num(s + 3, 2);
    if (h < 0 || h > 23 || m < 0 || m > 59) {
        return 0u;
    }
    *hour = (uint8_t)h;
    *minute = (uint8_t)m;
    return 1u;
}

static int parse_num(const char *s, uint8_t n)
{
    int x = 0;
    uint8_t i;

    for (i = 0; i < n; ++i) {
        if (s[i] < '0' || s[i] > '9') {
            return -1;
        }
        x = x * 10 + (s[i] - '0');
    }
    return x;
}

/* 可选的闹钟序号：协议里从 1 开始，返回剩余字符串；没写序号时 index=0（第 1 组） */
static const char *alarm_arg(const char *p, uint8_t *index)
{
    *index = 0u;
    if (p[0] >= '1' && p[0] <= '9' && p[1] == ' ') {
        *index = (uint8_t)(p[0] - '1');
        return p + 2;
    }
    return p;
}

/* DS1302 weekday: 1=Sunday ... 7=Saturday */
static uint8_t weekday(int year, int month, int day)
{
    static const uint8_t t[] = {0, 3, 2, 5, 0, 3, 5, 1, 4, 6, 2, 4};

    if (month < 3) {
        --year;
    }
    return (uint8_t)((year + year / 4 - year / 100 + year / 400 + t[month - 1] + day) % 7 + 1);
}

static uint8_t parse_timestamp(const char *s, DS1302_Time_t *out)
{
    int y, m, d, hh, mm, ss;

    if (strlen(s) != 19u || s[4] != '-' || s[7] != '-' || s[10] != ' ' ||
        s[13] != ':' || s[16] != ':') {
        return 0;
    }
    y  = parse_num(s, 4);
    m  = parse_num(s + 5, 2);
    d  = parse_num(s + 8, 2);
    hh = parse_num(s + 11, 2);
    mm = parse_num(s + 14, 2);
    ss = parse_num(s + 17, 2);

    if (y < 2000 || y > 2099 || m < 1 || m > 12 ||
        d < 1 || d > AppClock_MonthDays((uint16_t)y, (uint8_t)m) ||
        hh < 0 || hh > 23 || mm < 0 || mm > 59 || ss < 0 || ss > 59) {
        return 0;
    }

    out->year = (uint16_t)y;
    out->month = (uint8_t)m;
    out->day = (uint8_t)d;
    out->hour = (uint8_t)hh;
    out->minute = (uint8_t)mm;
    out->second = (uint8_t)ss;
    out->week = weekday(y, m, d);
    return 1;
}

/* ------------------------------------------------------------------ */
/* 命令分发                                                            */
/* ------------------------------------------------------------------ */

static int hex_digit(char ch)
{
    if (ch >= '0' && ch <= '9') return ch - '0';
    if (ch >= 'A' && ch <= 'F') return ch - 'A' + 10;
    if (ch >= 'a' && ch <= 'f') return ch - 'a' + 10;
    return -1;
}

static uint8_t read_hex(const char *text, uint8_t count, uint32_t *value)
{
    *value = 0u;
    while (count--) {
        int nibble = hex_digit(*text++);
        if (nibble < 0) return 0u;
        *value = (*value << 4) | (uint32_t)nibble;
    }
    return 1u;
}

static uint8_t read_hex_data(const char *text, uint8_t *data, size_t length)
{
    for (size_t i = 0; i < length; ++i) {
        uint32_t byte;
        if (!read_hex(text + 2u * i, 2u, &byte)) return 0u;
        data[i] = (uint8_t)byte;
    }
    return 1u;
}

static void handle_firmware(const char *s)
{
    size_t length = strlen(s);
    uint32_t first, crc;
    if (!strcmp(s, "S")) {
        FirmwareRecord record;
        char reply[40];
        if (Fw_Load(&record)) {
            (void)snprintf(reply, sizeof(reply), "OK,FW,S,%u,%08lX\r\n", (unsigned)record.state,
                           (unsigned long)record.image_crc);
            send_line(reply);
            return;
        }
    } else if (length == 19u && s[0] == 'B' && s[1] == ' ' && s[10] == ' ' &&
               read_hex(s + 2, 8, &first) && read_hex(s + 11, 8, &crc)) {
        if (AppFw_Begin(first, crc)) {
            send_line("OK,FW,B\r\n");
            return;
        }
    } else if (length >= 11u && length <= 9u + 2u * FW_CHUNK_BYTES && (length & 1u) &&
               s[0] == 'W' && s[1] == ' ' && s[8] == ' ' && read_hex(s + 2, 6, &first)) {
        uint8_t data[FW_CHUNK_BYTES];
        size_t count = (length - 9u) / 2u;
        if (read_hex_data(s + 9, data, count) && AppFw_Write(first, data, count)) {
            char reply[24];
            (void)snprintf(reply, sizeof(reply), "OK,FW,W,%06lX\r\n", (unsigned long)first);
            send_line(reply);
            return;
        }
    } else if (!strcmp(s, "C") && AppFw_Commit()) {
        send_line("OK,FW,C\r\n");
        HAL_Delay(20u);
        NVIC_SystemReset();
        return;
    }
    send_line("ERR,FW\r\n");
}

static void handle_external(const char *s, uint8_t course)
{
    if (!strcmp(s, "INFO")) {
        char reply[40];
        (void)snprintf(reply, sizeof(reply), "OK,EXT,%06lX,%u\r\n",
                       (unsigned long)W25Q_ReadId(), ClockAssets_Atlas() != 0 ? 1u : 0u);
        send_line(reply);
        return;
    }
    size_t len = strlen(s);
    size_t n;
    uint8_t data[FLASH_CHUNK];
    uint32_t addr;
    uint32_t end = course == 2u ? W25Q_DAY_BASE : (course ? W25Q_CAPACITY : FW_STAGE_BASE);
    if (len < 8u || s[1] != ' ' || !read_hex(s + 2, 6u, &addr)) goto invalid;
    if (addr < (course ? W25Q_TERM_BASE : CLOCK_ASSET_BASE) || addr >= end) goto invalid;
    if (course == 1u && addr < W25Q_DAY_BASE && (s[0] == 'E' || s[0] == 'W') &&
        !AppStore_AllowLegacyTermWrite()) {
        send_line("ERR,TERM_FORMAT\r\n");
        return;
    }
    if (s[0] == 'E' && len == 8u) {
        send_line(W25Q_Erase(addr) ? "OK,EXT,E\r\n" : "ERR,EXT_IO\r\n");
        return;
    }
    if (len < 11u || s[8] != ' ') goto invalid;
    n = len - 9u;
    if (s[0] == 'W' && n <= 2u * sizeof(data) && n % 2u == 0u) {
        n /= 2u;
        if (n > end - addr) goto invalid;
        if (!read_hex_data(s + 9, data, n)) goto invalid;
        uint8_t ok = W25Q_Program(addr, data, (uint16_t)n);
        if (ok && course && addr % W25Q_SECTOR_SIZE == 0u) AppLocal_CourseChanged();
        send_line(ok ? "OK,EXT,W\r\n" : "ERR,EXT_IO\r\n");
        return;
    }
    if (s[0] == 'R' && n == 2u) {
        int hi = hex_digit(s[9]), lo = hex_digit(s[10]);
        if (hi < 0 || lo < 0) goto invalid;
        n = (size_t)((hi << 4) | lo);
        if (!n || n > sizeof(data) || n > end - addr) goto invalid;
        if (!W25Q_Read(addr, data, (uint16_t)n)) {
            send_line("ERR,EXT_IO\r\n");
            return;
        }
        static const char digits[] = "0123456789ABCDEF";
        static const char prefix[] = "OK,EXT,R,";
        char reply[sizeof(prefix) + 2u * sizeof(data) + 2u];
        size_t index = sizeof(prefix) - 1u;
        memcpy(reply, prefix, index);
        for (size_t i = 0u; i < n; ++i) {
            reply[index++] = digits[data[i] >> 4];
            reply[index++] = digits[data[i] & 15u];
        }
        reply[index++] = '\r';
        reply[index++] = '\n';
        reply[index] = '\0';
        send_line(reply);
        return;
    }
invalid:
    send_line("ERR,EXT_RANGE\r\n");
}

static void handle_command(const char *s)
{
    DS1302_Time_t t;

    last_activity = HAL_GetTick();

    if (strncmp(s, "FW ", 3u) == 0) {
        handle_firmware(s + 3u);
    } else if (strncmp(s, "EXT ", 4u) == 0) {
        handle_external(s + 4, 0u);
    } else if (strncmp(s, "SCH ", 4u) == 0) {
        handle_external(s + 4, 1u);
    } else if (strncmp(s, "TSC ", 4u) == 0) {
        handle_external(s + 4, 2u);
    } else if (strcmp(s, "PING") == 0) {
        send_line("OK,PONG,ClockLink1\r\n");
    } else if (strncmp(s, "TRACE ", 6u) == 0 && strlen(s) == 14u) {
        AppTiming samples[APP_TIMING_BATCH];
        uint32_t cursor, now;
        char reply[108];
        if (!read_hex(s + 6u, 8u, &cursor)) { send_line("ERR,TRACE\r\n"); return; }
        unsigned count = AppTiming_Read(&cursor, &now, samples);
        unsigned pos = (unsigned)snprintf(reply, sizeof(reply), "OK,TRACE,%08lX,%08lX,",
                                          (unsigned long)cursor, (unsigned long)now);
        static const char hex[] = "0123456789ABCDEF";
        const uint8_t *raw = (const uint8_t *)samples;
        for (unsigned i = 0; i < count * sizeof(samples[0]); ++i) {
            reply[pos++] = hex[raw[i] >> 4];
            reply[pos++] = hex[raw[i] & 15u];
        }
        reply[pos++] = '\r'; reply[pos++] = '\n'; reply[pos] = '\0';
        send_line(reply);
    } else if (strcmp(s, "GET") == 0) {
        send_data();
    } else if (strcmp(s, "STATUS") == 0) {
        send_status();
    } else if (strcmp(s, "INFO") == 0) {
        /* Keep the handshake within the USB-UART bridge's reply window. */
        char b[180];
        (void)snprintf(b, sizeof(b),
                       "INFO,FW=" FW_VERSION ",MCU=STM32F103C8,IAP=1,TRACE=1,NEXT=1,CTL=1,FACE=1,WX=1,WXK=9,FONTS=%u,TONES=%u,BROWSE=1,SCROLL=3,DIALS=3,SCHED=%u,AUDIO=1,DAY=%u,TERM=%u,TERMZ=1,BURN=%u,COURSE=%u\r\n",
                       (unsigned)CLOCK_FONT_COUNT,
                       (unsigned)BUZZER_TONE_COUNT, (unsigned)AppStore_Available(),
                       (unsigned)AppStore_Available(), (unsigned)AppStore_Available(),
                       (unsigned)AppLocal_Burn(-1), (unsigned)AppLocal_Course(-1));
        send_line(b);
    } else if (strcmp(s, "INFO LINK") == 0) {
        char b[96];
        (void)snprintf(b, sizeof(b), "INFO,BRIDGE=CH32V203,BAUD=115200,RXDROP=%lu,TXFAIL=%lu\r\n",
                       (unsigned long)rx_dropped, (unsigned long)tx_failures);
        send_line(b);
    } else if (strcmp(s, "STREAM 1") == 0) {
        streaming = 1;
        last_stream_tick = HAL_GetTick();
        send_line("OK,STREAM,1\r\n");
        send_data();
    } else if (strcmp(s, "STREAM 0") == 0) {
        streaming = 0;
        send_line("OK,STREAM,0\r\n");
    } else if (strncmp(s, "LED MODE ", 9) == 0) {
        /* LED MODE 0/1/2：0 自动（按连接状态）、1 强制慢闪、2 强制呼吸 */
        const char *arg = s + 9;
        if (strlen(arg) != 1u || arg[0] < '0' || arg[0] > '2' ||
            !AppLocal_SetLedMode((uint8_t)(arg[0] - '0'))) {
            send_line("ERR,BAD_LED\r\n");
        } else {
            char reply[] = "OK,LED_MODE,0\r\n";
            reply[12] = arg[0];
            send_line(reply);
        }
    } else if (strcmp(s, "LED 1") == 0 || strcmp(s, "LED 0") == 0) {
        uint8_t on = (uint8_t)(s[4] == '1');
        AppLocal_SetManualLed(on);
        send_line(on ? "OK,LED,1\r\n" : "OK,LED,0\r\n");
    } else if (strncmp(s, "ALARM FLASH ", 12) == 0) {
        const char *arg = s + 12;
        if (strlen(arg) == 1u && arg[0] >= '0' && arg[0] <= '3' &&
            AppLocal_SetFlash((uint8_t)(arg[0] - '0'))) {
            char reply[] = "OK,FLASH,0\r\n";
            reply[9] = arg[0];
            send_line(reply);
        } else {
            send_line("ERR,BAD_FLASH\r\n");
        }
    } else if (strcmp(s, "ALARM TEST") == 0) {
        send_line(AppLocal_TestRing() ? "OK,ALARM_TEST,8\r\n" : "ERR,BUSY\r\n");
    } else if (strncmp(s, "DISPLAY ", 8) == 0) {
        if (strcmp(s + 8, "12") == 0) {
            (void)AppLocal_SetFormat(12u);
            send_line("OK,DISPLAY,12\r\n");
        } else if (strcmp(s + 8, "24") == 0) {
            (void)AppLocal_SetFormat(24u);
            send_line("OK,DISPLAY,24\r\n");
        } else {
            send_line("ERR,BAD_DISPLAY\r\n");
        }
    } else if (strcmp(s, "FONT GET") == 0 || strncmp(s, "FONT SET ", 9) == 0) {
        if (s[5] == 'S') {
            const char *p = s + 9;
            int value;
            if (!parse_signed(&p, &value) || *p || value < 0 || value >= (int)CLOCK_FONT_COUNT ||
                !AppLocal_SetFont((uint8_t)value)) {
                send_line("ERR,BAD_FONT\r\n");
                return;
            }
        }
        char reply[24];
        (void)snprintf(reply, sizeof(reply), "OK,FONT,%u\r\n", (unsigned)AppLocal_GetFont());
        send_line(reply);
    } else if (strcmp(s, "TONE GET") == 0 || strncmp(s, "TONE SET ", 9) == 0) {
        if (s[5] == 'S' && (s[9] < '0' || s[9] >= '0' + BUZZER_TONE_COUNT || s[10] ||
                           !AppLocal_SetTone((uint8_t)(s[9] - '0')))) {
            send_line("ERR,BAD_TONE\r\n");
            return;
        }
        char reply[] = "OK,TONE,0\r\n";
        reply[8] = (char)('0' + AppLocal_GetTone());
        send_line(reply);
    } else if (strcmp(s, "SND GET") == 0 || strncmp(s, "SND SET ", 8u) == 0) {
        int8_t value = -1;
        if (s[4] == 'S') {
            if (s[8] < '0' || s[8] > '3' || s[9]) {
                send_line("ERR,BAD_SOUND\r\n");
                return;
            }
            value = (int8_t)(s[8] - '0');
        }
        char reply[] = "OK,SND,0\r\n";
        reply[7] = (char)('0' + AppLocal_Sound(value));
        send_line(reply);
    } else if (strcmp(s, "BURN GET") == 0 || strncmp(s, "BURN SET ", 9u) == 0) {
        /* 防烧屏：0 = 画面完全静止，1 = 分割线扫动。 */
        int8_t value = -1;
        if (s[5] == 'S') {
            if ((s[9] != '0' && s[9] != '1') || s[10]) {
                send_line("ERR,BAD_BURN\r\n");
                return;
            }
            value = (int8_t)(s[9] - '0');
        }
        char reply[] = "OK,BURN,0\r\n";
        reply[8] = (char)('0' + AppLocal_Burn(value));
        send_line(reply);
    } else if (strcmp(s, "COURSE GET") == 0 || strncmp(s, "COURSE SET ", 11u) == 0) {
        /* 课表闹钟开关：0 = 只存课表不响铃，1 = 到点响。 */
        int8_t value = -1;
        if (s[7] == 'S') {
            if ((s[11] != '0' && s[11] != '1') || s[12]) {
                send_line("ERR,BAD_COURSE\r\n");
                return;
            }
            value = (int8_t)(s[11] - '0');
        }
        char reply[] = "OK,COURSE,0\r\n";
        reply[10] = (char)('0' + AppLocal_Course(value));
        send_line(reply);
    } else if (strcmp(s, "DIAL GET") == 0 || strncmp(s, "DIAL SET ", 9u) == 0) {
        if (s[5] == 'S' && (s[9] < '0' || s[9] >= '0' + APP_DIAL_COUNT || s[10] ||
                           !AppLocal_SetDial((uint8_t)(s[9] - '0')))) {
            send_line("ERR,BAD_DIAL\r\n");
            return;
        }
        uint8_t state = AppLocal_GetDial();
        char reply[] = "OK,DIAL,0,0\r\n";
        reply[8] = (char)('0' + (state & 3u));
        reply[10] = (char)('0' + (state >> 2));
        send_line(reply);
    } else if (strncmp(s, "FACE GET", 8u) == 0 && (!s[8] || (s[8] == '+' && !s[9]))) {
        LocalView v;
        AppClock_t a;
        char reply[48];
        AppLocal_GetView(&v);
        AppClock_Get(&a);
        int n = snprintf(reply, sizeof(reply), "OK,FACE_STATE,%u,%u,%u",
                         (unsigned)v.face, (unsigned)v.auto_seconds, (unsigned)a.manual);
        if (s[8]) {
            reply[n++] = ',';
            reply[n++] = (char)('0' + v.selected);
            reply[n++] = ',';
            reply[n++] = (char)('0' + (v.forecast_valid ? v.forecast_day : APP_STORE_DAYS));
        }
        reply[n++] = '\r';
        reply[n++] = '\n';
        reply[n] = '\0';
        send_line(reply);
    } else if (strncmp(s, "FACE SET ", 9) == 0 || strncmp(s, "FACE AUTO ", 10) == 0) {
        uint8_t auto_mode = (uint8_t)(s[5] == 'A');
        const char *p = s + (auto_mode ? 10 : 9);
        int value;
        if (!parse_signed(&p, &value) || *p || value < 0 || value > 20 ||
            !(auto_mode ? AppLocal_SetAutoSeconds((uint8_t)value) : AppLocal_SetFace((uint8_t)value))) {
            send_line("ERR,BAD_FACE\r\n");
        } else {
            char reply[24];
            (void)snprintf(reply, sizeof(reply), "OK,%s,%u\r\n",
                           auto_mode ? "FACE_AUTO" : "FACE_SET", (unsigned)value);
            send_line(reply);
        }
    } else if (strcmp(s, "TIME LIVE") == 0) {
        send_line(AppLocal_RestoreReal() ? "OK,TIME_LIVE\r\n" : "ERR,RTC_UNAVAILABLE\r\n");
    } else if (strncmp(s, "SETTIME ", 8) == 0) {
        if (!parse_timestamp(s + 8, &t)) {
            send_line("ERR,BAD_TIME\r\n");
        } else if (!AppLocal_QueuePcTime(&t)) {
            send_line("ERR,BUSY\r\n");
        } else {
            send_line("OK,TIME_QUEUED\r\n");
        }
    } else if (strcmp(s, "ALARM GET") == 0) {
        /* 一次返回全部闹钟：ALARM,<count>,<e>,<hh>,<mm>,... */
        char b[96];
        int n = snprintf(b, sizeof(b), "ALARM,%u", (unsigned)LOCAL_ALARM_COUNT);
        for (uint8_t i = 0u; i < LOCAL_ALARM_COUNT; ++i) {
            LocalAlarm al;
            AppLocal_GetAlarm(i, &al);
            n += snprintf(b + n, sizeof(b) - (size_t)n, ",%u,%02u,%02u",
                          (unsigned)al.enabled, (unsigned)al.hour, (unsigned)al.minute);
        }
        (void)snprintf(b + n, sizeof(b) - (size_t)n, "\r\n");
        send_line(b);
    } else if (strncmp(s, "ALARM GET ", 10) == 0) {
        uint8_t index;
        LocalAlarm al;
        char b[32];
        const char *arg = alarm_arg(s + 10, &index);
        if (*arg || index >= LOCAL_ALARM_COUNT) {
            send_line("ERR,BAD_ALARM\r\n");
        } else {
            AppLocal_GetAlarm(index, &al);
            (void)snprintf(b, sizeof(b), "ALARM,%u,%u,%02u,%02u\r\n", (unsigned)(index + 1u),
                           (unsigned)al.enabled, (unsigned)al.hour, (unsigned)al.minute);
            send_line(b);
        }
    } else if (strncmp(s, "ALARM SET ", 10) == 0) {
        uint8_t index, h, m;
        const char *arg = alarm_arg(s + 10, &index);
        if (index >= LOCAL_ALARM_COUNT || !parse_hhmm(arg, &h, &m) ||
            !AppLocal_SetAlarm(index, 1u, h, m)) {
            send_line("ERR,BAD_ALARM\r\n");
        } else {
            char b[32];
            (void)snprintf(b, sizeof(b), "OK,ALARM,%u,%02u:%02u\r\n",
                           (unsigned)(index + 1u), (unsigned)h, (unsigned)m);
            send_line(b);
        }
    } else if (strncmp(s, "ALARM ON", 8) == 0 && (s[8] == 0 || s[8] == ' ')) {
        uint8_t index = 0u;
        LocalAlarm al;
        char b[32];
        if (s[8] == ' ') {
            const char *arg = alarm_arg(s + 9, &index);
            if (*arg) index = 0xFFu;
        }
        if (index >= LOCAL_ALARM_COUNT) {
            send_line("ERR,BAD_ALARM\r\n");
        } else {
            AppLocal_GetAlarm(index, &al);
            (void)AppLocal_SetAlarm(index, 1u, al.hour, al.minute);
            (void)snprintf(b, sizeof(b), "OK,ALARM,%u,1\r\n", (unsigned)(index + 1u));
            send_line(b);
        }
    } else if (strncmp(s, "ALARM OFF", 9) == 0 && (s[9] == 0 || s[9] == ' ')) {
        uint8_t index = 0u;
        LocalAlarm al;
        char b[32];
        if (s[9] == ' ') {
            const char *arg = alarm_arg(s + 10, &index);
            if (*arg) index = 0xFFu;
        }
        if (index >= LOCAL_ALARM_COUNT) {
            send_line("ERR,BAD_ALARM\r\n");
        } else {
            AppLocal_GetAlarm(index, &al);
            (void)AppLocal_SetAlarm(index, 0u, al.hour, al.minute);
            (void)snprintf(b, sizeof(b), "OK,ALARM,%u,0\r\n", (unsigned)(index + 1u));
            send_line(b);
        }
    } else if (strcmp(s, "ALARM STOP") == 0) {
        AppLocal_StopRing();
        send_line("OK,ALARM_STOP\r\n");
    } else if (strncmp(s, "WXD ", 4) == 0) {
        /* WXD <1-7> <最低温> <最高温> <类别> <湿度> [AQI]：一条一组预报 */
        const char *p = s + 4;
        int day, low, high, kind, hum, aqi = (int)APP_AQI_UNKNOWN;
        int have_aqi = 0;
        if (!parse_signed(&p, &day) || *p != ' ' ||
            !parse_signed(&p, &low) || *p != ' ' ||
            !parse_signed(&p, &high) || *p != ' ' ||
            !parse_signed(&p, &kind) || *p != ' ' ||
            !parse_signed(&p, &hum)) {
            send_line("ERR,BAD_WXD\r\n");
            return;
        }
        while (*p == ' ') ++p;
        if (*p) {
            if (!parse_signed(&p, &aqi)) {
                send_line("ERR,BAD_WXD\r\n");
                return;
            }
            have_aqi = 1;
        }
        while (*p == ' ') ++p;
        if (*p || day < 1 || day > (int)APP_STORE_DAYS ||
            low < -40 || low > 60 || high < -40 || high > 60 ||
            kind < 0 || kind > (int)APP_WEATHER_KIND_MAX || hum < 0 || hum > 100 ||
            (have_aqi && (aqi < 0 || aqi > (int)APP_AQI_MAX)) ||
            !AppLocal_SetForecastDay((uint8_t)(day - 1), (int8_t)low, (int8_t)high,
                                     (uint8_t)hum, (uint8_t)kind,
                                     have_aqi ? (uint16_t)aqi : (uint16_t)APP_AQI_UNKNOWN)) {
            send_line("ERR,BAD_WXD\r\n");
        } else {
            char b[24];
            (void)snprintf(b, sizeof(b), "OK,WXD,%d\r\n", day);
            send_line(b);
        }
    } else if (strcmp(s, "WXCOMMIT") == 0) {
        send_line(AppLocal_CommitForecast() ? "OK,WXCOMMIT\r\n" : "ERR,WX_INCOMPLETE\r\n");
    } else if (strncmp(s, "WEATHER ", 8) == 0) {
        const char *p = s + 8;
        int temp, hum, kind = 0, age = 0, aqi = (int)APP_AQI_UNKNOWN;
        int have_aqi = 0;
        if (!parse_signed(&p, &temp) || *p != ' ' || !parse_signed(&p, &hum)) {
            send_line("ERR,BAD_WEATHER\r\n");
            return;
        }
        if (*p && *p != ' ') {
            send_line("ERR,BAD_WEATHER\r\n");
            return;
        }
        while (*p == ' ') ++p;
        if (*p && (!parse_signed(&p, &kind) || (*p && *p != ' '))) {
            send_line("ERR,BAD_WEATHER\r\n");
            return;
        }
        while (*p == ' ') ++p;
        if (*p && !parse_signed(&p, &age)) {
            send_line("ERR,BAD_WEATHER\r\n");
            return;
        }
        while (*p == ' ') ++p;
        /* 第 5 个字段（可选）：室外空气质量指数 AQI */
        if (*p) {
            if (!parse_signed(&p, &aqi)) {
                send_line("ERR,BAD_WEATHER\r\n");
                return;
            }
            have_aqi = 1;
        }
        while (*p == ' ') ++p;
        if (*p || temp < -40 || temp > 60 || hum < 0 || hum > 100 ||
            kind < 0 || kind > (int)APP_WEATHER_KIND_MAX || age < 0 || age > 1800 ||
            (have_aqi && (aqi < 0 || aqi > (int)APP_AQI_MAX)) ||
            !AppWeather_SetDetail((int16_t)temp, (uint8_t)hum, (uint8_t)kind, (uint16_t)age,
                                  have_aqi ? (uint16_t)aqi : (uint16_t)APP_AQI_UNKNOWN)) {
            send_line("ERR,BAD_WEATHER\r\n");
        } else {
            char b[32];
            (void)snprintf(b, sizeof(b), "OK,WEATHER,%d,%d\r\n", temp, hum);
            send_line(b);
        }
    } else if (strcmp(s, "KEYS") == 0) {
        char b[24];
        (void)snprintf(b, sizeof(b), "OK,KEYS,%02X\r\n",
                       (unsigned)AppKeys_RawMask());
        send_line(b);
    } else if (strcmp(s, "HELP") == 0) {
        send_line("OK,CMDS=PING|GET|STATUS|INFO|KEYS|STREAM 0/1|LED 0/1|SETTIME YYYY-MM-DD HH:MM:SS|ALARM GET[ n]/SET n HH:MM/ON n/OFF n/STOP/TEST|ALARM FLASH 0-3|TONE GET/SET|DISPLAY 12/24|FACE GET/SET/AUTO|FONT GET/SET|TIME LIVE|WEATHER T H [kind] [age] [aqi]\r\n");
    } else {
        send_line("ERR,UNKNOWN_COMMAND\r\n");
    }
}

/* ------------------------------------------------------------------ */
/* 对外接口                                                            */
/* ------------------------------------------------------------------ */

void AppComm_Init(void)
{
    rx_head = rx_tail = 0;
    rx_dropped = rx_seen_drops = 0;
    rx_line_len = rx_line_overflow = rx_resync = 0;
    streaming = 0;
    tx_failures = 0;
    /* 开机先当作“未连接”，等真正收到命令再进入呼吸指示 */
    last_activity = HAL_GetTick() - APP_COMM_LINK_TIMEOUT_MS;

    /* ISR only updates the receive ring and never calls the RTOS.
       USART2 用抢占优先级 6（数值越大优先级越低），不会压住 FreeRTOS 的临界区。 */
    {
        NVIC_InitTypeDef nvic;
        nvic.NVIC_IRQChannel = USART2_IRQn;
        nvic.NVIC_IRQChannelPreemptionPriority = 6u;
        nvic.NVIC_IRQChannelSubPriority = 0u;
        nvic.NVIC_IRQChannelCmd = ENABLE;
        NVIC_Init(&nvic);
    }
    USART_ITConfig(USART2, USART_IT_RXNE, ENABLE);
}

uint8_t AppComm_Linked(uint32_t now_ms)
{
    return (uint8_t)((uint32_t)(now_ms - last_activity) < APP_COMM_LINK_TIMEOUT_MS);
}

void AppComm_Poll(void)
{
    uint16_t budget = 192;

    /* 丢字节后丢弃已有残帧，再等一个行尾，避免拼接出另一条有效命令。 */
    while (budget--) {
        uint32_t drops = rx_dropped;
        uint8_t c;
        if (drops != rx_seen_drops) {
            rx_seen_drops = drops;
            rx_tail = rx_head;
            rx_line_len = rx_line_overflow = 0;
            rx_resync = 1u;
        }
        if (rx_tail == rx_head) {
            break;
        }
        c = rx_buffer[rx_tail];
        rx_tail = (uint16_t)((rx_tail + 1u) & RX_MASK);
        if (c == '\n' || c == '\r') {
            if (rx_resync || rx_seen_drops != rx_dropped) {
                rx_resync = 0;
            } else if (rx_line_overflow) {
                send_line("ERR,LINE_TOO_LONG\r\n");
            } else if (rx_line_len) {
                rx_line[rx_line_len] = 0;
                handle_command(rx_line);
            }
            rx_line_len = rx_line_overflow = 0;
        } else if (!rx_resync && !rx_line_overflow) {
            if (c >= 32 && c <= 126 && rx_line_len < LINE_MAX) {
                rx_line[rx_line_len++] = (char)c;
            } else {
                rx_line_overflow = 1u;
            }
        }
    }

    if (streaming && (uint32_t)(HAL_GetTick() - last_stream_tick) >= 1000u) {
        last_stream_tick = HAL_GetTick();
        send_data();
    }
}
