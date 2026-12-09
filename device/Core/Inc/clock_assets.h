#ifndef CLOCK_ASSETS_H
#define CLOCK_ASSETS_H

#include <stdint.h>
#include "w25q16.h"

#define CLOCK_ASSET_BASE 0x2000u
#include "fw_update.h"
#define CLOCK_ASSET_MAX_BYTES (FW_STAGE_BASE - CLOCK_ASSET_BASE)
#define CLOCK_FONT_BANK (FW_STAGE_BASE - 2u * W25Q_SECTOR_SIZE)
#define CLOCK_FONT_COUNT 10u
#define CLOCK_FONT_CJK_SANS 7u
#define CLOCK_FONT_CJK_SERIF 8u
#define CLOCK_FONT_SEVEN_SEGMENT 9u
#define CLOCK_FONT_DEFAULT CLOCK_FONT_CJK_SERIF

typedef struct {
    uint8_t labels[95][6];
} ClockAtlas;

typedef struct {
    uint16_t digits[11][22];
} ClockFont;

/* Scan the asset directory and load shared artwork at boot. */
void ClockAssets_Load(void);
const ClockAtlas *ClockAssets_Atlas(void);
/* Display task owns the cache and loads a face once when its selection changes. */
const ClockFont *ClockAssets_Font(uint8_t id);

#endif
