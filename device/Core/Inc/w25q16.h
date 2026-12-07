/*
 * w25q16.h —— W25Q16BV（2 MB SPI NOR Flash）最小驱动
 *
 * 接线（见原理图）：PB13 = CLK，PB15 = DI(IO0)，PB14 = DO(IO1)，PB12 = CS，
 *      WP# / HOLD# 已上拉到 3.3V，所以只用标准 SPI 模式即可。
 * 只实现本项目需要的四个操作：读 JEDEC ID、读数据、擦 4 KB 扇区、写数据。
 */

#ifndef W25Q16_H
#define W25Q16_H

#include <stdint.h>

#define W25Q_CAPACITY 0x200000u
#define W25Q_SECTOR_SIZE 4096u
#define W25Q_PAGE_SIZE 256u
#define W25Q_ID 0xEF4015u
/* The last two sectors alternate between committed course schedules. */
#define W25Q_COURSE_BASE (W25Q_CAPACITY - 2u * W25Q_SECTOR_SIZE)
/* Two 16 KiB slots for today's OLED bitmaps. */
#define W25Q_DAY_SLOT (4u * W25Q_SECTOR_SIZE)
#define W25Q_DAY_BASE (W25Q_COURSE_BASE - 2u * W25Q_DAY_SLOT)
/* Two independent semester records. Each includes alarm keys, a date index,
 * OLED pages and the original UTF-8 course fields. */
#define W25Q_TERM_SLOT 0x40000u
#define W25Q_TERM_BASE (W25Q_DAY_BASE - 2u * W25Q_TERM_SLOT)

/* 片选：原理图上是 PB12 */
#define W25Q_CS_GPIO_Port GPIOB
#define W25Q_CS_Pin GPIO_PIN_12

/* 初始化 SPI2 速率与片选；返回 1 表示读到合法 JEDEC ID（EF 40 15） */
uint8_t W25Q_Init(void);

/* 读 JEDEC ID：正常应为 0xEF4015（W25Q16BV） */
uint32_t W25Q_ReadId(void);

/* 地址为字节地址。读写失败或忙时返回 0。Program 要求目标已擦除。 */
uint8_t W25Q_Read(uint32_t addr, void *buf, uint16_t len);
uint8_t W25Q_Erase(uint32_t addr);
uint8_t W25Q_Program(uint32_t addr, const void *buf, uint16_t len);

/* 擦除一个 4 KB 扇区并写入数据（len <= 4096）；返回 1 成功 */
uint8_t W25Q_WriteSector(uint32_t sector, const void *buf, uint32_t len);

#endif /* W25Q16_H */
