import React from 'react'
import { Tag } from 'antd'
import { useNavigate } from 'react-router-dom'
import { PAY_STATUS, STATUS, VOUCHER_STATUS_LABEL } from './shared'

export function VoucherLink({ id, no, status }) {
  const nav = useNavigate()
  if (!no) return <span style={{ color: 'var(--muted-soft)' }}>—</span>
  return (
    <div>
      <a className="mono-num" onClick={(e) => { e.stopPropagation(); if (id) nav(`/vouchers/${id}`) }}>{no}</a>
      <div style={{ fontSize: 11, color: 'var(--muted-soft)' }}>{VOUCHER_STATUS_LABEL[status] || status || ''}</div>
    </div>
  )
}

export function StatusTag({ status, label }) {
  const cfg = STATUS[status] || { color: 'default', label: status }
  return <Tag color={cfg.color}>{label || cfg.label}</Tag>
}

export function PayStatusTag({ status, label }) {
  if (!status) return <span style={{ color: 'var(--muted-soft)' }}>—</span>
  const cfg = PAY_STATUS[status] || { color: 'default', label: status }
  return <Tag color={cfg.color}>{label || cfg.label}</Tag>
}

export function LineItemsSummary({ lines = [] }) {
  if (!lines.length) return <span style={{ color: 'var(--muted-soft)' }}>—</span>
  return (
    <span style={{ color: 'var(--ink-soft)', fontSize: 12 }}>
      {lines.map((l) => `${l.item_name || l.item_code || '存货'} ×${Number(l.qty) || 0}`).join('；')}
    </span>
  )
}