#include "fw_update.h"
#include "w25q16.h"
#include <stddef.h>
#include <string.h>

#define RECORD_COMMIT 0x31505746u
#define RECORD_BODY_OFFSET offsetof(FirmwareRecord, generation)
#define RECORD_CRC_OFFSET offsetof(FirmwareRecord, record_crc)

static uint32_t crc_step(uint32_t crc, const uint8_t *input, uint32_t count)
{
    while (count--) {
        crc ^= *input++;
        for (uint8_t i = 0; i < 8u; ++i)
            crc = (crc >> 1) ^ (0xedb88320u & (0u - (crc & 1u)));
    }
    return crc;
}

uint32_t Fw_Crc32(const void *bytes, uint32_t length)
{
    return ~crc_step(0xffffffffu, bytes, length);
}

uint8_t Fw_ExternalCrc(uint32_t addr, uint32_t length, uint32_t *result)
{
    uint8_t data[FW_CHUNK_BYTES];
    uint32_t crc = 0xffffffffu;
    while (length) {
        uint16_t count = (uint16_t)(length < sizeof(data) ? length : sizeof(data));
        if (!W25Q_Read(addr, data, count)) return 0u;
        crc = crc_step(crc, data, count);
        length -= count;
        addr += count;
    }
    *result = ~crc;
    return 1u;
}

static uint32_t record_crc(const FirmwareRecord *record)
{
    return Fw_Crc32((const uint8_t *)record + RECORD_BODY_OFFSET,
                    RECORD_CRC_OFFSET - RECORD_BODY_OFFSET);
}

static uint8_t valid(const FirmwareRecord *record)
{
    return record->commit == RECORD_COMMIT && record->state >= FW_READY &&
           record->state <= FW_REJECTED && record->size >= 8u &&
           record->size <= FW_APP_CAPACITY && record->record_crc == record_crc(record);
}

uint8_t Fw_Load(FirmwareRecord *record)
{
    FirmwareRecord a, b;
    if (!W25Q_Read(FW_STATE_BASE, &a, sizeof(a)) ||
        !W25Q_Read(FW_STATE_BASE + W25Q_SECTOR_SIZE, &b, sizeof(b))) return 0u;
    uint8_t a_ok = valid(&a);
    uint32_t difference = b.generation - a.generation;
    if (valid(&b) && (!a_ok || (difference && difference < 0x80000000u))) *record = b;
    else if (a_ok) *record = a;
    else memset(record, 0, sizeof(*record));
    return 1u;
}

uint8_t Fw_Store(FirmwareRecord *record, uint32_t state)
{
    FirmwareRecord next = *record, check;
    next.state = state;
    ++next.generation;
    next.commit = RECORD_COMMIT;
    next.record_crc = record_crc(&next);
    uint32_t addr = FW_STATE_BASE + ((next.generation & 1u) ? W25Q_SECTOR_SIZE : 0u);
    const uint8_t *body = (const uint8_t *)&next + RECORD_BODY_OFFSET;
    uint16_t length = (uint16_t)(sizeof(next) - RECORD_BODY_OFFSET);
    if (!W25Q_Erase(addr) ||
        !W25Q_Program(addr + RECORD_BODY_OFFSET, body, length) ||
        !W25Q_Read(addr + RECORD_BODY_OFFSET, (uint8_t *)&check + RECORD_BODY_OFFSET, length) ||
        memcmp((const uint8_t *)&check + RECORD_BODY_OFFSET, body, length) ||
        !W25Q_Program(addr, &next.commit, sizeof(next.commit)) ||
        !W25Q_Read(addr, &check, sizeof(check)) || memcmp(&check, &next, sizeof(next))) return 0u;
    *record = next;
    return 1u;
}

uint8_t Fw_ValidVector(const uint32_t vector[2], uint32_t length)
{
    return vector[0] > 0x20000000u && vector[0] <= 0x20005000u &&
           !(vector[0] & 7u) && (vector[1] & 1u) &&
           vector[1] >= FW_APP_BASE && (vector[1] & ~1u) - FW_APP_BASE < length;
}
