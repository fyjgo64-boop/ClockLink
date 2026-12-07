#ifndef CLOCKLINK_FW_UPDATE_H
#define CLOCKLINK_FW_UPDATE_H

#include <stdint.h>

#define FW_APP_BASE       0x08002000u
#define FW_APP_CAPACITY   0x0000e000u
#define FW_STAGE_BASE     0x154000u
#define FW_BACKUP_BASE    0x164000u
#define FW_STATE_BASE     0x174000u
#define FW_STATE_LIMIT    0x176000u
#define FW_CHUNK_BYTES    64u
#define FW_TRIAL_LIMIT    2u

enum {
    FW_IDLE, FW_READY, FW_INSTALLING, FW_TRIAL, FW_CONFIRMED,
    FW_RESTORING, FW_ROLLED_BACK, FW_REJECTED
};

typedef struct {
    uint32_t commit;
    uint32_t generation;
    uint32_t state;
    uint32_t size;
    uint32_t image_crc;
    uint32_t backup_crc;
    uint32_t attempts;
    uint32_t record_crc;
} FirmwareRecord;

uint32_t Fw_Crc32(const void *bytes, uint32_t length);
uint8_t Fw_ExternalCrc(uint32_t addr, uint32_t length, uint32_t *result);
uint8_t Fw_Load(FirmwareRecord *record);
uint8_t Fw_Store(FirmwareRecord *record, uint32_t state);
uint8_t Fw_ValidVector(const uint32_t vector[2], uint32_t length);

uint8_t AppFw_Begin(uint32_t length, uint32_t crc);
uint8_t AppFw_Write(uint32_t offset, const uint8_t *bytes, uint32_t length);
uint8_t AppFw_Commit(void);
void AppFw_DisplayReady(void);
void AppFw_Service(void);

#endif
