import dayjs from 'dayjs'
import { fmt } from '../../api'

/** 默认业务日期：若今天所在期间未结账则取今天，否则取可选未结期间的最后一天所属月 01 日 */
export function defaultBusinessDate(period, periods = []) {
  const today = dayjs()
  const todayCode = today.format('YYYY-MM')
  const open = (periods || []).filter((p) => p.status === 'open').map((p) => p.code).sort()
  if (open.includes(todayCode)) return today
  const target = open.includes(period) ? period : (open[open.length - 1] || period || todayCode)
  return todayCode === target ? today : dayjs(`${target}-01`)
}

export const STATUS = {
  draft: { color: 'orange', label: '草稿' },
  submitted: { color: 'blue', label: '已提交' },
  cancelled: { color: 'default', label: '已取消' },
}

export const PAY_STATUS = {
  unpaid: { color: 'red', label: '未结' },
  partial: { color: 'gold', label: '部分结清' },
  paid: { color: 'green', label: '已结清' },
}

export const VOUCHER_STATUS_LABEL = {
  draft: '凭证待审核',
  audited: '凭证已审核',
  posted: '凭证已入账',
  void: '凭证已作废',
}

export const KIND_LABEL = {
  purchase: { title: '采购', partner: '供应商', partnerType: 'supplier', entry: '采购入库单', entryShort: '入库', doc: '采购订单', invoice: '采购发票', payment: '付款单', ret: '采购退货单' },
  sales: { title: '销售', partner: '客户', partnerType: 'customer', entry: '销售发货单', entryShort: '发货', doc: '销售订单', invoice: '销售发票', payment: '收款单', ret: '销售退货单' },
}

export const qtyText = (q) => (Number(q) || 0).toLocaleString('zh-CN', { maximumFractionDigits: 3 })
export const money = (v) => fmt(v)

export function taxRateLabel(tm, rate) {
  return (tm?.tax_rates || []).find((r) => r.value === rate)?.label
    || `${(Number(rate) || 0) / 100}%`
}

export function taxRateOptions(tm) {
  return (tm?.tax_rates || []).map((r) => ({ value: r.value, label: r.label }))
}

export function partnerOptions(tm, kind) {
  const ptype = KIND_LABEL[kind]?.partnerType
  return (tm?.partners || [])
    .filter((p) => p.ptype === ptype)
    .map((p) => ({ value: p.id, label: `${p.code || ''} ${p.name}`.trim() }))
}

export function itemOptions(tm, onlyEnabled = true) {
  return (tm?.items || [])
    .filter((i) => !onlyEnabled || i.enabled !== false)
    .map((i) => ({
      value: i.id,
      label: `${i.code} ${i.name}${i.spec ? `（${i.spec}）` : ''}`,
    }))
}

export function warehouseOptions(tm) {
  return (tm?.warehouses || []).map((w) => ({ value: w.id, label: `${w.code} ${w.name}` }))
}

export function settlementAccounts(tm) {
  const list = tm?.accounts || []
  const preferred = list.filter((a) => /^(1001|1002|1012)/.test(a.code || ''))
  return (preferred.length ? preferred : list).map((a) => ({ value: a.id, label: `${a.code} ${a.name}` }))
}

/** 各行不含税金额、税额（与后端 _line_net/_line_tax 同口径：分四舍五入） */
export function calcLine(line) {
  const qty = Number(line?.qty) || 0
  const price = Number(line?.unit_price) || 0
  const rate = Number(line?.tax_rate) || 0
  const netCents = Math.round(qty * price * 100)
  const net = netCents / 100
  const tax = Math.round((netCents * rate) / 10000) / 100
  return { net, tax, gross: net + tax }
}

export function sumLines(lines = []) {
  let net = 0
  let tax = 0
  for (const l of lines) {
    const c = calcLine(l)
    net += c.net
    tax += c.tax
  }
  return { net, tax, gross: net + tax }
}

/** 把表单行转换为后端 LineIn */
export function toLinePayload(lines = []) {
  return (lines || []).map((l) => {
    const out = {
      item_id: l.item_id,
      qty: l.qty,
      unit_price: l.unit_price,
      tax_rate: l.tax_rate,
      note: l.note || '',
    }
    if (l.lot_code && String(l.lot_code).trim()) out.lot_code = String(l.lot_code).trim()
    if (l.source_line_id) out.source_line_id = l.source_line_id
    return out
  })
}