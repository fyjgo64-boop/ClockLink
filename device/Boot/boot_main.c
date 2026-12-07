#include "boot_platform.h"
#include "fw_update.h"
#include "w25q16.h"

static uint8_t source_matches(uint32_t base, uint32_t size, uint32_t expected)
{
    uint32_t vector[2], actual;
    return W25Q_Read(base, vector, sizeof(vector)) && Fw_ValidVector(vector, size) &&
           Fw_ExternalCrc(base, size, &actual) && actual == expected;
}

/* 0 leaves the bootloader available via SWD, 1 boots normally, 2 starts a trial. */
uint8_t Boot_Decide(void)
{
    FirmwareRecord record;
    if (!Boot_ExternalInit() || !Fw_Load(&record)) return Boot_AppValid();
    if (record.state == FW_READY) {
        if (!source_matches(FW_STAGE_BASE, record.size, record.image_crc)) {
            (void)Fw_Store(&record, FW_REJECTED);
            return Boot_AppValid();
        }
        if (!Boot_AppValid() || !Boot_Backup(&record.backup_crc) ||
            !Fw_Store(&record, FW_INSTALLING)) return Boot_AppValid();
    }

    if (record.state == FW_INSTALLING) {
        if (source_matches(FW_STAGE_BASE, record.size, record.image_crc) &&
            Boot_Install(FW_STAGE_BASE, record.size) &&
            Boot_AppMatches(record.size, record.image_crc)) {
            if (!Fw_Store(&record, FW_TRIAL)) return 0u;
        } else if (!Fw_Store(&record, FW_RESTORING)) return 0u;
    }

    if (record.state == FW_TRIAL) {
        if (record.attempts < FW_TRIAL_LIMIT && Boot_AppMatches(record.size, record.image_crc)) {
            ++record.attempts;
            return Fw_Store(&record, FW_TRIAL) ? 2u : 0u;
        }
        if (!Fw_Store(&record, FW_RESTORING)) return 0u;
    }

    if (record.state == FW_RESTORING) {
        if (!source_matches(FW_BACKUP_BASE, FW_APP_CAPACITY, record.backup_crc) ||
            !Boot_Install(FW_BACKUP_BASE, FW_APP_CAPACITY) ||
            !Boot_AppMatches(FW_APP_CAPACITY, record.backup_crc) ||
            !Fw_Store(&record, FW_ROLLED_BACK)) return 0u;
    }
    return Boot_AppValid();
}

#ifndef BOOT_HOST_TEST
int main(void)
{
    uint8_t result = Boot_Decide();
    if (result) Boot_Enter(result == 2u);
    for (;;) {}
}
#endif
