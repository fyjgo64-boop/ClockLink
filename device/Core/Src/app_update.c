#include "main.h"
#include "fw_update.h"
#include "w25q16.h"
#include <string.h>

static uint32_t size, expected_crc, received;
static volatile uint8_t display_ready;
static uint8_t boot_checked;

uint8_t AppFw_Begin(uint32_t length, uint32_t crc)
{
    FirmwareRecord record;
    if (length < 8u || length > FW_APP_CAPACITY || !Fw_Load(&record) ||
        (record.state >= FW_READY && record.state <= FW_TRIAL) ||
        record.state == FW_RESTORING) return 0u;
    size = length;
    expected_crc = crc;
    received = 0u;
    return 1u;
}

uint8_t AppFw_Write(uint32_t offset, const uint8_t *bytes, uint32_t length)
{
    uint8_t check[FW_CHUNK_BYTES];
    if (!length || length > sizeof(check) || offset > received || offset >= size ||
        length > size - offset || (length != sizeof(check) && offset + length != size) ||
        (offset % sizeof(check))) return 0u;
    uint32_t addr = FW_STAGE_BASE + offset;
    /* Retrying an acknowledged block performs a readback, never another erase. */
    if (offset < received)
        return offset + length <= received && W25Q_Read(addr, check, (uint16_t)length) &&
               !memcmp(check, bytes, length);
    if (!(offset % W25Q_SECTOR_SIZE) && !W25Q_Erase(addr)) return 0u;
    if (!W25Q_Program(addr, bytes, (uint16_t)length)) return 0u;
    received += length;
    return 1u;
}

uint8_t AppFw_Commit(void)
{
    FirmwareRecord record;
    uint32_t crc, vector[2];
    if (!size || received != size || !Fw_Load(&record)) return 0u;
    if (record.state == FW_READY)
        return record.size == size && record.image_crc == expected_crc;
    if (record.state == FW_TRIAL || record.state == FW_INSTALLING || record.state == FW_RESTORING ||
        !W25Q_Read(FW_STAGE_BASE, vector, sizeof(vector)) || !Fw_ValidVector(vector, size) ||
        !Fw_ExternalCrc(FW_STAGE_BASE, size, &crc) || crc != expected_crc) return 0u;
    record.size = size;
    record.image_crc = crc;
    record.backup_crc = 0u;
    record.attempts = 0u;
    return Fw_Store(&record, FW_READY);
}

void AppFw_DisplayReady(void)
{
    display_ready = 1u;
}

void AppFw_Service(void)
{
    if (!boot_checked) {
        FirmwareRecord record;
        if (!display_ready || !Fw_Load(&record)) return;
        if (record.state == FW_TRIAL && !Fw_Store(&record, FW_CONFIRMED)) return;
        boot_checked = 1u;
    }
    /* Refreshes an already running watchdog. It does not start it. */
    IWDG->KR = 0xaaaau;
}
