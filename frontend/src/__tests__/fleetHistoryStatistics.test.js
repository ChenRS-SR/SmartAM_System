import { describe, expect, it } from 'vitest'
import { DEFAULT_FLEET_PERIOD_ID, fleetHistoryPeriods, getFleetHistoryStatistics } from '../utils/fleetHistoryStatistics'

describe('fleetHistoryStatistics', () => {
  it('默认选中最近已录入的半年周期', () => {
    const defaultPeriod = fleetHistoryPeriods[0]
    expect(defaultPeriod.id).toBe(DEFAULT_FLEET_PERIOD_ID)
    expect(defaultPeriod.label).toBe('2026年2月26日—2026年8月30日')
  })

  it('2025年7月1日—2025年12月31日返回901次打印、120次故障、13.3%故障率', () => {
    expect(getFleetHistoryStatistics('2025-07-01_2025-12-31')).toEqual({
      hasData: true,
      printText: '901',
      faultText: '120',
      rateText: '13.3'
    })
  })

  it('2026年2月26日—2026年8月30日返回910次打印、40次故障、4.4%故障率', () => {
    expect(getFleetHistoryStatistics('2026-02-26_2026-08-30')).toEqual({
      hasData: true,
      printText: '910',
      faultText: '40',
      rateText: '4.4'
    })
  })

  it('2025年7月1日之前的半年周期均显示未录入', () => {
    const earlierPeriods = fleetHistoryPeriods.filter(item => item.id < '2025-07-01')
    expect(earlierPeriods.length).toBeGreaterThan(0)
    expect(earlierPeriods[0].label).toBe('2025年1月1日—2025年6月30日')
    for (const period of earlierPeriods) {
      expect(getFleetHistoryStatistics(period.id)).toEqual({
        hasData: false,
        printText: '未录入',
        faultText: '未录入',
        rateText: '未录入'
      })
    }
  })

  it('未知周期显示未录入', () => {
    expect(getFleetHistoryStatistics('unknown').printText).toBe('未录入')
  })
})
