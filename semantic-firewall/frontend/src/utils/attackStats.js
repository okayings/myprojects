export const ATTACK_TYPES = [
  { key: 'Time-Based Injection', label: '时间延迟', color: '#2574bd' },
  { key: 'Error-Based Injection', label: '错误注入', color: '#da7d36' },
  { key: 'Blind Injection', label: '盲注', color: '#5b9d88' },
  { key: 'Stacked Queries Injection', label: '堆叠查询', color: '#865ec4' },
  { key: 'Other Injection', label: '其他', color: '#7b879e' }
]

export function formatDate(date) {
  return [date.getFullYear(), String(date.getMonth() + 1).padStart(2, '0'), String(date.getDate()).padStart(2, '0')].join('-')
}

export function recentDays(days) {
  const end = new Date()
  const start = new Date(end)
  start.setDate(start.getDate() - days + 1)
  return [formatDate(start), formatDate(end)]
}

function dateFromString(value) {
  const [year, month, day] = value.split('-').map(Number)
  return new Date(year, month - 1, day)
}

function numberOf(value) {
  const number = Number(value)
  return Number.isFinite(number) && number > 0 ? number : 0
}

export function normalizeStats(dataList, range) {
  const byDate = new Map()
  const cursor = dateFromString(range[0])
  const end = dateFromString(range[1])
  while (cursor <= end) {
    const date = formatDate(cursor)
    byDate.set(date, { date, sql: 0, dangerous: 0, types: ATTACK_TYPES.map(() => 0) })
    cursor.setDate(cursor.getDate() + 1)
  }
  ;(Array.isArray(dataList) ? dataList : []).forEach(record => {
    const date = String(record.date || '').slice(0, 10)
    const item = byDate.get(date)
    if (!item) return
    item.sql += numberOf(record.sqlCount)
    item.dangerous += numberOf(record.dangerousSqlCount)
    Object.entries(record.map || {}).forEach(([key, value]) => {
      const index = ATTACK_TYPES.findIndex(type => type.key === key)
      item.types[index === -1 ? ATTACK_TYPES.length - 1 : index] += numberOf(value)
    })
  })
  const days = Array.from(byDate.values())
  const total = days.reduce((sum, item) => sum + item.sql, 0)
  const dangerous = days.reduce((sum, item) => sum + item.dangerous, 0)
  const types = ATTACK_TYPES.map((type, index) => ({
    ...type, count: days.reduce((sum, item) => sum + item.types[index], 0)
  }))
  return { days, total, dangerous, types }
}
