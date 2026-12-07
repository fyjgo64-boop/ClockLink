#include "boot_platform.h"
#include "fw_update.h"
#include "w25q16.h"
#include "stm32f10x.h"

#define CPU_HSI_HZ 8000000u
#define CYCLE_COUNT (*(volatile uint32_t *)0xe0001004u)
#define CYCLE_CONTROL (*(volatile uint32_t *)0xe0001000u)
#define STM32_PAGE 1024u
#define FLASH_ERRORS (FLASH_SR_PGERR | FLASH_SR_WRPRTERR)

static uint8_t buffer[W25Q_PAGE_SIZE];

void SystemInit(void)
{
    /* Use the reset HSI clock. The relocated APP configures its own clock. */
    CoreDebug->DEMCR |= CoreDebug_DEMCR_TRCENA_Msk;
    CYCLE_COUNT = 0u;
    CYCLE_CONTROL |= 1u;
}

static uint8_t transfer(uint32_t address, uint8_t opcode, uint8_t addressed,
                        const uint8_t *source, uint8_t *destination, uint16_t length)
{
    uint8_t header[4] = {opcode, (uint8_t)(address >> 16), (uint8_t)(address >> 8), (uint8_t)address};
    uint16_t prefix = addressed ? 4u : 1u;
    uint32_t began = CYCLE_COUNT;
    GPIOB->BRR = 1u << 12;
    for (uint16_t i = 0; i < prefix + length; ++i) {
        if (!(SPI2->SR & SPI_SR_TXE)) goto failed;
        uint8_t out = i < prefix ? header[i] : source ? source[i - prefix] : 0xffu;
        *(volatile uint8_t *)&SPI2->DR = out;
        while (!(SPI2->SR & SPI_SR_RXNE)) {
            if (CYCLE_COUNT - began > CPU_HSI_HZ / 20u) goto failed;
        }
        uint8_t in = (uint8_t)SPI2->DR;
        if (i >= prefix && destination) destination[i - prefix] = in;
    }
    while (SPI2->SR & SPI_SR_BSY) {
        if (CYCLE_COUNT - began > CPU_HSI_HZ / 20u) goto failed;
    }
    GPIOB->BSRR = 1u << 12;
    return 1u;

failed:
    GPIOB->BSRR = 1u << 12;
    return 0u;
}

static uint8_t ready(void)
{
    uint32_t began = CYCLE_COUNT;
    uint8_t status;
    do {
        IWDG->KR = 0xaaaau;
        if (!transfer(0, 0x05, 0, 0, &status, 1)) return 0u;
        if (!(status & 1u)) return 1u;
    } while (CYCLE_COUNT - began < CPU_HSI_HZ);
    return 0u;
}

static uint8_t enable_write(void)
{
    uint8_t status;
    return ready() && transfer(0, 0x06, 0, 0, 0, 0) &&
           transfer(0, 0x05, 0, 0, &status, 1) && (status & 3u) == 2u;
}

uint8_t Boot_ExternalInit(void)
{
    uint8_t id[3];
    RCC->APB2ENR |= RCC_APB2ENR_IOPBEN;
    RCC->APB1ENR |= RCC_APB1ENR_SPI2EN;
    GPIOB->BSRR = 1u << 12;
    /* PB12 CS output, PB13/15 alternate-function outputs, PB14 floating input. */
    GPIOB->CRH = (GPIOB->CRH & 0x0000ffffu) | 0xb4b20000u;
    SPI2->CR1 = SPI_CR1_SSM | SPI_CR1_SSI | SPI_CR1_MSTR | SPI_CR1_BR_0 | SPI_CR1_SPE;
    uint32_t began = CYCLE_COUNT;
    while (CYCLE_COUNT - began < CPU_HSI_HZ / 100u) {}
    return ready() && transfer(0, 0x9f, 0, 0, id, sizeof(id)) &&
           id[0] == 0xefu && id[1] == 0x40u && id[2] == 0x15u;
}

uint8_t W25Q_Read(uint32_t addr, void *data, uint16_t length)
{
    return length && addr <= FW_STATE_LIMIT - length && addr >= FW_STAGE_BASE &&
           ready() && transfer(addr, 0x03, 1, 0, data, length);
}

uint8_t W25Q_Erase(uint32_t addr)
{
    return addr >= FW_BACKUP_BASE && addr < FW_STATE_LIMIT && !(addr % W25Q_SECTOR_SIZE) &&
           enable_write() && transfer(addr, 0x20, 1, 0, 0, 0) && ready();
}

uint8_t W25Q_Program(uint32_t addr, const void *data, uint16_t length)
{
    return length && addr >= FW_BACKUP_BASE && addr <= FW_STATE_LIMIT - length &&
           length <= W25Q_PAGE_SIZE - addr % W25Q_PAGE_SIZE &&
           enable_write() && transfer(addr, 0x02, 1, data, 0, length) && ready();
}

