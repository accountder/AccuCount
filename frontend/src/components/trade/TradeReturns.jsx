import React, { useContext, useEffect, useMemo, useState } from 'react'
import {
  Alert, App as AntApp, Button, DatePicker, Descriptions, Drawer, Form, Input, InputNumber,
  Popconfirm, Select, Space, Table,
} from 'antd'
import { PlusOutlined, ReloadOutlined, SearchOutlined } from '@ant-design/icons'
import dayjs from 'dayjs'
import { api, errMsg } from '../../api'
import { AppCtx } from '../../context'
import { LineItemsSummary, StatusTag, VoucherLink } from './TradeBits'
import { KIND_LABEL, STATUS, defaultBusinessDate, money, qtyText, taxRateLabel } from './shared'
import useSubmitLock from '../../hooks/useSubmitLock'

const round3 = (n) => Math.round((Number(n) || 0) * 1000) / 1000

export default function TradeReturns({ kind, tm, reloadMeta }) {
  const KL = KIND_LABEL[kind]
  const purpose = kind === 'purchase' ? 'purchase_in' : 'sales_out'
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
  const [sourceEntries, setSourceEntries] = useState([])
  const [form] = Form.useForm()
  const saveLock = useSubmitLock(600)
  const actionLock = useSubmitLock(600)
  const watchedRefId = Form.useWatch('ref_entry_id', form)
  const watchedQtyMap = Form.useWatch('qty_map', form) || {}

  const load = async (nextQ = q, nextStatus = statusFilter) => {
    setLoading(true)
    try {
      const r = await api.tradeReturns({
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

  const remainOf = (l) => round3(Math.min(
    Number(l.qty) - Number(l.returned_qty),
    Number(l.invoiced_qty) - Number(l.returned_qty),
  ))

  const fetchSourceEntries = async () => {
    const r = await api.tradeEntries({ purpose, status: 'submitted' })
    const eligible = (r.rows || []).filter((e) => (e.lines || []).some((l) => remainOf(l) > 0))
    setSourceEntries(eligible)
    return eligible
  }

  const openNew = async () => {
    let entries = []
    try {
      entries = await fetchSourceEntries()
    } catch (e) {
      message.error(errMsg(e, `加载可退货的${KL.entry}失败`))
    }
    setEditing(null)
    form.resetFields()
    form.setFieldsValue({
      vdate: defaultVdate(),
      ref_entry_id: entries.length === 1 ? entries[0].id : undefined,
      qty_map: {},
      note: '',
    })
    if (entries.length === 1) {
      const map = {}
      for (const l of entries[0].lines || []) map[String(l.id)] = remainOf(l) > 0 ? remainOf(l) : 0
      form.setFieldsValue({ qty_map: map })
    }
    setFormOpen(true)
  }

  const openEdit = async (r) => {
    setDetail(null)
    setEditing(r)
    let list = []
    try {
      list = await fetchSourceEntries()
      if (!list.some((e) => e.id === r.ref_entry_id)) {
        const src = await api.tradeEntry(r.ref_entry_id)
        list = [src, ...list]
        setSourceEntries(list)
      }
    } catch (e) {
      message.error(errMsg(e, `加载原${KL.entry}失败`))
    }
    const map = {}
    for (const l of r.lines || []) map[String(l.source_line_id)] = l.qty
    form.resetFields()
    form.setFieldsValue({
      vdate: dayjs(r.vdate),
      ref_entry_id: r.ref_entry_id,
      qty_map: map,
      note: r.note || '',
    })
    setFormOpen(true)
  }

  const onSelectSourceEntry = (entryId) => {
    const e = sourceEntries.find((x) => x.id === entryId)
    const map = {}
    for (const l of e?.lines || []) map[String(l.id)] = remainOf(l) > 0 ? remainOf(l) : 0
    form.setFieldsValue({ qty_map: map })
  }

  const selectedEntry = useMemo(
    () => sourceEntries.find((e) => e.id === watchedRefId),
    [sourceEntries, watchedRefId],
  )
  const formLines = useMemo(
    () => (selectedEntry?.lines || []).filter((l) => remainOf(l) > 0 || Number(watchedQtyMap[String(l.id)] || 0) > 0),
    [selectedEntry, watchedQtyMap],
  )

  const previewTotals = useMemo(() => {
    let gross = 0
    let cost = 0
    for (const l of formLines) {
      const q = Number(watchedQtyMap[String(l.id)]) || 0
      if (q <= 0) continue
      const unitGross = Number(l.unit_price || 0) * (1 + Number(l.tax_rate || 0) / 10000)
      gross += round3(unitGross * q)
      const unitCost = Number(l.qty) > 0 ? Number(l.cost_amount || 0) / Number(l.qty) : 0
      cost += unitCost * q
    }
    return { gross, cost }
  }, [formLines, watchedQtyMap])

  const save = () => saveLock(async () => {
    let v
    try {
      v = await form.validateFields()
    } catch {
      return
    }
    const lines = formLines
      .map((l) => ({ source_line_id: l.id, qty: Number(watchedQtyMap[String(l.id)]) || 0, note: l.note || '' }))
      .filter((l) => l.qty > 0)
    if (!lines.length) {
      message.error('请至少为一行填写大于 0 的退货数量')
      return
    }
    const payload = {
      vdate: v.vdate.format('YYYY-MM-DD'),
      note: v.note || '',
      lines,
    }
    setSaving(true)
    try {
      if (editing) {
        await api.updateTradeReturn(editing.id, payload)
        message.success('退货单草稿已更新')
      } else {
        await api.createTradeReturn({
          kind, vdate: payload.vdate, ref_entry_id: v.ref_entry_id, note: payload.note, lines,
        })
        message.success(`${KL.ret}草稿已创建`)
      }
      setFormOpen(false)
      await load()
    } catch (e) {
      message.error(errMsg(e))
    } finally {
      setSaving(false)
    }
  })

  const doSubmit = (r) => actionLock(async () => {
    try {
      const res = await api.submitTradeReturn(r.id)
      const parts = [`退货已提交，生成库存单 ${res.stock_entry_doc_no || ''}`]
      if (res.stock_voucher_no) parts.push(`库存凭证 ${res.stock_voucher_no}`)
      if (res.voucher_no) parts.push(`调整凭证 ${res.voucher_no}`)
      message.success(parts.join('，'))
      if (detail?.id === r.id) setDetail(res)
      await load()
      await reloadMeta?.()
    } catch (e) {
      message.error(errMsg(e))
    }
  })

  const doCancel = (r) => actionLock(async () => {
    try {
      const res = await api.cancelTradeReturn(r.id)
      message.success('退货单已取消，退回库存已冲回')
      if (detail?.id === r.id) setDetail(res)
      await load()
      await reloadMeta?.()
    } catch (e) {
      message.error(errMsg(e))
    }
  })

  const doDelete = (r) => actionLock(async () => {
    try {
      await api.deleteTradeReturn(r.id)
      message.success('草稿已删除')
      if (detail?.id === r.id) setDetail(null)
      await load()
    } catch (e) {
      message.error(errMsg(e))
    }
  })

  const entryOptionLabel = (e) => {
    const rem = (e.lines || []).filter((l) => remainOf(l) > 0)
      .map((l) => `${l.item_name} 可退${qtyText(remainOf(l))}`).join('、')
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
      title: '单号', dataIndex: 'doc_no', width: 168,
      render: (v, r) => <a className="mono-num" onClick={() => setDetail(r)}>{v}</a>,
    },
    { title: '日期', dataIndex: 'vdate', width: 96 },
    { title: KL.partner, dataIndex: 'partner_name', width: 126, ellipsis: true, render: (v) => v || '—' },
    {
      title: `原${KL.entry}`, dataIndex: 'ref_entry_doc_no', width: 160,
      render: (v) => <span className="mono-num" style={{ fontSize: 12 }}>{v || '—'}</span>,
    },
    { title: '明细', ellipsis: true, render: (_, r) => <LineItemsSummary lines={r.lines} /> },
    { title: '价税合计', dataIndex: ['totals', 'gross'], width: 104, align: 'right', render: (v) => <span className="mono-num">{money(v)}</span> },
    {
      title: kind === 'sales' ? '回库成本' : '出库成本',
      dataIndex: ['totals', 'cost'], width: 100, align: 'right',
      render: (v) => <span className="mono-num">{money(v)}</span>,
    },
    { title: '状态', dataIndex: 'status', width: 80, render: (v, r) => <StatusTag status={v} label={r.status_label} /> },
    {
      title: '凭证', width: 128,
      render: (_, r) => (
        <div>
          <VoucherLink id={r.stock_voucher_id} no={r.stock_voucher_no} status={r.stock_voucher_status} />
          {r.voucher_no ? (
            <div style={{ marginTop: 2, fontSize: 11 }}>
              <span style={{ color: 'var(--muted-soft)' }}>调整 </span>
              <span className="mono-num" style={{ color: 'var(--ink-soft)' }}>{r.voucher_no}</span>
            </div>
          ) : null}
        </div>
      ),
    },
    {
      title: '', width: 146, align: 'right', fixed: 'right',
      render: (_, r) => (
        <Space size={7} wrap={false}>
          <a onClick={() => setDetail(r)}>查看</a>
          {!readOnly && r.status === 'draft' ? <a onClick={() => openEdit(r)}>编辑</a> : null}
          {!readOnly && r.status === 'draft' ? (
            <Popconfirm title={`提交${KL.ret}？`} description="将生成退货库存单及对应凭证，数量会被锁定。" onConfirm={() => doSubmit(r)}>
              <a>提交</a>
            </Popconfirm>
          ) : null}
          {!readOnly && r.status === 'submitted' ? (
            <Popconfirm title="取消退货单？" description="将冲回退回库存；关联凭证已审核时需先反审核。" onConfirm={() => doCancel(r)}>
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
            onPressEnter={() => { setQ(qInput); load(qInput, statusFilter) }}
          />
          <Button size="small" onClick={() => { setQ(qInput); load(qInput, statusFilter) }}>查询</Button>
          <Select
            size="small" allowClear placeholder="全部状态" style={{ width: 112 }}
            value={statusFilter} onChange={setStatusFilter}
            options={Object.entries(STATUS).map(([value, x]) => ({ value, label: x.label }))}
          />
          <Button size="small" icon={<ReloadOutlined />} aria-label="刷新退货记录" onClick={() => load()} />
        </Space>
        <Space>
          {!readOnly ? (
            <Button
              size="small" type="primary" icon={<PlusOutlined />} onClick={openNew}
            >
              新增{KL.ret}
            </Button>
          ) : null}
        </Space>
      </div>

      <Table
        rowKey="id" size="small" loading={loading} columns={columns} dataSource={rows}
        scroll={{ x: 1220 }}
        pagination={{ pageSize: 12, size: 'small', showTotal: (t) => `共 ${t} 张${KL.ret}` }}
      />

      {/* 新建 / 编辑 */}
      <Drawer
        title={editing ? `编辑草稿 · ${editing.doc_no}` : `新增${KL.ret}`}
        open={formOpen} onClose={() => setFormOpen(false)} width={980}
        extra={<Button type="primary" size="small" loading={saving} onClick={save}>保存草稿</Button>}
      >
        <Alert
          type="info" showIcon style={{ marginBottom: 12 }}
          message={kind === 'purchase'
            ? '采购退货：提交时先生成并提交采购退货出库单（成本由计价引擎计算），再按原入库价税与成本的差额生成补充凭证（冲应付、转出进项税、价差计入材料成本差异）。'
            : '销售退货：提交时先生成并提交销售退货入库单（按原发货成本回库、冲减主营业务成本），再按原售价红冲收入、销项税与应收账款。'}
        />
        <Form form={form} layout="vertical" size="small">
          <Space.Compact style={{ width: '100%' }}>
            <Form.Item name="vdate" label="退货日期" rules={[{ required: true, message: '请选择日期' }]} style={{ width: '24%' }}>
              <DatePicker style={{ width: '100%' }} format="YYYY-MM-DD" />
            </Form.Item>
            <Form.Item
              name="ref_entry_id"
              label={`原${KL.entry}`}
              rules={[{ required: true, message: `请选择原${KL.entry}` }]}
              style={{ width: '76%' }}
            >
              <Select
                showSearch optionFilterProp="label"
                disabled={!!editing}
                placeholder={sourceEntries.length ? `选择原${KL.entry}（仅显示已提交且已开票可退的）` : `暂无已开票且可退的${KL.entry}，请先完成开票`}
                options={sourceOptions}
                onChange={onSelectSourceEntry}
              />
            </Form.Item>
          </Space.Compact>

          {selectedEntry ? (
            <>
              <div style={{ display: 'flex', flexWrap: 'wrap', gap: 16, fontSize: 12, color: 'var(--muted)', marginBottom: 8 }}>
                <span>{KL.partner}：<b style={{ color: 'var(--ink)' }}>{selectedEntry.partner_name}</b></span>
                <span>仓库：<b style={{ color: 'var(--ink)' }}>{selectedEntry.warehouse_name}</b></span>
                <span>原单日期：<b style={{ color: 'var(--ink)' }}>{selectedEntry.vdate}</b></span>
              </div>
              <div className="inv-section-title">可退明细（本次退货数量可修改，填 0 表示不退该行）</div>
              <Table
                rowKey="id" size="small" pagination={false} dataSource={formLines}
                scroll={{ x: 820 }}
                columns={[
                  {
                    title: '存货', render: (_, l) => (
                      <span><span className="mono-num">{l.item_code}</span> {l.item_name}</span>
                    ),
                  },
                  ...(formLines.some((l) => l.lot_code) ? [{ title: '批次号', dataIndex: 'lot_code', width: 84, render: (v) => <span className="mono-num">{v || '—'}</span> }] : []),
                  { title: '原单数量', dataIndex: 'qty', width: 82, align: 'right', render: (v, l) => <span className="mono-num">{qtyText(v)} {l.uom}</span> },
                  { title: '已开票', dataIndex: 'invoiced_qty', width: 72, align: 'right', render: (v) => <span className="mono-num">{qtyText(v)}</span> },
                  { title: '已退', dataIndex: 'returned_qty', width: 64, align: 'right', render: (v) => <span className="mono-num">{qtyText(v)}</span> },
                  { title: '剩余可退', width: 78, align: 'right', render: (_, l) => <span className="mono-num" style={{ color: 'var(--warning)' }}>{qtyText(remainOf(l))}</span> },
                  {
                    title: '本次退货数量', width: 132,
                    render: (_, l) => {
                      const remain = remainOf(l)
                      const origLine = (selectedEntry.lines || []).find((x) => x.id === l.id)
                      const maxQty = editing && editing.lines?.some((x) => x.source_line_id === l.id)
                        ? remain
                        : remain
                      return (
                        <Form.Item
                          name={['qty_map', String(l.id)]}
                          style={{ marginBottom: 0 }}
                          rules={[{
                            validator: async (_, value) => {
                              const n = Number(value) || 0
                              if (n < 0) throw new Error('不能为负')
                              if (n > maxQty + 1e-6) throw new Error(`最多 ${qtyText(maxQty)}`)
                              if (origLine && n > Number(origLine.qty) - Number(origLine.returned_qty) + 1e-6 && !editing) {
                                throw new Error(`最多 ${qtyText(maxQty)}`)
                              }
                            },
                          }]}
                        >
                          <InputNumber precision={3} min={0} max={remain} style={{ width: '100%' }} placeholder="0" />
                        </Form.Item>
                      )
                    },
                  },
                  { title: '不含税单价', dataIndex: 'unit_price', width: 88, align: 'right', render: (v) => <span className="mono-num">{money(v)}</span> },
                  { title: '税率', dataIndex: 'tax_rate', width: 58, render: (v) => taxRateLabel(tm, v) },
                ]}
              />
              <div className="trade-total-bar">
                <span>预计价税合计 <b className="mono-num">¥ {money(previewTotals.gross)}</b></span>
                <span>预计{kind === 'sales' ? '回库成本' : '出库成本'} <b className="mono-num">¥ {money(previewTotals.cost)}</b></span>
              </div>
              <div className="inv-lines-note" style={{ marginBottom: 8 }}>
                提示：预览金额按原单价与原成本比例估算，最终金额以提交后计价引擎计算结果为准。
              </div>
            </>
          ) : (
            <div className="trade-empty-hint">请选择原{KL.entry}，系统将自动带出已开票且可退的明细行。</div>
          )}
          <Form.Item name="note" label="备注">
            <Input.TextArea rows={2} placeholder="选填，如退货原因" />
          </Form.Item>
        </Form>
      </Drawer>

      {/* 详情 */}
      <Drawer
        title={detail ? `${KL.ret} · ${detail.doc_no}` : KL.ret}
        open={!!detail} onClose={() => setDetail(null)} width={960}
        extra={detail ? (
          <Space>
            {!readOnly && detail.status === 'draft' ? <Button size="small" onClick={() => openEdit(detail)}>编辑</Button> : null}
            {!readOnly && detail.status === 'draft' ? (
              <Popconfirm title={`提交${KL.ret}？`} onConfirm={() => doSubmit(detail)}>
                <Button size="small" type="primary">提交</Button>
              </Popconfirm>
            ) : null}
            {!readOnly && detail.status === 'submitted' ? (
              <Popconfirm title="取消退货单？" onConfirm={() => doCancel(detail)}>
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
              { key: 'date', label: '退货日期', children: detail.vdate },
              { key: 'partner', label: KL.partner, children: detail.partner_name || '—' },
              { key: 'ref', label: `原${KL.entry}`, children: <span className="mono-num">{detail.ref_entry_doc_no || '—'}</span> },
              { key: 'stock', label: '退货库存单', children: detail.stock_entry_doc_no ? <span className="mono-num">{detail.stock_entry_doc_no}</span> : '提交后生成' },
              {
                key: 'stock_voucher', label: '库存凭证',
                children: <VoucherLink id={detail.stock_voucher_id} no={detail.stock_voucher_no} status={detail.stock_voucher_status} />,
              },
              {
                key: 'voucher', label: '调整/红冲凭证',
                children: <VoucherLink id={detail.voucher_id} no={detail.voucher_no} status={detail.voucher_status} />,
              },
              { key: 'gross', label: '价税合计', children: <b className="mono-num">¥ {money(detail.totals?.gross)}</b> },
              {
                key: 'cost', label: kind === 'sales' ? '回库成本' : '出库成本',
                children: <b className="mono-num">¥ {money(detail.totals?.cost)}</b>,
              },
              { key: 'maker', label: '制单人', children: detail.maker || '—' },
              { key: 'note', label: '备注', children: detail.note || '—' },
            ]} />
            <div className="inv-section-title" style={{ marginTop: 16 }}>退货明细</div>
            <Table
              rowKey="id" size="small" pagination={false} dataSource={detail.lines || []}
              scroll={{ x: 820 }}
              columns={[
                { title: '行', dataIndex: 'line_no', width: 42 },
                {
                  title: '存货', width: 170, render: (_, l) => (
                    <span><span className="mono-num">{l.item_code}</span> {l.item_name}</span>
                  ),
                },
                ...(detailHasLot ? [{ title: '批次号', dataIndex: 'lot_code', width: 86, render: (v) => <span className="mono-num">{v || '—'}</span> }] : []),
                { title: '数量', dataIndex: 'qty', width: 84, align: 'right', render: (v, l) => <span className="mono-num">{qtyText(v)} {l.uom}</span> },
                { title: '不含税单价', dataIndex: 'unit_price', width: 92, align: 'right', render: (v) => <span className="mono-num">{money(v)}</span> },
                { title: '税率', dataIndex: 'tax_rate', width: 60, render: (v) => taxRateLabel(tm, v) },
                { title: '金额', dataIndex: 'amount', width: 94, align: 'right', render: (v) => <span className="mono-num">{money(v)}</span> },
                { title: '税额', dataIndex: 'tax_amount', width: 82, align: 'right', render: (v) => <span className="mono-num">{money(v)}</span> },
                { title: '价税合计', dataIndex: 'gross_amount', width: 98, align: 'right', render: (v) => <span className="mono-num">{money(v)}</span> },
                { title: kind === 'sales' ? '回库成本' : '出库成本', dataIndex: 'cost_amount', width: 98, align: 'right', render: (v) => <span className="mono-num">{money(v)}</span> },
                { title: '备注', dataIndex: 'note', ellipsis: true, render: (v) => v || '—' },
              ]}
            />
            {detail.status === 'submitted' ? (
              <div className="inv-lines-note" style={{ marginTop: 10 }}>
                退货库存单 <b className="mono-num">{detail.stock_entry_doc_no}</b> 已自动提交；请到凭证页审核库存凭证与调整/红冲凭证使其入账。
              </div>
            ) : null}
          </>
        ) : null}
      </Drawer>
    </div>
  )
}