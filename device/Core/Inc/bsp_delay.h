/**
  ******************************************************************************
  * @file    bsp_delay.h
  * @brief   微秒级延时（DWT 周期计数器）
  ******************************************************************************
  */
#ifndef __BSP_DELAY_H
#define __BSP_DELAY_H

#ifdef __cplusplus
extern "C" {
#endif

#include "main.h"

void BSP_DelayInit(void);
void BSP_DelayUs(uint32_t us);

#ifdef __cplusplus
}
#endif

#endif /* __BSP_DELAY_H */
