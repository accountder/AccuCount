import React, { useContext, useEffect, useMemo, useState } from 'react'
import {
  Alert, App as AntApp, Button, DatePicker, Descriptions, Drawer, Form, Input,
  Popconfirm, Select, Space, Table,
} from 'antd'
import { PlusOutlined, ReloadOutlined, SearchOutlined } from '@ant-design/icons'
import dayjs from 'dayjs'
import { api, errMsg, fmt } from '../../api'
import { AppCtx } from '../../context'
import TradeLineEditor, { emptyTradeLine } from './TradeLineEditor'
import { LineItemsSummary, StatusTag, VoucherLink } from './TradeBits'
import { PartnerSelect, WarehouseSelect } from '../MasterSelects'
import {
  KIND_LABEL, STATUS, defaultBusinessDate, money, qtyText, taxRateLabel, toLinePayload,
  warehouseOptions,
} from './shared'
import useSubmitLock from '../../hooks/useSubmitLock'

export default function TradeEntries({ kind, tm, onGoTab, reloadMeta }) {
  const KL = KIND_LABEL[kind]
  const purpose = kind === 'purchase' ? 'purchase_in' : 'sales_out'
  const { readOnly, period } = useContext(AppCtx)
  const { message } = AntApp.useApp()
  const [rows, setRows] = useState([])
  const [loading, setLoading] = useState(false)
  const [filters, setFilters] = useState({ status: undefined, period: undefined })
  const [qInput, setQInput] = useState('')
  const [q, setQ] = useState('')
  const [formOpen, setFormOpen] = useState(false)
  const [editing, setEditing] = useState(null)
  const [detail, setDetail] = useState(null)
  const [saving, setSaving] = useState(false)
  const [form] = Form.useForm()
  const saveLock = useSubmitLock(600)
  const actionLock = useSubmitLock(600)

  const load = async (nextQ = q, nextFilters = filters) => {
    setLoading(true)
    try {
      const r = await api.tradeEntries({
        purpose,
        status: nextFilters.status || undefined,
        period: nextFilters.period || undefined,
        q: nextQ || undefined,
      })
      setRows(r.rows || [])
    } catch (e) {
      message.error(errMsg(e))
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => { setFilters({ status: undefined, period: undefined }); load('', { status: undefined, period: undefined }) }, [kind])
  useEffect(() => { load(q, filters) }, [filters])

  const defaultVdate = () => defaultBusinessDate(period, tm?.periods)

  const openNew = () => {
    reloadMeta?.()
    setEditing(null)
    form.resetFields()
    form.setFieldsValue({
      vdate: defaultVdate(),
      partner_id: undefined,
      warehouse_id: tm?.warehouses?.[0]?.id,
      note: '',
      lines: [emptyTradeLine({ tax_rate: tm?.default_tax_rate })],
    })
    setFormOpen(true)
  }

  const openEdit = (e) => {
    reloadMeta?.()
    setDetail(null)
    setEditing(e)
    form.resetFields()
    form.setFieldsValue({
      vdate: dayjs(e.vdate),
      partner_id: e.partner_id,
      warehouse_id: e.warehouse_id,
      note: e.note || '',
      lines: (e.lines || []).map((l) => ({
        item_id: l.item_id, qty: l.qty, unit_price: l.unit_price, tax_rate: l.tax_rate,
        lot_code: l.lot_code || '', source_line_id: l.source_line_id || undefined, note: l.note || '',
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
      warehouse_id: v.warehouse_id,
      note: v.note || '',
      lines: toLinePayload(v.lines),
    }
    if (!editing) payload.purpose = purpose
    setSaving(true)
    try {
      if (editing) await api.updateTradeEntry(editing.id, payload)
      else await api.createTradeEntry(payload)
      message.success(editing ? '草稿已更新' : `${KL.entry}已创建（草稿）`)
      setFormOpen(false)
      await load()
    } catch (e) {
      message.error(errMsg(e))
    } finally {
      setSaving(false)
    }
  })

  const doSubmit = (e) => actionLock(async () => {
    try {
      const r = await api.submitTradeEntry(e.id)
      message.success(r.voucher_no ? `已提交，生成库存凭证 ${r.voucher_no}（待审核）` : '已提交')
      if (detail?.id === e.id) setDetail(r)
      await load()
      await reloadMeta?.()
    } catch (err) {
      message.error(errMsg(err))
    }
  })

  const doCancel = (e) => actionLock(async () => {
    try {
      const r = await api.cancelTradeEntry(e.id)
      message.success('单据已取消，反向流水已追加' + (r.voucher_status === 'void' ? '，草稿凭证已作废' : ''))
      if (detail?.id === e.id) setDetail(r)
      await load()
      await reloadMeta?.()
    } catch (err) {
      message.error(errMsg(err))
    }
  })

  const doDelete = (e) => actionLock(async () => {
    try {
      await api.deleteTradeEntry(e.id)
      message.success('草稿已删除')
      if (detail?.id === e.id) setDetail(null)
      await load()
    } catch (err) {
      message.error(errMsg(err))
    }
  })

  const doInvoice = (e) => actionLock(async () => {
    try {
      const r = await api.tradeEntryInvoice(e.id, {})
      message.success(`已生成${KL.invoice}草稿 ${r.doc_no}，请到「发票」页签核对并提交`)
      setDetail(null)
      await load()
      onGoTab?.('invoices')
    } catch (err) {
      message.error(errMsg(err))
    }
  })

  const doReturn = (e) => actionLock(async () => {
    try {
      const r = await api.tradeEntryReturn(e.id, {})
      message.success(`已生成${KL.ret}草稿 ${r.doc_no}，请到「退货」页签核对并提交`)
      setDetail(null)
      await load()
      onGoTab?.('returns')
    } catch (err) {
      message.error(errMsg(err))
    }
  })

  const canInvoice = (e) => e.status === 'submitted' && (e.lines || []).some((l) => Number(l.qty) - Number(l.invoiced_qty) > 0.0001)
  const canReturn = (e) => e.status === 'submitted' && (e.lines || []).some((l) => Number(l.invoiced_qty) - Number(l.returned_qty) > 0.0001)

  const columns = [
    {
      title: '单号', dataIndex: 'doc_no', width: 168,
      render: (v, r) => <a className="mono-num" onClick={() => setDetail(r)}>{v}</a>,
    },
    { title: '日期', dataIndex: 'vdate', width: 98 },
    { title: KL.partner, dataIndex: 'partner_name', width: 132, ellipsis: true, render: (v) => v || '—' },
    { title: '仓库', dataIndex: 'warehouse_name', width: 96, ellipsis: true },
    {
      title: '来源订单', dataIndex: 'order_doc_no', width: 150,
      render: (v) => (v ? <span className="mono-num" style={{ fontSize: 12 }}>{v}</span> : <span style={{ color: 'var(--muted-soft)' }}>直接录入</span>),
    },
    { title: '明细', ellipsis: true, render: (_, r) => <LineItemsSummary lines={r.lines} /> },
    {
      title: '价税合计', dataIndex: ['totals', 'gross_amount'], width: 116, align: 'right',
      render: (v) => <span className="mono-num">{money(v)}</span>,
    },
    { title: '状态', dataIndex: 'status', width: 80, render: (v, r) => <StatusTag status={v} label={r.status_label} /> },
    {
      title: '凭证', width: 112,
      render: (_, r) => <VoucherLink id={r.voucher_id} no={r.voucher_no} status={r.voucher_status} />,
    },
    {
      title: '', width: 214, align: 'right', fixed: 'right',
      render: (_, r) => (
        <Space size={7} wrap={false}>
          <a onClick={() => setDetail(r)}>查看</a>
          {!readOnly && r.status === 'draft' ? <a onClick={() => openEdit(r)}>编辑</a> : null}
          {!readOnly && r.status === 'draft' ? (
            <Popconfirm
              title={`提交${KL.entry}？`}
              description={kind === 'purchase'
                ? '提交后写入库存并生成暂估入库凭证（借存货 / 贷应付账款）。'
                : '提交后结转销售成本并生成凭证（借主营业务成本 / 贷存货）。'}
              onConfirm={() => doSubmit(r)}
            >
              <a>提交</a>
            </Popconfirm>
          ) : null}
          {!readOnly && canInvoice(r) ? <a style={{ color: 'var(--brand)' }} onClick={() => doInvoice(r)}>下推发票</a> : null}
          {!readOnly && canReturn(r) ? <a style={{ color: 'var(--warning)' }} onClick={() => doReturn(r)}>下推退货</a> : null}
          {!readOnly && r.status === 'submitted' ? (
            <Popconfirm
              title={`取消这张${KL.entry}？`}
              description="将追加反向流水；若已开票/已退货或凭证已审核，需先处理。"
              onConfirm={() => doCancel(r)}
            >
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

  const detailHasLot = (detail?.lines || []).some((l) => l.lot_code)

  return (
    <div>
      <div className="inv-toolbar">
        <Space wrap size={8}>
          <Input
            size="small" allowClear prefix={<SearchOutlined style={{ color: 'var(--muted-soft)' }} />}
            placeholder="单号" style={{ width: 170 }}
            value={qInput} onChange={(e) => setQInput(e.target.value)}
            onPressEnter={() => { setQ(qInput); load(qInput, filters) }}
          />
          <Button size="small" onClick={() => { setQ(qInput); load(qInput, filters) }}>查询</Button>
          <Select
            size="small" allowClear placeholder="全部状态" style={{ width: 112 }}
            value={filters.status}
            onChange={(v) => setFilters((f) => ({ ...f, status: v }))}
            options={Object.entries(STATUS).map(([value, x]) => ({ value, label: x.label }))}
          />
          <Select
            size="small" allowClear placeholder="全部期间" style={{ width: 118 }}
            value={filters.period}
            onChange={(v) => setFilters((f) => ({ ...f, period: v }))}
            options={(tm?.periods || []).map((p) => ({ value: p.code, label: p.code }))}
          />
          <Button size="small" icon={<ReloadOutlined />} aria-label="刷新购销单据" onClick={() => load()} />
        </Space>
        <Space>
          {!readOnly ? (
            <Button
              size="small" type="primary" icon={<PlusOutlined />} onClick={openNew}
            >
              新增{KL.entry}
            </Button>
          ) : null}
        </Space>
      </div>

      <Table
        rowKey="id" size="small" loading={loading} columns={columns} dataSource={rows}
        scroll={{ x: 1220 }}
        pagination={{ pageSize: 12, size: 'small', showTotal: (t) => `共 ${t} 张${KL.entry}` }}
      />

      {/* 新建 / 编辑 */}
      <Drawer
        title={editing ? `编辑草稿 · ${editing.doc_no}` : `新增${KL.entry}`}
        open={formOpen} onClose={() => setFormOpen(false)} width={1120}
        extra={<Button type="primary" size="small" loading={saving} onClick={save}>保存草稿</Button>}
      >
        <Alert
          type="info" showIcon style={{ marginBottom: 12 }}
          message={kind === 'purchase'
            ? (tm?.taxpayer_type === 'general'
              ? '一般纳税人：提交时按不含税金额暂估入库（借 存货 / 贷 应付账款），待收到发票再冲暂估并确认进项税与价差。'
              : '小规模纳税人：提交时按价税合计计入存货成本（借 存货 / 贷 应付账款），不单独确认进项税。')
            : '提交发货单时按存货计价方法自动结转销售成本（借 主营业务成本 / 贷 存货）；单价为不含税售价，开票下推时带出。'}
        />
        <Form form={form} layout="vertical" size="small">
          <Space.Compact style={{ width: '100%' }}>
            <Form.Item name="vdate" label="业务日期" rules={[{ required: true, message: '请选择日期' }]} style={{ width: '20%' }}>
              <DatePicker style={{ width: '100%' }} format="YYYY-MM-DD" />
            </Form.Item>
            <Form.Item name="partner_id" label={KL.partner} rules={[{ required: true, message: `请选择${KL.partner}` }]} style={{ width: '30%' }}>
              <PartnerSelect kind={kind} tm={tm} onCreated={() => reloadMeta?.()} />
            </Form.Item>
            <Form.Item name="warehouse_id" label={kind === 'purchase' ? '入库仓库' : '发货仓库'} rules={[{ required: true, message: '请选择仓库' }]} style={{ width: '24%' }}>
              <WarehouseSelect
                options={warehouseOptions(tm)} defaultKind="normal" fixedKind
                onCreated={() => reloadMeta?.()} placeholder="选择仓库"
              />
            </Form.Item>
            <Form.Item name="note" label="备注" style={{ width: '26%' }}>
              <Input placeholder="选填" />
            </Form.Item>
          </Space.Compact>
          <div className="inv-section-title">明细行</div>
          <TradeLineEditor form={form} tm={tm} lockedItem={false} onRefresh={reloadMeta} />
          <div className="inv-lines-note" style={{ marginTop: 8 }}>
            提示：个别计价存货必须填写批次号；草稿不影响库存台账与总账，提交后才会生成库存流水与凭证。
          </div>
        </Form>
      </Drawer>

      {/* 详情 */}
      <Drawer
        title={detail ? `${KL.entry} · ${detail.doc_no}` : KL.entry}
        open={!!detail} onClose={() => setDetail(null)} width={980}
        extra={detail ? (
          <Space wrap>
            {!readOnly && detail.status === 'draft' ? <Button size="small" onClick={() => openEdit(detail)}>编辑</Button> : null}
            {!readOnly && detail.status === 'draft' ? (
              <Popconfirm title={`提交${KL.entry}？`} onConfirm={() => doSubmit(detail)}>
                <Button size="small" type="primary">提交</Button>
              </Popconfirm>
            ) : null}
            {!readOnly && canInvoice(detail) ? <Button size="small" type="primary" onClick={() => doInvoice(detail)}>下推发票</Button> : null}
            {!readOnly && canReturn(detail) ? <Button size="small" onClick={() => doReturn(detail)}>下推退货</Button> : null}
            {!readOnly && detail.status === 'submitted' ? (
              <Popconfirm title="取消单据？" description="将追加反向流水；已开票/已退货或凭证已审核时会被拦截。" onConfirm={() => doCancel(detail)}>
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
              { key: 'date', label: '业务日期', children: detail.vdate },
              { key: 'partner', label: KL.partner, children: detail.partner_name || '—' },
              { key: 'wh', label: '仓库', children: detail.warehouse_name || '—' },
              { key: 'order', label: '来源订单', children: detail.order_doc_no ? <span className="mono-num">{detail.order_doc_no}</span> : '直接录入' },
              {
                key: 'voucher', label: '库存凭证',
                children: <VoucherLink id={detail.voucher_id} no={detail.voucher_no} status={detail.voucher_status} />,
              },
              { key: 'gross', label: '价税合计', children: <b className="mono-num">¥ {money(detail.totals?.gross_amount)}</b> },
              { key: 'maker', label: '制单人', children: detail.maker || '—' },
              { key: 'note', label: '备注', children: detail.note || '—' },
            ]} />
            <div className="inv-section-title" style={{ marginTop: 16 }}>明细行</div>
            <Table
              rowKey="id" size="small" pagination={false} dataSource={detail.lines || []}
              scroll={{ x: 900 }}
              columns={[
                { title: '行', dataIndex: 'line_no', width: 42 },
                {
                  title: '存货', width: 178, render: (_, l) => (
                    <span><span className="mono-num">{l.item_code}</span> {l.item_name}</span>
                  ),
                },
                ...(detailHasLot ? [{ title: '批次号', dataIndex: 'lot_code', width: 90, render: (v) => <span className="mono-num">{v || '—'}</span> }] : []),
                { title: '数量', dataIndex: 'qty', width: 84, align: 'right', render: (v, l) => <span className="mono-num">{qtyText(v)} {l.uom}</span> },
                { title: '不含税单价', dataIndex: 'unit_price', width: 96, align: 'right', render: (v) => <span className="mono-num">{money(v)}</span> },
                { title: '税率', dataIndex: 'tax_rate', width: 62, render: (v) => taxRateLabel(tm, v) },
                { title: '金额', dataIndex: 'amount', width: 98, align: 'right', render: (v) => <span className="mono-num">{money(v)}</span> },
                { title: '税额', dataIndex: 'tax_amount', width: 86, align: 'right', render: (v) => <span className="mono-num">{money(v)}</span> },
                {
                  title: kind === 'purchase' ? '暂估成本' : '结转成本',
                  dataIndex: 'cost_amount', width: 100, align: 'right',
                  render: (v) => (v === null || v === undefined
                    ? <span style={{ color: 'var(--muted-soft)' }}>提交后计算</span>
                    : <span className="mono-num">{money(v)}</span>),
                },
                { title: '已开票', dataIndex: 'invoiced_qty', width: 72, align: 'right', render: (v) => <span className="mono-num">{qtyText(v)}</span> },
                { title: '已退货', dataIndex: 'returned_qty', width: 72, align: 'right', render: (v) => <span className="mono-num">{qtyText(v)}</span> },
                { title: '备注', dataIndex: 'note', ellipsis: true, render: (v) => v || '—' },
              ]}
            />
            {detail.status === 'submitted' && detail.voucher_id ? (
              <div className="inv-lines-note" style={{ marginTop: 10 }}>
                库存流水已写入；请到凭证页审核 <b className="mono-num">{detail.voucher_no}</b> 使其入账，审核后库存台账与总账勾稽才会一致。
              </div>
            ) : null}
          </>
        ) : null}
      </Drawer>
    </div>
  )
}