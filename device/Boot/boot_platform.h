#ifndef CLOCKLINK_BOOT_PLATFORM_H
#define CLOCKLINK_BOOT_PLATFORM_H

#include <stdint.h>

uint8_t Boot_ExternalInit(void);
uint8_t Boot_AppValid(void);
uint8_t Boot_Backup(uint32_t *crc);
uint8_t Boot_Install(uint32_t source, uint32_t size);
uint8_t Boot_AppMatches(uint32_t size, uint32_t crc);
void Boot_Enter(uint8_t trial);
uint8_t Boot_Decide(void);

#endif
