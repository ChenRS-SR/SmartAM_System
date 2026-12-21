const UNRECORDED_TEXT = '未录入'

export const DEFAULT_FLEET_PERIOD_ID = '2026-02-26_2026-08-30'

const recordedPeriods = [
  { id: '2026-02-26_2026-08-30', label: '2026年2月26日—2026年8月30日', printCount: 910, faultCount: 40 },
  { id: '2025-07-01_2025-12-31', label: '2025年7月1日—2025年12月31日', printCount: 901, faultCount: 120 }
]

const buildUnrecordedPeriods = (count = 6) => {
  const periods = []
  let year = 2025
  let firstHalf = true
  for (let index = 0; index < count; index += 1) {
    const label = firstHalf
      ? `${year}年1月1日—${year}年6月30日`
      : `${year}年7月1日—${year}年12月31日`
    const id = firstHalf
      ? `${year}-01-01_${year}-06-30`
      : `${year}-07-01_${year}-12-31`
    periods.push({ id, label, printCount: null, faultCount: null })
    if (firstHalf) year -= 1
    firstHalf = !firstHalf
  }
  return periods
}

export const fleetHistoryPeriods = [...recordedPeriods, ...buildUnrecordedPeriods()]

export function getFleetHistoryStatistics(periodId) {
  const period = fleetHistoryPeriods.find(item => item.id === periodId)
  if (!period || period.printCount == null || period.faultCount == null) {
    return {
      hasData: false,
      printText: UNRECORDED_TEXT,
      faultText: UNRECORDED_TEXT,
      rateText: UNRECORDED_TEXT
    }
  }
  const rate = period.printCount > 0 ? (period.faultCount / period.printCount) * 100 : 0
  return {
    hasData: true,
    printText: String(period.printCount),
    faultText: String(period.faultCount),
    rateText: rate.toFixed(1)
  }
}
