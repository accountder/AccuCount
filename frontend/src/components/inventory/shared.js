import { fmt } from '../../api'

export const RATES = [
  { value: 1300, label: '13%' },
  { value: 900, label: '9%' },
  { value: 600, label: '6%' },
  { value: 500, label: '5%' },
  { value: 300, label: '3%' },
  { value: 100, label: '1%' },
  { value: 0, label: '不涉税' },
]

export const ENTRY_STATUS = {
  draft: { color: 'orange', label: '草稿' },
  submitted: { color: 'blue', label: '已提交' },
  cancelled: { color: 'default', label: '已取消' },
}

export const VOUCHER_STATUS_LABEL = {
  draft: '凭证待审核',
  audited: '凭证已审核',
  posted: '凭证已入账',
  void: '凭证已作废',
}

export const PURPOSE_COLOR = {
  other_in: 'green',
  other_out: 'orange',
  stocktake: 'purple',
  transfer: 'blue',
}

/** 库存管理页面直接录入的单据类型（购销类入库/出库由采购、销售模块生成） */
export const DIRECT_PURPOSES = ['other_in', 'other_out', 'stocktake', 'transfer']

export const qtyText = (q) => (Number(q) || 0).toLocaleString('zh-CN', { maximumFractionDigits: 3 })

export const unitCostText = (v) =>
  (Number(v) || 0).toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 4 })

export function lineSummary(lines = []) {
  if (!lines.length) return '—'
  return lines
    .map((l) => `${l.item_name || l.item_code || '存货'} ×${qtyText(l.qty)}`)
    .join('；')
}

export function itemOptionLabel(item) {
  const stock = item.stock_qty ? `（结存 ${qtyText(item.stock_qty)} ${item.uom}）` : ''
  return `${item.code} ${item.name}${stock}${item.enabled ? '' : '（已停用）'}`
}

export function accountOptionLabel(a) {
  return `${a.code} ${String(a.name || '').trim()}`
}

export function entryWarehouseText(entry, warehousesById) {
  if (entry.purpose === 'transfer') {
    const from = warehousesById[entry.from_warehouse_id]?.name || '—'
    const to = warehousesById[entry.to_warehouse_id]?.name || '—'
    return `${from} → ${to}`
  }
  const id = entry.purpose === 'other_out' ? entry.from_warehouse_id : entry.to_warehouse_id
  return warehousesById[id]?.name || '—'
}

export function moneyText(v) {
  return fmt(v)
}

export function taxRateLabel(rate) {
  return RATES.find((x) => x.value === rate)?.label || `${(Number(rate) || 0) / 100}%`
}