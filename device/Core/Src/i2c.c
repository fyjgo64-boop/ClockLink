/*
 * i2c.c —— I2C1（PB8/PB9 重映射）阻塞式发送
 *
 * 【为什么是阻塞式】
 *   上一版用"事件中断 + DMA"发送整屏，结果整屏全黑。原因是 STM32F1 的硬件 I2C
 *   在中断模式下，每个事件标志（SB / ADDR / BTF / AF …）都必须由中断服务程序
 *   按手册规定的顺序逐个清除：SB 要"读 SR1 后写 DR"，ADDR 要"读 SR1 后读 SR2"。
 *   只要漏清一个，中断退出后标志仍为 1，NVIC 立刻再次进入同一个 ISR，
 *   形成中断风暴——CPU 100% 被 ISR 占满，OLED_Init() 连初始化命令都发不出去，
 *   表现就是屏幕全黑。
 *
 *   这里改成最朴素的"发完才返回"的阻塞实现：只用 TXE（数据寄存器空）和
 *   BTF（字节发送完成）两个标志，逻辑与课程资料里的标准库 OLED 例程一致，
 *   不依赖任何中断、不依赖 DMA，出错面最小，最容易在实板上一次跑通。
 *
 * 【性能说明】
 *   128x64 整屏 1KB 数据在 400kHz 下约 25ms，瓶颈是 I2C 总线本身而不是 CPU，
 *   所以 HAL 版（DMA）的实际传输时间同样是 25ms/帧，视觉帧率完全一样（约 40fps）。
 *   DMA 只是省 CPU，并不会让总线变快；本项目显示刷新已由 DisplayTask 节拍控制，
 *   阻塞这 25ms 不会影响时钟 / 串口 / 按键任务（串口接收是中断 + 环形缓冲）。
 *
 * 【对外接口】
 *   保持与 HAL 版相同的形状：命令用 I2C1_WriteBlocking()，整屏用
 *   I2C1_StartWriteDMA() + I2C1_PollDMA()。虽然名字里还有 DMA，但实际是在
 *   StartWriteDMA() 内部一次发完（同步完成），PollDMA() 立刻返回 DONE，
 *   因此调用方 oled.c 完全不需要修改。
 */

#include "i2c.h"

/* 单个等待的寄存器自旋上限。72MHz 下一次判读约几十个周期：
 * 正常情况下一字节只要 22.5us（400kHz），几十万次自旋约合数十毫秒，
 * 只有在总线异常（从机拉死 SDA / 时钟被拉低）时才会走到这个上限。 */
#define I2C_SPIN_LIMIT 300000u

/* 一次完整发送结束后的状态（保持给 I2C1_PollDMA() 使用） */
static volatile uint8_t s_dma_state = I2C1_DMA_DONE;

/* F1 特有：BUSY 位要"读 SR1 后再写 CR1 的 STOP"才能干净清零，
 * 所以这里不直接用 I2C_GenerateSTOP()。 */
static void bus_release(void)
{
    (void)I2C1->SR1;
    I2C1->CR1 |= I2C_CR1_STOP;
}

static uint8_t wait_flag(uint32_t flag)
{
    uint32_t limit = I2C_SPIN_LIMIT;

    while (I2C_GetFlagStatus(I2C1, flag) == RESET) {
        if (limit-- == 0u) return 0u;
    }
    return 1u;
}

static uint8_t wait_bus_idle(void)
{
    uint32_t limit = I2C_SPIN_LIMIT;

    while ((I2C1->SR2 & I2C_SR2_BUSY) != 0u) {
        if (limit-- == 0u) {
            bus_release();
            return 0u;
        }
    }
    return 1u;
}

/* START + 从机地址 + 控制字节（0x00 命令流 / 0x40 数据流）。
 * 成功返回 1，此时 TXE=1，可以紧接着写数据。 */
