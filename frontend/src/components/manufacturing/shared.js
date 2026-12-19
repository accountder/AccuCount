import { STATUS } from '../trade/shared'

export const WO_STATUS = {
  draft: { color: 'orange', label: '草稿' },
  in_progress: { color: 'processing', label: '生产中' },
  completed: { color: 'green', label: '已完工' },
  cancelled: { color: 'default', label: '已取消' },
}

export const COST_TYPE = {
  labor: { color: 'blue', label: '直接人工' },
  overhead: { color: 'purple', label: '制造费用' },
}

export const ENTRY_STATUS = STATUS

export function woTag(r) {
  const c = WO_STATUS[r?.status] || { color: 'default', label: r?.status }
  return { color: c.color, label: r?.status_label || c.label }
}

export function itemText(i) {
  if (!i) return ''
  return `${i.code || ''} ${i.name || ''}${i.spec ? `（${i.spec}）` : ''}`.trim()
}

export function itemSelectOptions(items) {
  return (items || []).map((i) => ({
    value: i.id,
    label: `${itemText(i)} · ${i.uom || ''}${i.is_lot ? ' · 批次' : ''}`,
  }))
}

export function whSelectOptions(whs) {
  return (whs || []).map((w) => ({ value: w.id, label: `${w.code} ${w.name}` }))
}

export function accountSelectOptions(accounts) {
  return (accounts || []).map((a) => ({ value: a.id, label: `${a.code} ${a.name}` }))
}