uint8_t Boot_AppValid(void)
{
    return Fw_ValidVector((const uint32_t *)FW_APP_BASE, FW_APP_CAPACITY);
}

uint8_t Boot_AppMatches(uint32_t size, uint32_t crc)
{
    return size <= FW_APP_CAPACITY && Fw_ValidVector((const uint32_t *)FW_APP_BASE, size) &&
           Fw_Crc32((const void *)FW_APP_BASE, size) == crc;
}

uint8_t Boot_Backup(uint32_t *crc)
{
    uint32_t actual;
    *crc = Fw_Crc32((const void *)FW_APP_BASE, FW_APP_CAPACITY);
    for (uint32_t off = 0; off < FW_APP_CAPACITY; off += W25Q_PAGE_SIZE) {
        uint32_t addr = FW_BACKUP_BASE + off;
        if ((!(off % W25Q_SECTOR_SIZE) && !W25Q_Erase(addr)) ||
            !W25Q_Program(addr, (const void *)(FW_APP_BASE + off), W25Q_PAGE_SIZE)) return 0u;
    }
    return Fw_ExternalCrc(FW_BACKUP_BASE, FW_APP_CAPACITY, &actual) && actual == *crc;
}

static uint8_t flash_ready(void)
{
    uint32_t began = CYCLE_COUNT;
    while (FLASH->SR & FLASH_SR_BSY) {
        if (CYCLE_COUNT - began > CPU_HSI_HZ / 2u) return 0u;
    }
    return !(FLASH->SR & FLASH_ERRORS);
}

static uint8_t program_bytes(uint32_t addr, const uint8_t *data, uint16_t count)
{
    while (count) {
        uint16_t value = *data++;
        --count;
        if (count) {
            value |= (uint16_t)*data++ << 8;
            --count;
        } else value |= 0xff00u;
        if (value != 0xffffu) {
            *(volatile uint16_t *)addr = value;
            if (!flash_ready() || *(volatile uint16_t *)addr != value) return 0u;
        }
        addr += 2u;
    }
    return 1u;
}

uint8_t Boot_Install(uint32_t source, uint32_t size)
{
    if ((source != FW_STAGE_BASE && source != FW_BACKUP_BASE) || size < 8u || size > FW_APP_CAPACITY)
        return 0u;
    FLASH->KEYR = 0x45670123u;
    FLASH->KEYR = 0xcdef89abu;
    if (FLASH->CR & FLASH_CR_LOCK) return 0u;
    FLASH->SR = FLASH_SR_EOP | FLASH_ERRORS;
    for (uint32_t off = 0; off < FW_APP_CAPACITY; off += STM32_PAGE) {
        IWDG->KR = 0xaaaau;
        FLASH->CR = FLASH_CR_PER;
        FLASH->AR = FW_APP_BASE + off;
        FLASH->CR |= FLASH_CR_STRT;
        if (!flash_ready()) goto failed;
    }
    FLASH->CR = FLASH_CR_PG;
    /* Restore the reset vector only after all the application contents exist. */
    for (uint32_t off = 8u; off < size; off += sizeof(buffer)) {
        uint32_t rest = size - off;
        uint16_t count = (uint16_t)(rest < sizeof(buffer) ? rest : sizeof(buffer));
        IWDG->KR = 0xaaaau;
        if (!W25Q_Read(source + off, buffer, count) ||
            !program_bytes(FW_APP_BASE + off, buffer, count)) goto failed;
    }
    if (!W25Q_Read(source, buffer, 8u) ||
        !program_bytes(FW_APP_BASE + 4u, buffer + 4u, 4u) ||
        !program_bytes(FW_APP_BASE, buffer, 4u)) goto failed;
    FLASH->CR = FLASH_CR_LOCK;
    return 1u;

failed:
    FLASH->CR = FLASH_CR_LOCK;
    return 0u;
}

__asm void Boot_Jump(uint32_t stack, uint32_t entry)
{
    MSR MSP, r0
    CPSIE i
    BX r1
}

void Boot_Enter(uint8_t trial)
{
    const uint32_t *vector = (const uint32_t *)FW_APP_BASE;
    __disable_irq();
    RCC->APB1RSTR |= RCC_APB1RSTR_SPI2RST;
    RCC->APB1RSTR &= ~RCC_APB1RSTR_SPI2RST;
    SCB->VTOR = FW_APP_BASE;
    if (trial) {
        IWDG->KR = 0x5555u;
        IWDG->PR = 6u;
        IWDG->RLR = 1250u;
        IWDG->KR = 0xaaaau;
        IWDG->KR = 0xccccu;
    }
    __DSB();
    __ISB();
    Boot_Jump(vector[0], vector[1]);
}
