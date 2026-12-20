import React, { useContext, useEffect, useMemo, useState } from 'react'
import {
  App as AntApp, Button, Input, Popconfirm, Select, Space, Table, Tag,
} from 'antd'
import { PlusOutlined, ReloadOutlined, SearchOutlined } from '@ant-design/icons'
import dayjs from 'dayjs'
import { api, errMsg } from '../../api'
import { AppCtx } from '../../context'
import useSubmitLock from '../../hooks/useSubmitLock'
import MfgCostModal from './MfgCostModal'
import { COST_TYPE } from './shared'
import { StatusTag, VoucherLink } from '../trade/TradeBits'
import { money } from '../trade/shared'

const STATUS_OPTIONS = [
  { value: 'draft', label: '草稿' },
  { value: 'submitted', label: '已提交' },
  { value: 'cancelled', label: '已取消' },
]

export default function MfgCosts({ mm, businessDate, reloadKey, onChanged }) {
  const { readOnly } = useContext(AppCtx)
  const { message } = AntApp.useApp()
  const actionLock = useSubmitLock(600)
  const [rows, setRows] = useState([])
  const [loading, setLoading] = useState(false)
  const [status, setStatus] = useState(undefined)
  const [qInput, setQInput] = useState('')
  const [q, setQ] = useState('')
  const [modalOpen, setModalOpen] = useState(false)
  const [editing, setEditing] = useState(null)
  const [orderOptions, setOrderOptions] = useState([])
  const [saving, setSaving] = useState(false)

  const load = async (nextQ = q, nextStatus = status) => {
    setLoading(true)
    try {
      const r = await api.manufacturingCosts({
        status: nextStatus || undefined,
        q: nextQ || undefined,
      })
      setRows(r.rows || [])
    } catch (e) {
      message.error(errMsg(e))
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => { load(q, status) }, [reloadKey])
  useEffect(() => { load(q, status) }, [status])

  const openNew = async () => {
    try {
      const r = await api.manufacturingOrders({ status: 'in_progress' })
      const opts = (r.rows || []).map((o) => ({
        value: o.id,
        label: `${o.doc_no} · ${o.item_code} ${o.item_name}（计划 ${o.qty} ${o.uom}）`,
      }))
      setOrderOptions(opts)
      if (!opts.length) {
        message.info('当前没有「生产中」的工单，请先下达生产工单')
        return
      }
      setEditing(null)
      setModalOpen(true)
    } catch (e) {
      message.error(errMsg(e))
    }
  }

  const openEdit = (row) => {
    setEditing(row)
    setModalOpen(true)
  }

  const save = (payload, submitNow) => actionLock(async () => {
    setSaving(true)
    try {
      let r
      if (editing) {
        const { work_order_id, ...rest } = payload
        r = await api.updateManufacturingCost(editing.id, rest)
        if (submitNow) r = await api.submitManufacturingCost(editing.id)
        message.success(submitNow ? `费用归集单 ${r.doc_no} 已保存并提交入账` : '费用归集草稿已更新')
      } else {
        r = await api.createManufacturingCost(payload)
        if (submitNow) r = await api.submitManufacturingCost(r.id)
        message.success(submitNow ? `费用归集单 ${r.doc_no} 已提交并入账` : `费用归集草稿 ${r.doc_no} 已保存`)
      }
      setModalOpen(false)
      await load()
      onChanged?.()
    } catch (e) {
      message.error(errMsg(e))
    } finally {
      setSaving(false)
    }
  })

  const doSubmit = (row) => actionLock(async () => {
    try {
      const r = await api.submitManufacturingCost(row.id)
      message.success(`费用归集单已提交，生成凭证 ${r.voucher_no || ''}`)
      await load()
      onChanged?.()
    } catch (e) {
      message.error(errMsg(e))
    }
  })

  const doCancel = (row) => actionLock(async () => {
    try {
      await api.cancelManufacturingCost(row.id)
      message.success('费用归集单已取消，凭证已作废并从工单成本中剔除')
      await load()
      onChanged?.()
    } catch (e) {
      message.error(errMsg(e))
    }
  })

  const doDelete = (row) => actionLock(async () => {
    try {
      await api.deleteManufacturingCost(row.id)
      message.success('草稿已删除')
      await load()
      onChanged?.()
    } catch (e) {
      message.error(errMsg(e))
    }
  })

  const fixedOrder = useMemo(() => (editing ? {
    id: editing.work_order_id,
    doc_no: editing.work_order_doc_no,
    product_name: editing.product_name,
  } : null), [editing])

  const initial = useMemo(() => (editing ? {
    work_order_id: editing.work_order_id,
    vdate: editing.vdate,
    cost_type: editing.cost_type,
    amount: editing.amount,
    credit_account_id: editing.credit_account_id,
    note: editing.note || '',
  } : null), [editing])

  const columns = [
    { title: '归集单号', dataIndex: 'doc_no', width: 142, render: (v) => <span className="mono-num">{v}</span> },
    { title: '日期', dataIndex: 'vdate', width: 100, render: (v) => <span style={{ whiteSpace: 'nowrap' }}>{v}</span> },
    {
      title: '生产工单 / 产品', width: 190,
      render: (_, r) => (
        <div>
          <span className="mono-num">{r.work_order_doc_no || '—'}</span>
          <div style={{ fontSize: 11, color: 'var(--muted-soft)' }}>{r.product_name || ''}</div>
        </div>
      ),
    },
    {
      title: '费用类型', dataIndex: 'cost_type', width: 98,
      render: (v, r) => {
        const c = COST_TYPE[v] || { color: 'default', label: v }
        return <Tag color={c.color}>{r.cost_type_label || c.label}</Tag>
      },
    },
    {
      title: '归集金额', dataIndex: 'amount', width: 116, align: 'right',
      render: (v) => <b className="mono-num">{money(v)}</b>,
    },
    { title: '贷方科目（来源）', dataIndex: 'credit_account_name', width: 160, ellipsis: true, render: (v) => v || '—' },
    { title: '状态', dataIndex: 'status', width: 78, render: (v, r) => <StatusTag status={v} label={r.status_label} /> },
    { title: '凭证', width: 94, render: (_, r) => <VoucherLink id={r.voucher_id} no={r.voucher_no} status={r.voucher_status} /> },
    { title: '备注', dataIndex: 'note', width: 150, ellipsis: true, render: (v) => v || '—' },
    {
      title: '', width: 132, align: 'right', fixed: 'right',
      render: (_, r) => (
        <Space size={8}>
          {!readOnly && r.status === 'draft' ? <a onClick={() => openEdit(r)}>编辑</a> : null}
          {!readOnly && r.status === 'draft' ? (
            <Popconfirm title="提交费用归集单？" description="将生成凭证：借 4001.01 基本生产成本 / 贷 所选科目。" onConfirm={() => doSubmit(r)}>
              <a>提交</a>
            </Popconfirm>
          ) : null}
          {!readOnly && r.status === 'submitted' ? (
            <Popconfirm title="取消费用归集单？" description="将作废凭证并从工单在产成本中剔除。" onConfirm={() => doCancel(r)}>
              <a style={{ color: 'var(--warning)' }}>取消</a>
            </Popconfirm>
          ) : null}
          {!readOnly && r.status === 'draft' ? (
            <Popconfirm title="删除草稿？" onConfirm={() => doDelete(r)}>
              <a style={{ color: 'var(--danger)' }}>删除</a>
            </Popconfirm>
          ) : null}
        </Space>
      ),
    },
  ]

  return (
    <div>
      <div className="inv-toolbar">
        <Space wrap size={8}>
          <Input
            size="small" allowClear prefix={<SearchOutlined style={{ color: 'var(--muted-soft)' }} />}
            placeholder="归集单号 / 备注" style={{ width: 180 }}
            value={qInput} onChange={(e) => setQInput(e.target.value)}
            onPressEnter={() => { setQ(qInput); load(qInput, status) }}
          />
          <Button size="small" onClick={() => { setQ(qInput); load(qInput, status) }}>查询</Button>
          <Select
            size="small" allowClear placeholder="全部状态" style={{ width: 112 }}
            value={status} onChange={setStatus} options={STATUS_OPTIONS}
          />
          <Button size="small" icon={<ReloadOutlined />} aria-label="刷新成本归集" onClick={() => load()} />
        </Space>
        <Space>
          {!readOnly ? (
            <Button size="small" type="primary" icon={<PlusOutlined />} onClick={openNew}>
              新增费用归集
            </Button>
          ) : null}
        </Space>
      </div>

      <Table
        rowKey="id" size="small" loading={loading} columns={columns} dataSource={rows}
        scroll={{ x: 1260 }}
        pagination={{ pageSize: 12, size: 'small', showTotal: (t) => `共 ${t} 张费用归集单` }}
        locale={{ emptyText: '暂无费用归集单，点击右上角「新增费用归集」将人工 / 制造费用计入生产工单' }}
      />

      <MfgCostModal
        open={modalOpen}
        title={editing ? `编辑费用归集草稿 · ${editing.doc_no}` : '新增费用归集'}
        fixedOrder={fixedOrder}
        orderOptions={orderOptions}
        defaultVdate={businessDate ? dayjs(businessDate) : dayjs()}
        initial={initial}
        accounts={mm?.accounts}
        defaultLaborId={mm?.default_labor_credit_id}
        defaultOverheadId={mm?.default_overhead_credit_id}
        saving={saving}
        onCancel={() => setModalOpen(false)}
        onSave={save}
      />

      <div className="inv-lines-note" style={{ marginTop: 12 }}>
        费用归集贷方科目可按实际来源选择（如应付职工薪酬、累计折旧、银行存款等），借方统一计入 <b>4001.01 基本生产成本</b>；
        与生产领料（直接材料）共同构成工单累计生产成本，完工入库时按数量比例结转至库存商品。
      </div>
    </div>
  )
}