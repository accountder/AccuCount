import React, { useContext, useEffect, useState } from 'react'
import {
  App as AntApp, Button, Descriptions, Drawer, Input, Popconfirm, Select, Space, Table, Tag,
} from 'antd'
import { ReloadOutlined, SearchOutlined } from '@ant-design/icons'
import dayjs from 'dayjs'
import { api, errMsg } from '../../api'
import { AppCtx } from '../../context'
import useSubmitLock from '../../hooks/useSubmitLock'
import MfgIssueModal from './MfgIssueModal'
import { StatusTag, VoucherLink } from '../trade/TradeBits'
import { money, qtyText } from '../trade/shared'

const STATUS_OPTIONS = [
  { value: 'draft', label: '草稿' },
  { value: 'submitted', label: '已提交' },
  { value: 'cancelled', label: '已取消' },
]

export default function MfgEntries({ purpose, mm, businessDate, reloadKey, onChanged }) {
  const { readOnly } = useContext(AppCtx)
  const { message } = AntApp.useApp()
  const actionLock = useSubmitLock(600)
  const isIssue = purpose === 'material_issue'
  const label = isIssue ? '生产领料单' : '完工入库单'
  const [rows, setRows] = useState([])
  const [loading, setLoading] = useState(false)
  const [status, setStatus] = useState(undefined)
  const [qInput, setQInput] = useState('')
  const [q, setQ] = useState('')
  const [detail, setDetail] = useState(null)
  const [editing, setEditing] = useState(null)
  const [saving, setSaving] = useState(false)

  const load = async (nextQ = q, nextStatus = status) => {
    setLoading(true)
    try {
      const r = await api.manufacturingEntries({
        purpose,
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

  useEffect(() => { load(q, status) }, [purpose, reloadKey])
  useEffect(() => { load(q, status) }, [status])

  const doSubmit = (e) => actionLock(async () => {
    try {
      const r = await api.submitManufacturingEntry(e.id)
      message.success(`领料单已提交，生成凭证 ${r.voucher_no || ''}`)
      await load()
      if (detail?.id === e.id) setDetail(r)
      onChanged?.()
    } catch (err) {
      message.error(errMsg(err))
    }
  })

  const doCancel = (e) => actionLock(async () => {
    try {
      const r = await api.cancelManufacturingEntry(e.id)
      message.success(isIssue ? '领料单已取消，原料已退回并作废凭证' : '完工入库已取消，产成品退回并恢复在产成本')
      await load()
      if (detail?.id === e.id) setDetail(r)
      onChanged?.()
    } catch (err) {
      message.error(errMsg(err))
    }
  })

  const doDelete = (e) => actionLock(async () => {
    try {
      await api.deleteManufacturingEntry(e.id)
      message.success('草稿已删除')
      if (detail?.id === e.id) setDetail(null)
      await load()
      onChanged?.()
    } catch (err) {
      message.error(errMsg(err))
    }
  })

  const saveEdit = (payload, submitNow) => actionLock(async () => {
    if (!editing) return
    setSaving(true)
    try {
      let r = await api.updateManufacturingEntry(editing.id, payload)
      if (submitNow) r = await api.submitManufacturingEntry(editing.id)
      message.success(submitNow ? `领料单已保存并提交，生成凭证 ${r.voucher_no || ''}` : '领料草稿已更新')
      setEditing(null)
      await load()
      if (detail?.id === editing.id) setDetail(r)
      onChanged?.()
    } catch (err) {
      message.error(errMsg(err))
    } finally {
      setSaving(false)
    }
  })

  const lineAmount = (e) => {
    const t = e.totals || {}
    return isIssue ? t.material_cost : t.transfer_cost
  }

  const lineSummary = (e) => (
    <span className="mfg-lines-text">
      {(e.lines || []).map((l) => (
        <span key={l.id} className="mfg-line-chip">
          <span className="mono-num">{l.item_code}</span> {l.item_name} ×{qtyText(l.qty)}{l.uom}
          {l.lot_code ? <em> 批次 {l.lot_code}</em> : null}
          {isIssue ? null : <em> 入库</em>}
        </span>
      ))}
    </span>
  )

  const columns = [
    {
      title: '单号', dataIndex: 'doc_no', width: 142,
      render: (v, r) => <a className="mono-num" onClick={() => setDetail(r)}>{v}</a>,
    },
    { title: '日期', dataIndex: 'vdate', width: 100, render: (v) => <span style={{ whiteSpace: 'nowrap' }}>{v}</span> },
    {
      title: '生产工单', width: 168,
      render: (_, r) => (
        <div>
          <span className="mono-num">{r.work_order_doc_no || '—'}</span>
          <div style={{ fontSize: 11, color: 'var(--muted-soft)' }}>{r.product_name || ''}</div>
        </div>
      ),
    },
    { title: isIssue ? '领用原料' : '入库成品', ellipsis: true, render: (_, r) => lineSummary(r) },
    {
      title: isIssue ? '领料成本' : '结转成本', width: 112, align: 'right',
      render: (_, r) => <b className="mono-num">{money(lineAmount(r))}</b>,
    },
    { title: '状态', dataIndex: 'status', width: 78, render: (v, r) => <StatusTag status={v} label={r.status_label} /> },
    { title: '凭证', width: 94, render: (_, r) => <VoucherLink id={r.voucher_id} no={r.voucher_no} status={r.voucher_status} /> },
    {
      title: '', width: 150, align: 'right', fixed: 'right',
      render: (_, r) => (
        <Space size={8}>
          <a onClick={() => setDetail(r)}>查看</a>
          {!readOnly && isIssue && r.status === 'draft' ? <a onClick={() => setEditing(r)}>编辑</a> : null}
          {!readOnly && isIssue && r.status === 'draft' ? (
            <Popconfirm title="提交生产领料单？" description="将按原料仓计价方法结转领料成本并生成凭证。" onConfirm={() => doSubmit(r)}>
              <a>提交</a>
            </Popconfirm>
          ) : null}
          {!readOnly && r.status === 'submitted' ? (
            <Popconfirm
              title={`取消${label}？`}
              description={isIssue ? '将退回原料库存并作废领料凭证。' : '将退回产成品并恢复在产成本。'}
              onConfirm={() => doCancel(r)}
            >
              <a style={{ color: 'var(--warning)' }}>取消</a>
            </Popconfirm>
          ) : null}
          {!readOnly && isIssue && r.status === 'draft' ? (
            <Popconfirm title="删除草稿？" onConfirm={() => doDelete(r)}>
              <a style={{ color: 'var(--danger)' }}>删除</a>
            </Popconfirm>
          ) : null}
        </Space>
      ),
    },
  ]

  const detailHasLot = (detail?.lines || []).some((l) => l.lot_code)
  const detailLines = detail?.lines || []

  return (
    <div>
      <div className="inv-toolbar">
        <Space wrap size={8}>
          <Input
            size="small" allowClear prefix={<SearchOutlined style={{ color: 'var(--muted-soft)' }} />}
            placeholder="单据号" style={{ width: 170 }}
            value={qInput} onChange={(e) => setQInput(e.target.value)}
            onPressEnter={() => { setQ(qInput); load(qInput, status) }}
          />
          <Button size="small" onClick={() => { setQ(qInput); load(qInput, status) }}>查询</Button>
          <Select
            size="small" allowClear placeholder="全部状态" style={{ width: 112 }}
            value={status} onChange={setStatus} options={STATUS_OPTIONS}
          />
          <Button size="small" icon={<ReloadOutlined />} aria-label="刷新生产单据" onClick={() => load()} />
        </Space>
        <Space>
          <span className="mfg-toolbar-hint">
            {isIssue
              ? '领料单由生产工单「领料」操作生成，草稿可在此编辑、提交或删除'
              : '完工入库单由生产工单「完工入库」操作生成，创建即提交，可在此查看或取消'}
          </span>
        </Space>
      </div>

      <Table
        rowKey="id" size="small" loading={loading} columns={columns} dataSource={rows}
        scroll={{ x: 1100 }}
        pagination={{ pageSize: 12, size: 'small', showTotal: (t) => `共 ${t} 张` }}
        locale={{ emptyText: isIssue ? '暂无生产领料单，请到「生产工单」中对生产中工单执行领料' : '暂无完工入库单，请到「生产工单」中办理完工入库' }}
      />

      <Drawer
        title={detail ? `${label} · ${detail.doc_no}` : label}
        open={!!detail} onClose={() => setDetail(null)} width={900}
        extra={detail ? (
          <Space>
            {!readOnly && isIssue && detail.status === 'draft' ? (
              <Button size="small" onClick={() => setEditing(detail)}>编辑</Button>
            ) : null}
            {!readOnly && isIssue && detail.status === 'draft' ? (
              <Popconfirm title="提交生产领料单？" onConfirm={() => doSubmit(detail)}>
                <Button size="small" type="primary">提交</Button>
              </Popconfirm>
            ) : null}
            {!readOnly && detail.status === 'submitted' ? (
              <Popconfirm
                title={`取消${label}？`}
                description={isIssue ? '将退回原料并作废凭证。' : '将退回产成品并恢复在产成本。'}
                onConfirm={() => doCancel(detail)}
              >
                <Button size="small" danger>取消</Button>
              </Popconfirm>
            ) : null}
          </Space>
        ) : null}
      >
        {detail ? (
          <>
            <Descriptions size="small" column={2} bordered items={[
              { key: 'no', label: '单号', children: <span className="mono-num">{detail.doc_no}</span> },
              { key: 'status', label: '状态', children: <StatusTag status={detail.status} label={detail.status_label} /> },
              { key: 'date', label: '日期', children: detail.vdate },
              {
                key: 'wo', label: '生产工单',
                children: <span><span className="mono-num">{detail.work_order_doc_no || '—'}</span>{detail.product_name ? ` · ${detail.product_name}` : ''}</span>,
              },
              { key: 'from', label: '调出仓', children: detail.from_warehouse_name || '—' },
              { key: 'to', label: '调入仓', children: detail.to_warehouse_name || '—' },
              { key: 'voucher', label: '凭证', children: <VoucherLink id={detail.voucher_id} no={detail.voucher_no} status={detail.voucher_status} /> },
              { key: 'maker', label: '制单人', children: detail.maker || '—' },
              {
                key: 'amount', label: isIssue ? '领料成本' : '结转成本',
                children: <b className="mono-num">¥ {money(lineAmount(detail))}</b>,
              },
              { key: 'note', label: '备注', span: 2, children: detail.note || '—' },
            ]} />
            <div className="inv-section-title" style={{ marginTop: 16 }}>{isIssue ? '领料明细' : '入库明细'}</div>
            <Table
              rowKey="id" size="small" pagination={false} dataSource={detailLines}
              scroll={{ x: 720 }}
              columns={[
                { title: '行', dataIndex: 'line_no', width: 42 },
                {
                  title: '方向', dataIndex: 'direction', width: 64,
                  render: (v) => <Tag color={v === 'in' ? 'green' : 'orange'}>{v === 'in' ? '入' : '出'}</Tag>,
                },
                {
                  title: '存货', width: 200,
                  render: (_, l) => <span><span className="mono-num">{l.item_code}</span> {l.item_name}</span>,
                },
                ...(detailHasLot ? [{ title: '批次号', dataIndex: 'lot_code', width: 100, render: (v) => <span className="mono-num">{v || '—'}</span> }] : []),
                { title: '数量', dataIndex: 'qty', width: 100, align: 'right', render: (v, l) => <span className="mono-num">{qtyText(v)} {l.uom}</span> },
                { title: '成本金额', dataIndex: 'cost_amount', width: 110, align: 'right', render: (v) => <span className="mono-num">{money(v)}</span> },
                { title: '备注', dataIndex: 'note', ellipsis: true, render: (v) => v || '—' },
              ]}
              summary={() => (
                <Table.Summary.Row>
                  <Table.Summary.Cell index={0} colSpan={detailHasLot ? 5 : 4}><b>合计</b></Table.Summary.Cell>
                  <Table.Summary.Cell index={1} align="right">
                    <b className="mono-num">{money(detail.totals?.cost_amount)}</b>
                  </Table.Summary.Cell>
                  <Table.Summary.Cell index={2} />
                </Table.Summary.Row>
              )}
            />
            {detail.status === 'submitted' ? (
              <div className="inv-lines-note" style={{ marginTop: 10 }}>
                {isIssue
                  ? `提交时已将原料从「${detail.from_warehouse_name || '原料仓'}」转入「${detail.to_warehouse_name || '在制品仓'}」，并按计价方法结转成本生成凭证 ${detail.voucher_no || ''}。请到凭证页审核入账。`
                  : `完工入库将产成品转入「${detail.to_warehouse_name || '成品仓'}」，按数量比例结转累计成本并生成凭证 ${detail.voucher_no || ''}。请到凭证页审核入账。`}
              </div>
            ) : null}
            {detail.status === 'cancelled' ? (
              <div className="inv-lines-note" style={{ marginTop: 10 }}>
                单据已取消，库存流水与凭证已回退；记录保留用于审计追溯。
              </div>
            ) : null}
          </>
        ) : null}
      </Drawer>

      <MfgIssueModal
        open={!!editing}
        title={editing ? `编辑领料草稿 · ${editing.doc_no}` : '编辑领料草稿'}
        items={mm?.items}
        defaultVdate={editing?.vdate ? dayjs(editing.vdate) : businessDate}
        defaultLines={editing?.lines || []}
        saving={saving}
        onCancel={() => setEditing(null)}
        onSave={saveEdit}
      />
    </div>
  )
}