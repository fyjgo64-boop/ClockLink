/*
 * cmsis_compiler.h —— 最小兼容层
 *
 * 本项目用的是 SPL V3.5 自带的 core_cm3.h（CMSIS 1.x），它不提供
 * cmsis_compiler.h；而 FreeRTOS 自带的 CMSIS-RTOS2 包装层会包含它。
 * 这里只补齐该包装层实际用到的 ARMCC 5.x 宏，避免引入两套 CMSIS 版本。
 */

#ifndef __CMSIS_COMPILER_H
#define __CMSIS_COMPILER_H

#include <stdint.h>

#ifndef __ASM
#define __ASM __asm
#endif
#ifndef __INLINE
#define __INLINE __inline
#endif
#ifndef __STATIC_INLINE
#define __STATIC_INLINE static __inline
#endif
#ifndef __STATIC_FORCEINLINE
#define __STATIC_FORCEINLINE static __forceinline
#endif
#ifndef __NO_RETURN
#define __NO_RETURN __declspec(noreturn)
#endif
#ifndef __USED
#define __USED __attribute__((used))
#endif
#ifndef __WEAK
#define __WEAK __attribute__((weak))
#endif
#ifndef __PACKED
#define __PACKED __attribute__((packed))
#endif
#ifndef __ALIGNED
#define __ALIGNED(x) __attribute__((aligned(x)))
#endif
#ifndef __RESTRICT
#define __RESTRICT
#endif
#ifndef __NO_INIT
#define __NO_INIT
#endif
#ifndef __COMPILER_BARRIER
#define __COMPILER_BARRIER() __ASM volatile("" ::: "memory")
#endif

/* CMSIS-RTOS2 用 __get_IPSR() 判断是否在异常里；旧 core_cm3.h 没有这个内联函数。 */
#ifndef __get_IPSR
static __inline uint32_t __get_IPSR(void)
{
    register uint32_t __regIPSR __ASM("ipsr");
    return __regIPSR;
}
#endif

#endif /* __CMSIS_COMPILER_H */
