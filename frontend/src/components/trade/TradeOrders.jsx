import React, { useContext, useEffect, useMemo, useState } from 'react'
import {
  Alert, App as AntApp, Button, DatePicker, Descriptions, Drawer, Form, Input, Modal,
  Popconfirm, Select, Space, Table, Tag,
} from 'antd'
import { PlusOutlined, ReloadOutlined, SearchOutlined } from '@ant-design/icons'
import dayjs from 'dayjs'
import { api, errMsg, fmt } from '../../api'
import { AppCtx } from '../../context'
import TradeLineEditor, { emptyTradeLine } from './TradeLineEditor'
import { LineItemsSummary, StatusTag, VoucherLink } from './TradeBits'
import { PartnerSelect, WarehouseSelect } from '../MasterSelects'
import {
  KIND_LABEL, STATUS, defaultBusinessDate, money, qtyText, taxRateLabel,
  toLinePayload, warehouseOptions,
} from './shared'
import useSubmitLock from '../../hooks/useSubmitLock'

export default function TradeOrders({ kind, tm, onGoTab, reloadMeta }) {
  const KL = KIND_LABEL[kind]
  const { readOnly, period } = useContext(AppCtx)
  const { message } = AntApp.useApp()
  const [rows, setRows] = useState([])
  const [loading, setLoading] = useState(false)
  const [statusFilter, setStatusFilter] = useState()
  const [qInput, setQInput] = useState('')
  const [q, setQ] = useState('')
  const [formOpen, setFormOpen] = useState(false)
  const [editing, setEditing] = useState(null)
  const [detail, setDetail] = useState(null)
  const [saving, setSaving] = useState(false)
  const [pushOrder, setPushOrder] = useState(null)
  const [pushing, setPushing] = useState(false)
  const [form] = Form.useForm()
  const [pushForm] = Form.useForm()
  const saveLock = useSubmitLock(600)
  const pushLock = useSubmitLock(800)
  const actionLock = useSubmitLock(600)
  const itemsById = useMemo(() => Object.fromEntries((tm?.items || []).map((i) => [i.id, i])), [tm])

  const load = async (nextQ = q, nextStatus = statusFilter) => {
    setLoading(true)
    try {
      const r = await api.tradeOrders({
        kind, status: nextStatus || undefined, q: nextQ || undefined,
      })
      setRows(r.rows || [])
    } catch (e) {
      message.error(errMsg(e))
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => { load('', statusFilter) }, [kind, statusFilter])

  const defaultVdate = () => defaultBusinessDate(period, tm?.periods)

  const openNew = () => {
    reloadMeta?.()
    setEditing(null)
    form.resetFields()
    form.setFieldsValue({
      vdate: defaultVdate(),
      partner_id: undefined,
      note: '',
      lines: [emptyTradeLine({ tax_rate: tm?.default_tax_rate })],
    })
    setFormOpen(true)
  }

  const openEdit = (o) => {
    reloadMeta?.()
    setDetail(null)
    setEditing(o)
    form.resetFields()
    form.setFieldsValue({
      vdate: dayjs(o.vdate),
      partner_id: o.partner_id,
      note: o.note || '',
      lines: (o.lines || []).map((l) => ({
        item_id: l.item_id, qty: l.qty, unit_price: l.unit_price,
        tax_rate: l.tax_rate, lot_code: l.lot_code || '', note: l.note || '',
      })),
    })
    setFormOpen(true)
  }

  const save = () => saveLock(async () => {
    let v
    try {
      v = await form.validateFields()
    } catch {
      return
    }
    const payload = {
      vdate: v.vdate.format('YYYY-MM-DD'),
      partner_id: v.partner_id,
      note: v.note || '',
      lines: toLinePayload(v.lines),
    }
    setSaving(true)
    try {
      if (editing) await api.updateTradeOrder(editing.id, payload)
      else await api.createTradeOrder(kind, payload)
      message.success(editing ? '订单草稿已更新' : `${KL.doc}已创建（草稿）`)
      setFormOpen(false)
      await load()
    } catch (e) {
      message.error(errMsg(e))
    } finally {
      setSaving(false)
    }
  })

  const doSubmit = (o) => actionLock(async () => {
    try {
      const r = await api.submitTradeOrder(o.id)
      message.success(`${r.doc_no} 已提交，可下推${KL.entry}`)
      if (detail?.id === o.id) setDetail(r)
      await load()
    } catch (e) {
      message.error(errMsg(e))
    }
  })

  const doCancel = (o) => actionLock(async () => {
    try {
      const r = await api.cancelTradeOrder(o.id)
      message.success('订单已取消')
      if (detail?.id === o.id) setDetail(r)
      await load()
    } catch (e) {
      message.error(errMsg(e))
    }
  })

  const doDelete = (o) => actionLock(async () => {
    try {
      await api.deleteTradeOrder(o.id)
      message.success('草稿已删除')
      if (detail?.id === o.id) setDetail(null)
      await load()
    } catch (e) {
      message.error(errMsg(e))
    }
  })

  const openPush = (o) => {
    pushForm.resetFields()
    pushForm.setFieldsValue({
      warehouse_id: tm?.warehouses?.[0]?.id,
      vdate: dayjs(defaultVdate()),
      lot_codes: {},
    })
    setPushOrder(o)
  }

  const doPush = () => pushLock(async () => {
    let v
    try {
      v = await pushForm.validateFields()
    } catch {
      return
    }
    const lots = {}
    for (const [k, val] of Object.entries(v.lot_codes || {})) {
      if (String(val || '').trim()) lots[k] = String(val).trim()
    }
    setPushing(true)
    try {
      const r = await api.pushTradeOrder(pushOrder.id, {
        warehouse_id: v.warehouse_id,
        vdate: v.vdate.format('YYYY-MM-DD'),
        lot_codes: lots,
      })
      message.success(`已生成草稿${KL.entry} ${r.doc_no}，请到「${KL.entryShort}」页签提交`)
      setPushOrder(null)
      setDetail(null)
      await load()
      await reloadMeta?.()
      onGoTab?.('entries')
    } catch (e) {
      message.error(errMsg(e))
    } finally {
      setPushing(false)
    }
  })

  const columns = [
    {
      title: '单号', dataIndex: 'doc_no', width: 168,
      render: (v, r) => <a className="mono-num" onClick={() => setDetail(r)}>{v}</a>,
    },
    { title: '日期', dataIndex: 'vdate', width: 98 },
    {
      title: KL.partner, dataIndex: 'partner_name', width: 150, ellipsis: true,
      render: (v) => v || '—',
    },
    {
      title: '明细', ellipsis: true,
      render: (_, r) => <LineItemsSummary lines={r.lines} />,
    },
    {
      title: '价税合计', dataIndex: ['totals', 'gross'], width: 118, align: 'right', className: 'num',
      render: (v) => <span className="mono-num">{money(v)}</span>,
    },
    {
      title: '执行进度', width: 120,
      render: (_, r) => {
        const total = (r.lines || []).reduce((s, l) => s + Number(l.qty || 0), 0)
        const done = (r.lines || []).reduce((s, l) => s + Number(l.done_qty || 0), 0)
        return (
          <span style={{ fontSize: 12, color: done >= total && total > 0 ? 'var(--success)' : 'var(--ink-soft)' }}>
            {qtyText(done)} / {qtyText(total)}
          </span>
        )
      },
    },
    {
      title: '状态', dataIndex: 'status', width: 82,
      render: (v, r) => <StatusTag status={v} label={r.status_label} />,
    },
    { title: '制单人', dataIndex: 'maker', width: 76, render: (v) => v || '—' },
    {
      title: '', width: 196, align: 'right', fixed: 'right',
      render: (_, r) => {
        const canPush = r.status === 'submitted' && (r.lines || []).some((l) => Number(l.remain_qty) > 0)
        return (
          <Space size={8} wrap={false}>
            <a onClick={() => setDetail(r)}>查看</a>
            {!readOnly && r.status === 'draft' ? <a onClick={() => openEdit(r)}>编辑</a> : null}
            {!readOnly && r.status === 'draft' ? (
              <Popconfirm title="提交订单？" description="提交后不可修改，可下推生成入库/发货单。" onConfirm={() => doSubmit(r)}>
                <a>提交</a>
              </Popconfirm>
            ) : null}
            {!readOnly && canPush ? <a style={{ color: 'var(--brand)' }} onClick={() => openPush(r)}>下推{KL.entryShort}</a> : null}
            {!readOnly && (r.status === 'draft' || r.status === 'submitted') ? (
              <Popconfirm title="取消订单？" onConfirm={() => doCancel(r)}>
                <a style={{ color: 'var(--warning)' }}>取消</a>
              </Popconfirm>
            ) : null}
            {!readOnly && r.status === 'draft' ? (
              <Popconfirm title="删除草稿？" onConfirm={() => doDelete(r)}>
                <a style={{ color: 'var(--danger)' }}>删除</a>
              </Popconfirm>
            ) : null}
          </Space>
        )
      },
    },
  ]

  const pushLines = (pushOrder?.lines || []).filter((l) => Number(l.remain_qty) > 0)

  return (
    <div>
      <div className="inv-toolbar">
        <Space wrap size={8}>
          <Input
            size="small"
            allowClear
            prefix={<SearchOutlined style={{ color: 'var(--muted-soft)' }} />}
            placeholder="订单号 / 备注"
            style={{ width: 190 }}
            value={qInput}
            onChange={(e) => setQInput(e.target.value)}
            onPressEnter={() => { setQ(qInput); load(qInput, statusFilter) }}
          />
          <Button size="small" onClick={() => { setQ(qInput); load(qInput, statusFilter) }}>查询</Button>
          <Select
            size="small" allowClear placeholder="全部状态" style={{ width: 112 }}
            value={statusFilter}
            onChange={setStatusFilter}
            options={Object.entries(STATUS).map(([value, x]) => ({ value, label: x.label }))}
          />
          <Button size="small" icon={<ReloadOutlined />} aria-label="刷新购销订单" onClick={() => load()} />
        </Space>
        <Space>
          {!tm?.partners?.some((p) => p.ptype === KL.partnerType) ? (
            <span style={{ fontSize: 12, color: 'var(--warning)' }}>
              暂无{KL.partner}：打开单据后可在{KL.partner}下拉底部直接「新增{KL.partner}」
            </span>
          ) : null}
          {!readOnly ? (
            <Button
              size="small" type="primary" icon={<PlusOutlined />} onClick={openNew}
            >
              新建{KL.doc}
            </Button>
          ) : null}
        </Space>
      </div>

      <Table
        rowKey="id" size="small" loading={loading} columns={columns} dataSource={rows}
        scroll={{ x: 1120 }}
        pagination={{ pageSize: 12, size: 'small', showTotal: (t) => `共 ${t} 张${KL.doc}` }}
      />

      {/* 新建 / 编辑 */}
      <Drawer
        title={editing ? `编辑草稿 · ${editing.doc_no}` : `新建${KL.doc}`}
        open={formOpen} onClose={() => setFormOpen(false)} width={1120}
        extra={<Button type="primary" size="small" loading={saving} onClick={save}>保存草稿</Button>}
      >
        <Alert
          type="info" showIcon style={{ marginBottom: 12 }}
          message={`${KL.doc}只约定数量与价格，不产生库存流水和凭证；提交后可下推生成${KL.entry}。`}
        />
        <Form form={form} layout="vertical" size="small">
          <Space.Compact style={{ width: '100%' }}>
            <Form.Item name="vdate" label="订单日期" rules={[{ required: true, message: '请选择日期' }]} style={{ width: '22%' }}>
              <DatePicker style={{ width: '100%' }} format="YYYY-MM-DD" />
            </Form.Item>
            <Form.Item name="partner_id" label={KL.partner} rules={[{ required: true, message: `请选择${KL.partner}` }]} style={{ width: '42%' }}>
              <PartnerSelect kind={kind} tm={tm} onCreated={() => reloadMeta?.()} />
            </Form.Item>
            <Form.Item name="note" label="备注" style={{ width: '36%' }}>
              <Input placeholder="选填，如合同号 / 交货要求" />
            </Form.Item>
          </Space.Compact>
          <div className="inv-section-title">明细行</div>
          <TradeLineEditor form={form} tm={tm} onRefresh={reloadMeta} />
        </Form>
      </Drawer>

      {/* 详情 */}
      <Drawer
        title={detail ? `${KL.doc} · ${detail.doc_no}` : KL.doc}
        open={!!detail} onClose={() => setDetail(null)} width={920}
        extra={detail ? (
          <Space>
            {!readOnly && detail.status === 'draft' ? <Button size="small" onClick={() => openEdit(detail)}>编辑</Button> : null}
            {!readOnly && detail.status === 'draft' ? (
              <Popconfirm title="提交订单？" onConfirm={() => doSubmit(detail)}>
                <Button size="small" type="primary">提交</Button>
              </Popconfirm>
            ) : null}
            {!readOnly && detail.status === 'submitted' && (detail.lines || []).some((l) => Number(l.remain_qty) > 0) ? (
              <Button size="small" type="primary" onClick={() => openPush(detail)}>下推{KL.entry}</Button>
            ) : null}
            {!readOnly && (detail.status === 'draft' || detail.status === 'submitted') ? (
              <Popconfirm title="取消订单？" onConfirm={() => doCancel(detail)}>
                <Button size="small" danger>取消订单</Button>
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
              { key: 'date', label: '订单日期', children: detail.vdate },
              { key: 'partner', label: KL.partner, children: detail.partner_name || '—' },
              { key: 'maker', label: '制单人', children: detail.maker || '—' },
              { key: 'gross', label: '价税合计', children: <b className="mono-num">¥ {money(detail.totals?.gross)}</b> },
              { key: 'note', label: '备注', span: 2, children: detail.note || '—' },
            ]} />
            <div className="inv-section-title" style={{ marginTop: 16 }}>明细行</div>
            <Table
              rowKey="id" size="small" pagination={false} dataSource={detail.lines || []}
              scroll={{ x: 780 }}
              columns={[
                { title: '行', dataIndex: 'line_no', width: 42 },
                {
                  title: '存货', width: 190, render: (_, l) => (
                    <span><span className="mono-num">{l.item_code}</span> {l.item_name}</span>
                  ),
                },
                { title: '数量', dataIndex: 'qty', width: 86, align: 'right', render: (v, l) => <span className="mono-num">{qtyText(v)} {l.uom}</span> },
                { title: '已下推', dataIndex: 'done_qty', width: 76, align: 'right', render: (v) => <span className="mono-num">{qtyText(v)}</span> },
                { title: '待下推', dataIndex: 'remain_qty', width: 76, align: 'right', render: (v) => <span className="mono-num" style={{ color: Number(v) > 0 ? 'var(--warning)' : 'var(--muted-soft)' }}>{qtyText(v)}</span> },
                { title: '不含税单价', dataIndex: 'unit_price', width: 96, align: 'right', render: (v) => <span className="mono-num">{money(v)}</span> },
                { title: '税率', dataIndex: 'tax_rate', width: 62, render: (v) => taxRateLabel(tm, v) },
                { title: '金额', dataIndex: 'amount', width: 100, align: 'right', render: (v) => <span className="mono-num">{money(v)}</span> },
                { title: '税额', dataIndex: 'tax_amount', width: 88, align: 'right', render: (v) => <span className="mono-num">{money(v)}</span> },
                { title: '价税合计', dataIndex: 'gross_amount', width: 104, align: 'right', render: (v) => <span className="mono-num">{money(v)}</span> },
                { title: '备注', dataIndex: 'note', ellipsis: true, render: (v) => v || '—' },
              ]}
              summary={() => (
                <Table.Summary.Row>
                  <Table.Summary.Cell index={0} colSpan={7}><b>合计</b></Table.Summary.Cell>
                  <Table.Summary.Cell index={7} align="right"><b className="mono-num">{money(detail.totals?.net)}</b></Table.Summary.Cell>
                  <Table.Summary.Cell index={8} align="right"><b className="mono-num">{money(detail.totals?.tax)}</b></Table.Summary.Cell>
                  <Table.Summary.Cell index={9} align="right"><b className="mono-num">{money(detail.totals?.gross)}</b></Table.Summary.Cell>
                  <Table.Summary.Cell index={10} />
                </Table.Summary.Row>
              )}
            />
          </>
        ) : null}
      </Drawer>

      {/* 下推弹窗 */}
      <Modal
        title={pushOrder ? `下推生成${KL.entry} · 来源订单 ${pushOrder.doc_no}` : ''}
        open={!!pushOrder} onCancel={() => setPushOrder(null)} onOk={doPush}
        okText={`生成${KL.entry}草稿`} confirmLoading={pushing} width={620} destroyOnClose
      >
        {pushOrder ? (
          <Form form={pushForm} layout="vertical" size="small">
            <Alert
              type="info" showIcon style={{ marginBottom: 12 }}
              message={`将按订单未下推数量生成${KL.entry}草稿，草稿保存后可修改数量，提交后才写入库存与凭证。`}
            />
            <Space.Compact style={{ width: '100%' }}>
              <Form.Item name="warehouse_id" label={kind === 'purchase' ? '入库仓库' : '发货仓库'} rules={[{ required: true, message: '请选择仓库' }]} style={{ width: '60%' }}>
                <WarehouseSelect
                  options={warehouseOptions(tm)} defaultKind="normal" fixedKind
                  onCreated={() => reloadMeta?.()} placeholder="选择仓库"
                />
              </Form.Item>
              <Form.Item name="vdate" label="业务日期" rules={[{ required: true, message: '请选择日期' }]} style={{ width: '40%' }}>
                <DatePicker style={{ width: '100%' }} format="YYYY-MM-DD" />
              </Form.Item>
            </Space.Compact>
            <div className="inv-section-title">下推明细</div>
            <Table
              rowKey="id" size="small" pagination={false} dataSource={pushLines}
              columns={[
                { title: '存货', render: (_, l) => `${l.item_code} ${l.item_name}` },
                { title: '待下推数量', dataIndex: 'remain_qty', width: 110, align: 'right', render: (v, l) => <span className="mono-num">{qtyText(v)} {l.uom}</span> },
                {
                  title: '批次号', width: 150,
                  render: (_, l) => (
                    itemsById[l.item_id]?.valuation_method === 'specific' ? (
                      <Form.Item
                        name={['lot_codes', String(l.id)]}
                        style={{ marginBottom: 0 }}
                        rules={[{ required: true, message: '必填批次号' }]}
                      >
                        <Input size="small" placeholder="批次号" />
                      </Form.Item>
                    ) : <span style={{ color: 'var(--muted-soft)' }}>—</span>
                  ),
                },
              ]}
            />
          </Form>
        ) : null}
      </Modal>
    </div>
  )
}