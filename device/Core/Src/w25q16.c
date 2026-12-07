/* Standard SPI commands for Winbond W25Q16BV; see the datasheet section 8. */
#include "main.h"
#include "spi.h"
#include "w25q16.h"
#include "cmsis_os2.h"
#include <string.h>

enum { READ_ID = 0x9F, READ_DATA = 0x03, PAGE_PROGRAM = 0x02,
       WRITE_ENABLE = 0x06, READ_STATUS = 0x05, ERASE_SECTOR = 0x20 };

static volatile uint8_t claimed;
static uint32_t id;

static uint8_t claim(void)
{
    uint32_t primask = __get_PRIMASK();
    __disable_irq();
    uint8_t free_bus = (uint8_t)!claimed;
    if (free_bus) claimed = 1u;
    __set_PRIMASK(primask);
    return free_bus;
}

static uint8_t exchange(uint8_t opcode, uint32_t addr, uint8_t has_addr,
                        const void *src, void *dst, uint16_t len)
{
    uint8_t header[] = {opcode, (uint8_t)(addr >> 16), (uint8_t)(addr >> 8), (uint8_t)addr};
    uint8_t ok;

    GPIO_ResetBits(W25Q_CS_GPIO_Port, W25Q_CS_Pin);
    ok = SPI2_Transmit(header, (uint16_t)(has_addr ? 4u : 1u), 30u);
    if (ok && src) ok = SPI2_Transmit((const uint8_t *)src, len, 30u);
    if (ok && dst) {
        memset(dst, 0xff, len);
        ok = SPI2_TransmitReceive((const uint8_t *)dst, (uint8_t *)dst, len, 50u);
    }
    GPIO_SetBits(W25Q_CS_GPIO_Port, W25Q_CS_Pin);
    return ok;
}

static uint8_t wait_ready(uint32_t timeout)
{
    uint32_t start = BSP_Millis();
    do {
        uint8_t status;
        if (!exchange(READ_STATUS, 0u, 0u, 0, &status, 1u)) return 0u;
        if (!(status & 1u)) return 1u;
        if (osKernelGetState() == osKernelRunning) (void)osDelay(1u);
        else BSP_DelayMs(1u);
    } while (BSP_Millis() - start < timeout);
    return 0u;
}

static uint8_t enable_write(void)
{
    uint8_t status = 0u;
    return (uint8_t)(exchange(WRITE_ENABLE, 0u, 0u, 0, 0, 0u) &&
                     exchange(READ_STATUS, 0u, 0u, 0, &status, 1u) &&
                     (status & 3u) == 2u);
}

static uint8_t erase_locked(uint32_t addr)
{
    return (uint8_t)(wait_ready(500u) && enable_write() &&
                     exchange(ERASE_SECTOR, addr, 1u, 0, 0, 0u) && wait_ready(500u));
}

static uint8_t program_locked(uint32_t addr, const uint8_t *data, uint16_t len)
{
    if (!wait_ready(500u)) return 0u;
    while (len) {
        uint16_t part = (uint16_t)(W25Q_PAGE_SIZE - addr % W25Q_PAGE_SIZE);
        if (part > len) part = len;
        if (!enable_write() || !exchange(PAGE_PROGRAM, addr, 1u, data, 0, part) ||
            !wait_ready(10u)) return 0u;
        addr += part;
        data += part;
        len = (uint16_t)(len - part);
    }
    return 1u;
}

uint8_t W25Q_Init(void)
{
    uint8_t bytes[3];
    id = 0u;
    /* 上电时钟从 /2 起步，读到 ID 之前先降到 /8（72MHz 下 4.5MHz），与 HAL 版一致。 */
    SPI2_SetPrescaler(SPI_BaudRatePrescaler_8);
    GPIO_SetBits(W25Q_CS_GPIO_Port, W25Q_CS_Pin);
    for (uint8_t attempt = 0u; attempt < 4u; ++attempt) {
        BSP_DelayMs(4u);
        if (exchange(READ_ID, 0u, 0u, 0, bytes, sizeof(bytes))) {
            id = ((uint32_t)bytes[0] << 16) | ((uint32_t)bytes[1] << 8) | bytes[2];
            if (id == W25Q_ID) return 1u;
        }
    }
    return 0u;
}

uint32_t W25Q_ReadId(void) { return id; }

uint8_t W25Q_Read(uint32_t addr, void *buf, uint16_t len)
{
    if (!buf || !len || addr > W25Q_CAPACITY - len || id != W25Q_ID || !claim()) return 0u;
    uint8_t ok = (uint8_t)(wait_ready(500u) && exchange(READ_DATA, addr, 1u, 0, buf, len));
    claimed = 0u;
    return ok;
}

uint8_t W25Q_Erase(uint32_t addr)
{
    if (addr >= W25Q_CAPACITY || addr % W25Q_SECTOR_SIZE || id != W25Q_ID || !claim()) return 0u;
    uint8_t ok = erase_locked(addr);
    claimed = 0u;
    return ok;
}

uint8_t W25Q_Program(uint32_t addr, const void *buf, uint16_t len)
{
    if (!buf || !len || addr > W25Q_CAPACITY - len || id != W25Q_ID || !claim()) return 0u;
    uint8_t ok = program_locked(addr, buf, len);
    claimed = 0u;
    return ok;
}

uint8_t W25Q_WriteSector(uint32_t sector, const void *buf, uint32_t len)
{
    if (sector >= W25Q_CAPACITY / W25Q_SECTOR_SIZE || !buf || !len || len > W25Q_SECTOR_SIZE ||
        id != W25Q_ID || !claim()) return 0u;
    uint32_t addr = sector * W25Q_SECTOR_SIZE;
    uint8_t ok = (uint8_t)(erase_locked(addr) && program_locked(addr, buf, (uint16_t)len));
    claimed = 0u;
    return ok;
}