static uint8_t start_tx(uint8_t addr8, uint8_t control)
{
    uint32_t limit = I2C_SPIN_LIMIT;

    if (!wait_bus_idle()) return 0u;

    I2C_GenerateSTART(I2C1, ENABLE);
    if (!wait_flag(I2C_FLAG_SB)) {          /* 起始位已发出 */
        bus_release();
        return 0u;
    }

    /* SPL 内部会按 7 位地址处理：DR = addr8 & 0xFE */
    I2C_Send7bitAddress(I2C1, addr8, I2C_Direction_Transmitter);

    for (;;) {
        uint32_t sr1 = I2C1->SR1;

        if ((sr1 & I2C_SR1_ADDR) != 0u) {   /* 从机 ACK */
            (void)I2C1->SR2;                /* 读 SR1 后读 SR2 清 ADDR */
            break;
        }
        if ((sr1 & I2C_SR1_AF) != 0u) {     /* 从机 NACK：地址没人应答 */
            I2C_ClearFlag(I2C1, I2C_FLAG_AF);
            bus_release();
            return 0u;
        }
        if (limit-- == 0u) {
            bus_release();
            return 0u;
        }
    }

    I2C_SendData(I2C1, control);
    if (!wait_flag(I2C_FLAG_TXE)) {         /* 控制字节已进移位寄存器 */
        bus_release();
        return 0u;
    }
    return 1u;
}

/* 连续写数据，最后等 BTF 确认字节已完整移出，再给 STOP。 */
static uint8_t send_stream(const uint8_t *data, uint16_t len)
{
    uint16_t i;

    for (i = 0u; i < len; ++i) {
        if (!wait_flag(I2C_FLAG_TXE)) {
            bus_release();
            return 0u;
        }
        I2C_SendData(I2C1, data[i]);
    }

    /* BTF=1 表示 DR 和移位寄存器都已空（最后一字节真正发上总线了），
     * 这时给 STOP 才不会截断最后几个 bit。 */
    if (!wait_flag(I2C_FLAG_BTF)) {
        bus_release();
        return 0u;
    }
    I2C_GenerateSTOP(I2C1, ENABLE);
    return 1u;
}

/* ---------------------------- 对外接口 ---------------------------- */

/* 总线恢复：I2C 外设关掉，把 PB8/PB9 当开漏 GPIO 手动打 9 个 SCL 时钟，
 * 让可能停在"读数据中途、把 SDA 拉低"状态的从机把这一个字节吐完，再补 STOP。 */
static void bus_clear(void)
{
    GPIO_InitTypeDef gpio;
    uint8_t i;

    I2C_Cmd(I2C1, DISABLE);

    RCC_APB2PeriphClockCmd(RCC_APB2Periph_GPIOB, ENABLE);
    gpio.GPIO_Pin   = GPIO_Pin_8 | GPIO_Pin_9;   /* PB8=SCL, PB9=SDA */
    gpio.GPIO_Speed = GPIO_Speed_50MHz;
    gpio.GPIO_Mode  = GPIO_Mode_Out_OD;
    GPIO_Init(GPIOB, &gpio);

    GPIO_SetBits(GPIOB, GPIO_Pin_8 | GPIO_Pin_9);
    BSP_DelayMs(1u);

    for (i = 0u; i < 9u; ++i) {
        GPIO_ResetBits(GPIOB, GPIO_Pin_8);
        BSP_DelayMs(1u);
        GPIO_SetBits(GPIOB, GPIO_Pin_8);
        BSP_DelayMs(1u);
    }

    /* 手动补一个 STOP：SCL 低 → SDA 拉低 → SCL 拉高 → SDA 拉高 */
    GPIO_ResetBits(GPIOB, GPIO_Pin_8);
    GPIO_ResetBits(GPIOB, GPIO_Pin_9);
    BSP_DelayMs(1u);
    GPIO_SetBits(GPIOB, GPIO_Pin_8);
    BSP_DelayMs(1u);
    GPIO_SetBits(GPIOB, GPIO_Pin_9);
    BSP_DelayMs(1u);
}

