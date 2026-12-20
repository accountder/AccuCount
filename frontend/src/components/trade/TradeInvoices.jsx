import React, { useContext, useEffect, useMemo, useState } from 'react'
import {
  Alert, App as AntApp, Button, DatePicker, Descriptions, Drawer, Form, Input,
  Popconfirm, Segmented, Select, Space, Table, Tag,
} from 'antd'
import { PlusOutlined, ReloadOutlined, SearchOutlined } from '@ant-design/icons'
import dayjs from 'dayjs'
import { api, errMsg } from '../../api'
import { AppCtx } from '../../context'
import TradeLineEditor, { emptyTradeLine } from './TradeLineEditor'
import { LineItemsSummary, PayStatusTag, StatusTag, VoucherLink } from './TradeBits'
import { PartnerSelect, WarehouseSelect } from '../MasterSelects'
import {
  KIND_LABEL, STATUS, defaultBusinessDate, money, qtyText, taxRateLabel,
  toLinePayload, warehouseOptions,
} from './shared'
import useSubmitLock from '../../hooks/useSubmitLock'

const round3 = (n) => Math.round((Number(n) || 0) * 1000) / 1000

export default function TradeInvoices({ kind, tm, onGoTab, onPayInvoice, onRedInvoice, reloadMeta }) {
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
  const [sourceEntries, setSourceEntries] = useState([])
  const [form] = Form.useForm()
  const saveLock = useSubmitLock(600)
  const actionLock = useSubmitLock(600)
  const watchedModeRaw = Form.useWatch('mode', form)
  const watchedRefEntryId = Form.useWatch('ref_entry_id', form)
  const watchedMode = watchedModeRaw || 'entry'
  const effectiveMode = editing ? (editing.auto_entry ? 'combined' : 'entry') : watchedMode

  const load = async (nextQ = q, nextFilters = filters) => {
    setLoading(true)
    try {
      const r = await api.tradeInvoices({
        kind,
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

  useEffect(() => {
    setFilters({ status: undefined, period: undefined })
    load('', { status: undefined, period: undefined })
  }, [kind])
  useEffect(() => { load(q, filters) }, [filters])

  const defaultVdate = () => defaultBusinessDate(period, tm?.periods)

  const fetchSourceEntries = async () => {
    const r = await api.tradeEntries({ purpose, status: 'submitted' })
    const eligible = (r.rows || []).filter((e) =>
      (e.lines || []).some((l) => round3(Number(l.qty) - Number(l.invoiced_qty)) > 0))
    setSourceEntries(eligible)
    return eligible
  }

  const openNew = async () => {
    reloadMeta?.()
    let entries = []
    try {
      entries = await fetchSourceEntries()
    } catch (e) {
      message.error(errMsg(e, `加载可开票的${KL.entry}失败`))
    }
    setEditing(null)
    form.resetFields()
    form.setFieldsValue({
      mode: entries.length ? 'entry' : 'combined',
      vdate: defaultVdate(),
      ref_entry_id: undefined,
      partner_id: undefined,
      warehouse_id: tm?.warehouses?.[0]?.id,
      note: '',
      lines: [emptyTradeLine({ tax_rate: tm?.default_tax_rate })],
    })
    setFormOpen(true)
  }

  const openEdit = async (inv) => {
    reloadMeta?.()
    setDetail(null)
    setEditing(inv)
    try {
      if (!inv.auto_entry) await fetchSourceEntries()
    } catch { /* 列表可选项加载失败不影响编辑 */ }
    form.resetFields()
    form.setFieldsValue({
      mode: inv.auto_entry ? 'combined' : 'entry',
      vdate: dayjs(inv.vdate),
      ref_entry_id: inv.ref_entry_id || undefined,
      partner_id: inv.partner_id,
      warehouse_id: inv.warehouse_id || tm?.warehouses?.[0]?.id,
      note: inv.note || '',
      lines: (inv.lines || []).map((l) => ({
        item_id: l.item_id, qty: l.qty, unit_price: l.unit_price, tax_rate: l.tax_rate,
        lot_code: l.lot_code || '', source_line_id: l.source_line_id || undefined, note: l.note || '',
      })),
    })
    setFormOpen(true)
  }

  const onSelectSourceEntry = (entryId) => {
    const e = sourceEntries.find((x) => x.id === entryId)
    if (!e) return
    const lines = (e.lines || [])
      .filter((l) => round3(Number(l.qty) - Number(l.invoiced_qty)) > 0)
      .map((l) => ({
        item_id: l.item_id,
        qty: round3(Number(l.qty) - Number(l.invoiced_qty)),
        unit_price: l.unit_price,
        tax_rate: l.tax_rate,
        lot_code: l.lot_code || '',
        source_line_id: l.id,
        note: l.note || '',
      }))
    form.setFieldsValue({ partner_id: e.partner_id, lines: lines.length ? lines : [emptyTradeLine({ tax_rate: tm?.default_tax_rate })] })
  }

  const onFormValuesChange = (changed) => {
    if ('mode' in changed && !editing) {
      form.setFieldsValue({
        ref_entry_id: undefined,
        partner_id: undefined,
        lines: [emptyTradeLine({ tax_rate: tm?.default_tax_rate })],
      })
    }
  }

  const save = () => saveLock(async () => {
    let v
    try {
      v = await form.validateFields()
    } catch {
      return
    }
    const mode = editing ? (editing.auto_entry ? 'combined' : 'entry') : (v.mode || 'entry')
    const payload = {
      vdate: v.vdate.format('YYYY-MM-DD'),
      partner_id: v.partner_id,
      note: v.note || '',
      lines: toLinePayload(v.lines),
    }
    if (mode === 'combined') payload.warehouse_id = v.warehouse_id
    setSaving(true)
    try {
      if (editing) {
        await api.updateTradeInvoice(editing.id, payload)
        message.success('发票草稿已更新')
      } else {
        if (mode === 'entry') payload.ref_entry_id = v.ref_entry_id
        payload.kind = kind
        await api.createTradeInvoice(payload)
        message.success(`${KL.invoice}草稿已创建`)
      }
      setFormOpen(false)
      await load()
    } catch (e) {
      message.error(errMsg(e))
    } finally {
      setSaving(false)
    }
  })

  const doSubmit = (inv) => actionLock(async () => {
    try {
      const r = await api.submitTradeInvoice(inv.id)
      message.success(`发票已提交，生成凭证 ${r.voucher_no || ''}`)
      if (detail?.id === inv.id) setDetail(r)
      await load()
      await reloadMeta?.()
    } catch (e) {
      message.error(errMsg(e))
    }
  })

  const doCancel = (inv) => actionLock(async () => {
    try {
      const r = await api.cancelTradeInvoice(inv.id)
      message.success(r.auto_entry ? '发票已取消，自动生成的库存单及流水已作废' : '发票已取消，草稿凭证已作废')
      if (detail?.id === inv.id) setDetail(r)
      await load()
      await reloadMeta?.()
    } catch (e) {
      message.error(errMsg(e))
    }
  })

  const doDelete = (inv) => actionLock(async () => {
    try {
      await api.deleteTradeInvoice(inv.id)
      message.success('草稿已删除')
      if (detail?.id === inv.id) setDetail(null)
      await load()
    } catch (e) {
      message.error(errMsg(e))
    }
  })

  const entryOptionLabel = (e) => {
    const rem = (e.lines || [])
      .filter((l) => round3(Number(l.qty) - Number(l.invoiced_qty)) > 0)
      .map((l) => `${l.item_name} ×${qtyText(round3(l.qty - l.invoiced_qty))}`)
      .join('、')
    return `${e.doc_no} · ${e.partner_name} · ${rem}`
  }

  const sourceOptions = useMemo(() => {
    const opts = sourceEntries.map((e) => ({ value: e.id, label: entryOptionLabel(e) }))
    if (editing?.ref_entry_id && !opts.some((o) => o.value === editing.ref_entry_id)) {
      opts.unshift({ value: editing.ref_entry_id, label: `${editing.ref_entry_doc_no || '原单据'} · ${editing.partner_name}` })
    }
    return opts
  }, [sourceEntries, editing])

  const columns = [
    {
      title: '单号', dataIndex: 'doc_no', width: 152,
      render: (v, r) => <a className="mono-num" onClick={() => setDetail(r)}>{v}</a>,
    },
    { title: '日期', dataIndex: 'vdate', width: 100, render: (v) => <span style={{ whiteSpace: 'nowrap' }}>{v}</span> },
    { title: KL.partner, dataIndex: 'partner_name', width: 116, ellipsis: true, render: (v) => v || '—' },
    {
      title: '开票方式', width: 120,
      render: (_, r) => (
        <div>
          <Tag color={r.auto_entry ? 'purple' : 'blue'} style={{ marginInlineEnd: 0 }}>
            {r.auto_entry ? '合并开票' : '来源单下推'}
          </Tag>
          {r.ref_entry_doc_no ? <div className="mono-num" style={{ fontSize: 11, color: 'var(--muted-soft)' }}>{r.ref_entry_doc_no}</div> : null}
        </div>
      ),
    },
    { title: '明细', ellipsis: true, render: (_, r) => <LineItemsSummary lines={r.lines} /> },
    {
      title: '价税合计', dataIndex: ['totals', 'gross'], width: 170, align: 'right',
      render: (v, r) => (
        <div>
          <b className="mono-num">{money(v)}</b>
          <div style={{ fontSize: 11, color: 'var(--muted-soft)', whiteSpace: 'nowrap' }}>
            不含税 {money(r.totals?.net)} · 税 {money(r.totals?.tax)}
          </div>
        </div>
      ),
    },
    {
      title: '付款状态', width: 110,
      render: (_, r) => (
        <div>
          <PayStatusTag status={r.payment_status} label={r.payment_status_label} />
          {r.status === 'submitted' && r.payment_status !== 'paid' ? (
            <div style={{ fontSize: 11, color: 'var(--muted-soft)' }}>未结 <span className="mono-num">{money(r.unpaid_amount)}</span></div>
          ) : null}
        </div>
      ),
    },
    { title: '状态', dataIndex: 'status', width: 74, render: (v, r) => <StatusTag status={v} label={r.status_label} /> },
    { title: '凭证', width: 94, render: (_, r) => <VoucherLink id={r.voucher_id} no={r.voucher_no} status={r.voucher_status} /> },
    {
      title: '', width: 192, align: 'right', fixed: 'right',
      render: (_, r) => (
        <Space size={7} wrap={false}>
          <a onClick={() => setDetail(r)}>查看</a>
          {!readOnly && r.status === 'draft' ? <a onClick={() => openEdit(r)}>编辑</a> : null}
          {!readOnly && r.status === 'draft' ? (
            <Popconfirm title={`提交${KL.invoice}？`} description="将生成草稿凭证；合并开票会同时自动生成并提交库存单。" onConfirm={() => doSubmit(r)}>
              <a>提交</a>
            </Popconfirm>
          ) : null}
          {!readOnly && r.status === 'submitted' && Number(r.unpaid_amount) > 0 ? (
            <a style={{ color: 'var(--brand)' }} onClick={() => onPayInvoice?.(r)}>去{kind === 'purchase' ? '付款' : '收款'}</a>
          ) : null}
          {!readOnly && r.status === 'submitted' && (r.red_remaining_lines || []).length > 0 ? (
            <Popconfirm title="下推红字发票草稿？" description="按原发票未红冲金额生成红字草稿，可在「红字发票」页签调整并提交。" onConfirm={() => onRedInvoice?.(r)}>
              <a style={{ color: 'var(--danger)' }}>红字</a>
            </Popconfirm>
          ) : null}
          {!readOnly && r.status === 'submitted' ? (
            <Popconfirm title={`取消${KL.invoice}？`} description="关联凭证须先反审核；合并开票会同时作废自动生成的库存单。" onConfirm={() => doCancel(r)}>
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
  const detailLines = detail?.lines || []
  const noSource = !readOnly && sourceEntries.length === 0 && effectiveMode === 'entry' && !editing

  return (
    <div>
      <div className="inv-toolbar">
        <Space wrap size={8}>
          <Input
            size="small" allowClear prefix={<SearchOutlined style={{ color: 'var(--muted-soft)' }} />}
            placeholder="发票号" style={{ width: 170 }}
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
          <Button size="small" icon={<ReloadOutlined />} aria-label="刷新购销发票" onClick={() => load()} />
        </Space>
        <Space>
          {!readOnly ? (
            <Button
              size="small" type="primary" icon={<PlusOutlined />} onClick={openNew}
            >
              新增{KL.invoice}
            </Button>
          ) : null}
        </Space>
      </div>

      <Table
        rowKey="id" size="small" loading={loading} columns={columns} dataSource={rows}
        scroll={{ x: 1220 }}
        pagination={{ pageSize: 12, size: 'small', showTotal: (t) => `共 ${t} 张${KL.invoice}` }}
      />

      {/* 新建 / 编辑 */}
      <Drawer
        title={editing ? `编辑草稿 · ${editing.doc_no}` : `新增${KL.invoice}`}
        open={formOpen} onClose={() => setFormOpen(false)} width={1140}
        extra={<Button type="primary" size="small" loading={saving} onClick={save}>保存草稿</Button>}
      >
        <Alert
          type="info" showIcon style={{ marginBottom: 12 }}
          message={effectiveMode === 'entry'
            ? `由已提交的${KL.entry}下推：自动带出未开票数量，可调整数量和单价；提交时冲减暂估并确认票面成本/进项税（销售则为确认收入与销项税）。`
            : `合并开票：不选来源单，直接填往来单位、仓库和明细；提交发票时系统自动生成并提交对应的${KL.entry}（开票即${kind === 'purchase' ? '入库' : '出库'}），再生成发票凭证。`}
        />
        <Form form={form} layout="vertical" size="small" onValuesChange={onFormValuesChange}>
          <Space.Compact style={{ width: '100%' }}>
            <Form.Item name="vdate" label="发票日期" rules={[{ required: true, message: '请选择日期' }]} style={{ width: '19%' }}>
              <DatePicker style={{ width: '100%' }} format="YYYY-MM-DD" />
            </Form.Item>
            <Form.Item name="mode" label="开票方式" style={{ width: '31%' }}>
              <Segmented
                block
                size="small"
                disabled={!!editing}
                options={[
                  { value: 'entry', label: '来源单下推' },
                  { value: 'combined', label: '合并开票（票货同行）' },
                ]}
              />
            </Form.Item>
            {effectiveMode === 'entry' ? (
              <>
                <Form.Item name="partner_id" hidden><Input /></Form.Item>
                <Form.Item name="ref_entry_id" label={`来源${KL.entry}`} rules={[{ required: true, message: `请选择${KL.entry}` }]} style={{ width: '50%' }}>
                  <Select
                    showSearch optionFilterProp="label"
                    disabled={!!editing}
                    placeholder={noSource ? `暂无已提交且未开票的${KL.entry}，可改用合并开票` : `选择${KL.entry}`}
                    options={sourceOptions}
                    onChange={onSelectSourceEntry}
                  />
                </Form.Item>
              </>
            ) : (
              <>
                <Form.Item name="partner_id" label={KL.partner} rules={[{ required: true, message: `请选择${KL.partner}` }]} style={{ width: '28%' }}>
                  <PartnerSelect kind={kind} tm={tm} onCreated={() => reloadMeta?.()} />
                </Form.Item>
                <Form.Item name="warehouse_id" label={kind === 'purchase' ? '入库仓库' : '发货仓库'} rules={[{ required: true, message: '请选择仓库' }]} style={{ width: '22%' }}>
                  <WarehouseSelect
                    options={warehouseOptions(tm)} defaultKind="normal" fixedKind
                    onCreated={() => reloadMeta?.()} placeholder="选择仓库"
                  />
                </Form.Item>
              </>
            )}
          </Space.Compact>
          {effectiveMode === 'entry' ? (
            <div style={{ marginBottom: 8, fontSize: 12, color: 'var(--muted)' }}>
              {KL.partner}：<b>{
                editing
                  ? editing.partner_name
                  : (sourceEntries.find((e) => e.id === watchedRefEntryId)?.partner_name || '选择来源单后自动带出')
              }</b>
              {editing?.ref_entry_doc_no ? <> · 来源单号：<span className="mono-num">{editing.ref_entry_doc_no}</span></> : null}
            </div>
          ) : null}
          <div className="inv-section-title">发票明细</div>
          <TradeLineEditor form={form} tm={tm} lockedItem={effectiveMode === 'entry'} onRefresh={reloadMeta} />
          <Form.Item name="note" label="备注" style={{ marginTop: 12 }}>
            <Input.TextArea rows={2} placeholder="选填" />
          </Form.Item>
          <div className="inv-lines-note">
            {effectiveMode === 'entry'
              ? '单价为不含税单价；发票数量不能超过来源单剩余可开票数量。'
              : '合并开票会以发票日期和仓库自动生成并提交库存单；若个别计价存货，必须填写批次号。'}
          </div>
        </Form>
      </Drawer>

      {/* 详情 */}
      <Drawer
        title={detail ? `${KL.invoice} · ${detail.doc_no}` : KL.invoice}
        open={!!detail} onClose={() => setDetail(null)} width={940}
        extra={detail ? (
          <Space>
            {!readOnly && detail.status === 'draft' ? <Button size="small" onClick={() => openEdit(detail)}>编辑</Button> : null}
            {!readOnly && detail.status === 'draft' ? (
              <Popconfirm title={`提交${KL.invoice}？`} onConfirm={() => doSubmit(detail)}>
                <Button size="small" type="primary">提交</Button>
              </Popconfirm>
            ) : null}
            {!readOnly && detail.status === 'submitted' && Number(detail.unpaid_amount) > 0 ? (
              <Button size="small" type="primary" onClick={() => onPayInvoice?.(detail)}>
                去{kind === 'purchase' ? '付款' : '收款'}
              </Button>
            ) : null}
            {!readOnly && detail.status === 'submitted' && (detail.red_remaining_lines || []).length > 0 ? (
              <Popconfirm title="下推红字发票草稿？" onConfirm={() => { onRedInvoice?.(detail); setDetail(null) }}>
                <Button size="small" danger>下推红字</Button>
              </Popconfirm>
            ) : null}
            {!readOnly && detail.status === 'submitted' ? (
              <Popconfirm title={`取消${KL.invoice}？`} description="关联凭证须先反审核；合并开票同时作废库存单。" onConfirm={() => doCancel(detail)}>
                <Button size="small" danger>取消</Button>
              </Popconfirm>
            ) : null}
          </Space>
        ) : null}
      >
        {detail ? (
          <>
            <Descriptions size="small" column={2} bordered items={[
              { key: 'no', label: '发票号', children: <span className="mono-num">{detail.doc_no}</span> },
              { key: 'status', label: '状态', children: <StatusTag status={detail.status} label={detail.status_label} /> },
              { key: 'date', label: '发票日期', children: detail.vdate },
              { key: 'partner', label: KL.partner, children: detail.partner_name || '—' },
              {
                key: 'mode', label: '开票方式',
                children: <Tag color={detail.auto_entry ? 'purple' : 'blue'}>{detail.auto_entry ? '合并开票（自动出入库）' : '来源单下推'}</Tag>,
              },
              {
                key: 'ref', label: `来源${KL.entry}`,
                children: detail.ref_entry_doc_no ? <span className="mono-num">{detail.ref_entry_doc_no}</span> : '—',
              },
              { key: 'wh', label: '仓库', children: detail.warehouse_name || '—' },
              {
                key: 'voucher', label: '发票凭证',
                children: <VoucherLink id={detail.voucher_id} no={detail.voucher_no} status={detail.voucher_status} />,
              },
              {
                key: 'pay', label: kind === 'purchase' ? '付款状态' : '收款状态',
                children: (
                  <Space size={6} wrap>
                    <PayStatusTag status={detail.payment_status} label={detail.payment_status_label} />
                    {detail.status === 'submitted' ? (
                      <span style={{ fontSize: 12, color: 'var(--muted)' }}>
                        已结 <span className="mono-num">{money(detail.paid_amount)}</span> / 未结 <span className="mono-num">{money(detail.unpaid_amount)}</span>
                      </span>
                    ) : null}
                  </Space>
                ),
              },
              { key: 'gross', label: '价税合计', children: <b className="mono-num">¥ {money(detail.totals?.gross)}</b> },
              { key: 'maker', label: '制单人', children: detail.maker || '—' },
              { key: 'note', label: '备注', span: 2, children: detail.note || '—' },
            ]} />
            <div className="inv-section-title" style={{ marginTop: 16 }}>发票明细</div>
            <Table
              rowKey="id" size="small" pagination={false} dataSource={detailLines}
              scroll={{ x: 860 }}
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
                { title: '金额', dataIndex: 'amount', width: 96, align: 'right', render: (v) => <span className="mono-num">{money(v)}</span> },
                { title: '税额', dataIndex: 'tax_amount', width: 84, align: 'right', render: (v) => <span className="mono-num">{money(v)}</span> },
                { title: '价税合计', dataIndex: 'gross_amount', width: 100, align: 'right', render: (v) => <span className="mono-num">{money(v)}</span> },
                ...(kind === 'purchase' ? [{
                  title: '冲暂估成本', dataIndex: 'cost_amount', width: 100, align: 'right',
                  render: (v) => <span className="mono-num">{money(v)}</span>,
                }] : []),
                { title: '备注', dataIndex: 'note', ellipsis: true, render: (v) => v || '—' },
              ]}
              summary={() => (
                <Table.Summary.Row>
                  <Table.Summary.Cell index={0} colSpan={detailHasLot ? 6 : 5}><b>合计</b></Table.Summary.Cell>
                  <Table.Summary.Cell index={1} align="right"><b className="mono-num">{money(detail.totals?.net)}</b></Table.Summary.Cell>
                  <Table.Summary.Cell index={2} align="right"><b className="mono-num">{money(detail.totals?.tax)}</b></Table.Summary.Cell>
                  <Table.Summary.Cell index={3} align="right"><b className="mono-num">{money(detail.totals?.gross)}</b></Table.Summary.Cell>
                  <Table.Summary.Cell index={4} colSpan={kind === 'purchase' ? 2 : 1} />
                </Table.Summary.Row>
              )}
            />
            {detail.status === 'submitted' ? (
              <div className="inv-lines-note" style={{ marginTop: 10 }}>
                {detail.auto_entry ? `合并开票已自动生成并提交${KL.entry} ${detail.ref_entry_doc_no || ''}。` : null}
                请到凭证页审核发票凭证 <b className="mono-num">{detail.voucher_no}</b> 使其入账
                {detail.auto_entry && detail.ref_entry_doc_no ? `，并审核对应的库存凭证` : ''}。
              </div>
            ) : null}
          </>
        ) : null}
      </Drawer>
    </div>
  )
}