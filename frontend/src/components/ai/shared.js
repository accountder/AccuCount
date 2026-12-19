export const ENTRY_COLOR = {
  unbooked: 'default',
  draft_ready: 'gold',
  voucher_draft: 'blue',
  booked: 'green',
}

export const INTAKE_COLOR = {
  queued: 'default',
  processing: 'processing',
  done: 'green',
  partial: 'orange',
  failed: 'red',
}

export const ITEM_COLOR = {
  pending: 'default',
  imported: 'green',
  duplicate: 'blue',
  needs_review: 'gold',
  failed: 'red',
}

export const DRAFT_COLOR = {
  pending: 'gold',
  confirmed: 'green',
  cancelled: 'default',
}

export const INVOICE_STATUS_COLOR = {
  normal: 'green',
  red: 'red',
  void: 'default',
}

export const DIRECTION_COLOR = {
  input: 'blue',
  output: 'purple',
}

export const CATEGORY_COLOR = {
  expense: 'cyan',
  inventory_purchase: 'geekblue',
  inventory_sales: 'purple',
  fixed_asset: 'orange',
  other: 'default',
}

export const rateText = (rate) => {
  const n = Number(rate) || 0
  if (!n) return '0%'
  return `${(n / 100).toFixed(2).replace(/\.?0+$/, '')}%`
}

export const fileSizeText = (bytes) => {
  const n = Number(bytes) || 0
  if (n < 1024) return `${n} B`
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`
  return `${(n / 1024 / 1024).toFixed(2)} MB`
}

export const shortTime = (s) => (s ? String(s).replace('T', ' ').slice(0, 16) : '—')

export const humanSummary = (row) => {
  if (row?.subject) return row.subject
  if (row?.text) return row.text.length > 60 ? `${row.text.slice(0, 60)}…` : row.text
  const names = (row?.items || []).map((x) => x.filename || '文字内容')
  if (names.length) return names.join('、')
  return '—'
}