void MX_I2C1_Init(void)
{
    GPIO_InitTypeDef gpio;
    I2C_InitTypeDef  i2c;

    RCC_APB2PeriphClockCmd(RCC_APB2Periph_GPIOB | RCC_APB2Periph_AFIO, ENABLE);
    RCC_APB1PeriphClockCmd(RCC_APB1Periph_I2C1, ENABLE);

    /* 上电（或上一次运行中途被复位/掉电）时，SSD1306 可能正收到半个字节，
     * 把 SDA 一直拉低导致之后所有 START 都失败。先手动打 9 个 SCL 时钟
     * 让它把这一个字节吐完并补一个 STOP，保证总线回到空闲状态。 */
    bus_clear();

    /* I2C1 重映射到 PB8(SCL) / PB9(SDA) */
    GPIO_PinRemapConfig(GPIO_Remap_I2C1, ENABLE);
    gpio.GPIO_Pin   = GPIO_Pin_8 | GPIO_Pin_9;
    gpio.GPIO_Mode  = GPIO_Mode_AF_OD;
    gpio.GPIO_Speed = GPIO_Speed_50MHz;
    GPIO_Init(GPIOB, &gpio);

    I2C_DeInit(I2C1);                   /* 复位配置寄存器，CR1=0（外设关闭） */
    I2C_StructInit(&i2c);
    i2c.I2C_Mode                = I2C_Mode_I2C;
    i2c.I2C_DutyCycle           = I2C_DutyCycle_2;
    i2c.I2C_OwnAddress1         = 0u;
    i2c.I2C_Ack                 = I2C_Ack_Enable;
    i2c.I2C_AcknowledgedAddress = I2C_AcknowledgedAddress_7bit;
    i2c.I2C_ClockSpeed          = CLOCKLINK_OLED_I2C_HZ;
    I2C_Init(I2C1, &i2c);

    /* 不开任何 I2C 中断（NVIC 也不开）：本驱动全部靠轮询标志位，
     * 避免事件标志清理不干净导致的中断风暴。 */
    I2C_Cmd(I2C1, ENABLE);

    s_dma_state = I2C1_DMA_DONE;
}

void I2C1_Recover(void)
{
    /* MX_I2C1_Init() 里已经包含 bus_clear()（9 个 SCL 时钟 + STOP），
     * 这里直接重新初始化即可。 */
    MX_I2C1_Init();
    s_dma_state = I2C1_DMA_DONE;
}

uint8_t I2C1_Probe(uint8_t addr8, uint32_t timeout_ms)
{
    uint32_t limit = I2C_SPIN_LIMIT;
    (void)timeout_ms;                   /* 统一用自旋上限兜底，不依赖系统节拍 */

    if (!wait_bus_idle()) return 0u;

    I2C_GenerateSTART(I2C1, ENABLE);
    if (!wait_flag(I2C_FLAG_SB)) return 0u;

    I2C_Send7bitAddress(I2C1, addr8, I2C_Direction_Transmitter);

    for (;;) {
        uint32_t sr1 = I2C1->SR1;

        if ((sr1 & I2C_SR1_ADDR) != 0u) {   /* 有应答 */
            (void)I2C1->SR2;                /* 清 ADDR */
            I2C_GenerateSTOP(I2C1, ENABLE);
            return 1u;
        }
        if ((sr1 & I2C_SR1_AF) != 0u) {     /* 没人应答 */
            I2C_ClearFlag(I2C1, I2C_FLAG_AF);
            bus_release();
            return 0u;
        }
        if (limit-- == 0u) {
            bus_release();
            return 0u;
        }
    }
}

uint8_t I2C1_WriteBlocking(uint8_t addr8, uint8_t control,
                           const uint8_t *data, uint16_t len, uint32_t timeout_ms)
{
    (void)timeout_ms;

    if (len != 0u && data == 0) return 0u;
    if (!start_tx(addr8, control)) return 0u;
    return send_stream(data, len);
}

/* 名字保留 DMA 是为了不动 oled.c：实际是同步发完再返回。 */
uint8_t I2C1_StartWriteDMA(uint8_t addr8, uint8_t control,
                           const uint8_t *data, uint16_t len)
{
    uint8_t ok;

    if (len != 0u && data == 0) return 0u;
    if (!start_tx(addr8, control)) {
        s_dma_state = I2C1_DMA_ERROR;
        return 0u;
    }
    ok = send_stream(data, len);
    s_dma_state = ok ? I2C1_DMA_DONE : I2C1_DMA_ERROR;
    return ok;
}

uint8_t I2C1_PollDMA(void)
{
    /* 传输已在 I2C1_StartWriteDMA() 内完成，这里直接返回结果。
     * oled.c 的 TX_ACTIVE → TX_DONE 状态机照旧工作。 */
    return s_dma_state;
}
