import React, { useContext, useEffect, useMemo, useState } from 'react'
import {
  Alert, App as AntApp, Button, DatePicker, Descriptions, Drawer, Form, Input, InputNumber,
  Modal, Popconfirm, Select, Space, Table, Tag,
} from 'antd'
import { DeleteOutlined, PlusOutlined, ReloadOutlined, SearchOutlined } from '@ant-design/icons'
import dayjs from 'dayjs'
import { api, errMsg } from '../../api'
import { AppCtx } from '../../context'
import useSubmitLock from '../../hooks/useSubmitLock'
import { StatusTag, VoucherLink } from './TradeBits'
import { KIND_LABEL, STATUS, defaultBusinessDate, money, taxRateLabel } from './shared'

const round2 = (n) => Math.round((Number(n) || 0) * 100) / 100

function calcRedLine(l) {
  const amount = round2(l.amount)
  const tax = Math.round((Math.round(amount * 100) * (Number(l.tax_rate) || 0)) / 10000) / 100
  return { net: amount, tax, gross: round2(amount + tax) }
}

export default function TradeRedInvoices({ kind, tm, prefill, onPrefillConsumed, reloadMeta }) {
  const KL = KIND_LABEL[kind]
  const { readOnly, period } = useContext(AppCtx)
  const { message } = AntApp.useApp()
  const actionLock = useSubmitLock(600)
  const [rows, setRows] = useState([])
  const [loading, setLoading] = useState(false)
  const [filters, setFilters] = useState({ status: undefined, period: undefined })
  const [qInput, setQInput] = useState('')
  const [q, setQ] = useState('')
  const [detail, setDetail] = useState(null)
  const [createOpen, setCreateOpen] = useState(false)
  const [sourceInvoices, setSourceInvoices] = useState([])
  const [loadingSources, setLoadingSources] = useState(false)
  const [createForm] = Form.useForm()
  const [saving, setSaving] = useState(false)
  const [editOpen, setEditOpen] = useState(false)
  const [editForm] = Form.useForm()
  const [editRed, setEditRed] = useState(null)
  const [maxByLine, setMaxByLine] = useState({})

  const load = async (nextQ = q, nextFilters = filters) => {
    setLoading(true)
    try {
      const r = await api.tradeRedInvoices({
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
    setDetail(null)
    load('', { status: undefined, period: undefined })
  }, [kind])
  useEffect(() => { load(q, filters) }, [filters])

  // 从「发票」页签下推草稿后跳转过来：自动打开详情
  useEffect(() => {
    if (!prefill?.redId) return
    let alive = true
    ;(async () => {
      try {
        const red = await api.tradeRedInvoice(prefill.redId)
        if (alive) setDetail(red)
        await load()
      } catch (e) {
        message.error(errMsg(e))
      } finally {
        onPrefillConsumed?.()
      }
    })()
    return () => { alive = false }
  }, [prefill?.nonce])

  const defaultVdate = () => defaultBusinessDate(period, tm?.periods)

  // ---------------- 新建（选择原发票下推草稿）
  const openCreate = async () => {
    setCreateOpen(true)
    setLoadingSources(true)
    try {
      const r = await api.tradeInvoices({ kind, status: 'submitted' })
      const eligible = (r.rows || []).filter((inv) => (inv.red_remaining_lines || []).length > 0)
      setSourceInvoices(eligible)
      createForm.resetFields()
      createForm.setFieldsValue({ vdate: defaultVdate(), original_invoice_id: undefined, note: '' })
    } catch (e) {
      message.error(errMsg(e, '加载可红冲的原发票失败'))
    } finally {
      setLoadingSources(false)
    }
  }

  const sourceOptions = useMemo(() => sourceInvoices.map((inv) => {
    const remain = (inv.red_remaining_lines || []).reduce((s, l) => s + Number(l.amount || 0), 0)
    return {
      value: inv.id,
      label: `${inv.doc_no} · ${inv.partner_name} · 价税合计 ${money(inv.totals?.gross)} · 可红冲不含税 ${money(remain)}`,
    }
  }), [sourceInvoices])

  const watchedSourceId = Form.useWatch('original_invoice_id', createForm)
  const watchedSource = useMemo(
    () => sourceInvoices.find((inv) => inv.id === watchedSourceId),
    [sourceInvoices, watchedSourceId],
  )

  const createRed = () => actionLock(async () => {
    let v
    try {
      v = await createForm.validateFields()
    } catch {
      return
    }
    setSaving(true)
    try {
      const r = await api.tradeInvoiceToRed(v.original_invoice_id, {
        vdate: v.vdate.format('YYYY-MM-DD'),
        note: v.note || '',
      })
      message.success(`红字发票草稿 ${r.doc_no} 已生成，可调整红冲金额后提交`)
      setCreateOpen(false)
      await load()
      setDetail(r)
    } catch (e) {
      message.error(errMsg(e))
    } finally {
      setSaving(false)
    }
  })

  // ---------------- 编辑草稿
  useEffect(() => {
    if (!editOpen || !editRed) return
    editForm.resetFields()
    editForm.setFieldsValue({
      vdate: dayjs(editRed.vdate),
      note: editRed.note || '',
      lines: (editRed.lines || []).map((l) => ({
        source_line_id: l.source_line_id,
        item_name: l.item_name,
        item_code: l.item_code,
        uom: l.uom,
        tax_rate: l.tax_rate,
        amount: l.amount,
        note: l.note || '',
      })),
    })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [editOpen, editRed])

  const openEdit = async (red) => {
    setEditRed(red)
    setMaxByLine({})
    setEditOpen(true)
    // 尝试取原发票剩余可红冲金额作为每行上限（原发票的剩余已排除当前草稿）
    try {
      const orig = await api.tradeInvoice(red.original_invoice_id)
      const map = {}
      ;(orig.red_remaining_lines || []).forEach((l) => { map[l.source_line_id] = Number(l.amount || 0) })
      setMaxByLine(map)
    } catch { /* 获取失败时仅依赖后端校验 */ }
  }

  const saveEdit = () => actionLock(async () => {
    if (!editRed) return
    let v
    try {
      v = await editForm.validateFields()
    } catch {
      return
    }
    const lines = (v.lines || []).map((l) => ({
      source_line_id: l.source_line_id,
      amount: round2(l.amount),
      note: l.note || '',
    }))
    setSaving(true)
    try {
      const r = await api.updateTradeRedInvoice(editRed.id, {
        vdate: v.vdate.format('YYYY-MM-DD'),
        note: v.note || '',
        lines,
      })
      message.success('红字发票草稿已更新')
      setEditOpen(false)
      await load()
      if (detail?.id === r.id) setDetail(r)
    } catch (e) {
      message.error(errMsg(e))
    } finally {
      setSaving(false)
    }
  })

  const doSubmit = (red) => actionLock(async () => {
    try {
      const r = await api.submitTradeRedInvoice(red.id)
      message.success(`红字发票已提交，生成凭证 ${r.voucher_no || ''}，并自动核销原发票往来挂账`)
      await load()
      if (detail?.id === r.id) setDetail(r)
      await reloadMeta?.()
    } catch (e) {
      message.error(errMsg(e))
    }
  })

  const doCancel = (red) => actionLock(async () => {
    try {
      const r = await api.cancelTradeRedInvoice(red.id)
      message.success('红字发票已取消，凭证作废并清理对应核销')
      await load()
      if (detail?.id === r.id) setDetail(r)
      await reloadMeta?.()
    } catch (e) {
      message.error(errMsg(e))
    }
  })

  const doDelete = (red) => actionLock(async () => {
    try {
      await api.deleteTradeRedInvoice(red.id)
      message.success('红字发票草稿已删除')
      if (detail?.id === red.id) setDetail(null)
      await load()
    } catch (e) {
      message.error(errMsg(e))
    }
  })

  const columns = [
    {
      title: '红字发票号', dataIndex: 'doc_no', width: 144,
      render: (v, r) => (
        <div>
          <a className="mono-num" onClick={() => setDetail(r)}>{v}</a>
          <div style={{ fontSize: 11, color: 'var(--danger)' }}>负数发票</div>
        </div>
      ),
    },
    { title: '日期', dataIndex: 'vdate', width: 100, render: (v) => <span style={{ whiteSpace: 'nowrap' }}>{v}</span> },
    {
      title: '原发票', dataIndex: 'original_invoice_doc_no', width: 132,
      render: (v) => (v ? <span className="mono-num">{v}</span> : '—'),
    },
    { title: KL.partner, dataIndex: 'partner_name', width: 116, ellipsis: true, render: (v) => v || '—' },
    {
      title: '红冲明细', ellipsis: true,
      render: (_, r) => (
        <span className="mfg-lines-text">
          {(r.lines || []).map((l) => (
            <span key={l.id} className="mfg-line-chip">
              <span className="mono-num">{l.item_code}</span> {l.item_name} <em>红冲 {money(l.amount)}</em>
            </span>
          ))}
        </span>
      ),
    },
    {
      title: '价税合计', dataIndex: ['totals', 'gross'], width: 168, align: 'right',
      render: (v, r) => (
        <div>
          <b className="mono-num" style={{ color: 'var(--danger)' }}>-{money(v)}</b>
          <div style={{ fontSize: 11, color: 'var(--muted-soft)', whiteSpace: 'nowrap' }}>
            不含税 -{money(r.totals?.net)} · 税额 -{money(r.totals?.tax)}
          </div>
        </div>
      ),
    },
    { title: '状态', dataIndex: 'status', width: 78, render: (v, r) => <StatusTag status={v} label={r.status_label} /> },
    { title: '凭证', width: 94, render: (_, r) => <VoucherLink id={r.voucher_id} no={r.voucher_no} status={r.voucher_status} /> },
    {
      title: '', width: 150, align: 'right', fixed: 'right',
      render: (_, r) => (
        <Space size={8}>
          <a onClick={() => setDetail(r)}>查看</a>
          {!readOnly && r.status === 'draft' ? <a onClick={() => openEdit(r)}>编辑</a> : null}
          {!readOnly && r.status === 'draft' ? (
            <Popconfirm title="提交红字发票？" description="将生成红字凭证并按金额红冲原发票，自动与原发票挂账行核销（不移动库存）。" onConfirm={() => doSubmit(r)}>
              <a>提交</a>
            </Popconfirm>
          ) : null}
          {!readOnly && r.status === 'submitted' ? (
            <Popconfirm title="取消红字发票？" description="将作废红字凭证并清理对应核销，原发票恢复可红冲额度。" onConfirm={() => doCancel(r)}>
              <a style={{ color: 'var(--warning)' }}>取消</a>
            </Popconfirm>
          ) : null}
          {!readOnly && r.status === 'draft' ? (
            <Popconfirm title="删除红字发票草稿？" onConfirm={() => doDelete(r)}>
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
            placeholder="红字发票号" style={{ width: 170 }}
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
          <Button size="small" icon={<ReloadOutlined />} aria-label="刷新红字发票" onClick={() => load()} />
        </Space>
        <Space>
          {!readOnly ? (
            <Button size="small" type="primary" icon={<PlusOutlined />} onClick={openCreate}>
              新增红字发票
            </Button>
          ) : null}
        </Space>
      </div>

      <Alert
        type="info" showIcon style={{ marginBottom: 10 }}
        message="红字发票说明"
        description={`${KL.invoice}红字按原发票未红冲金额下推草稿，仅按金额红冲总账与往来，不移动库存；提交后自动与原发票挂账行核销。原发票的付款状态 / 未结金额不随红字自动变更，如需退款请另录${kind === 'purchase' ? '收款' : '付款'}或调整收付款。`}
      />

      <Table
        rowKey="id" size="small" loading={loading} columns={columns} dataSource={rows}
        scroll={{ x: 1220 }}
        pagination={{ pageSize: 12, size: 'small', showTotal: (t) => `共 ${t} 张红字发票` }}
        locale={{ emptyText: '暂无红字发票；可在「发票」页签点击「红字」下推，或点击右上角「新增红字发票」' }}
      />

      {/* 新建（选原发票下推） */}
      <Modal
        open={createOpen}
        title={`新增${KL.invoice}红字（按原发票下推草稿）`}
        width={640}
        onCancel={() => setCreateOpen(false)}
        maskClosable={false}
        footer={(
          <Space>
            <Button onClick={() => setCreateOpen(false)} disabled={saving}>取消</Button>
            <Button type="primary" loading={saving} onClick={createRed}>生成红字草稿</Button>
          </Space>
        )}
      >
        <Form form={createForm} layout="vertical" size="small">
          <Form.Item
            name="original_invoice_id" label="原发票（已提交且存在可红冲金额）"
            rules={[{ required: true, message: '请选择原发票' }]}
          >
            <Select
              showSearch optionFilterProp="label" loading={loadingSources}
              placeholder={sourceOptions.length ? '选择原发票' : '暂无可红冲的已提交发票'}
              options={sourceOptions}
            />
          </Form.Item>
          {watchedSource ? (
            <Alert
              type="warning" showIcon style={{ marginBottom: 10 }}
              message={`原发票 ${watchedSource.doc_no} · ${watchedSource.partner_name}`}
              description={`价税合计 ${money(watchedSource.totals?.gross)}。将按剩余可红冲金额生成草稿，保存后可在详情/编辑中调整每行红冲金额。`}
            />
          ) : null}
          <div className="mfg-form-row">
            <Form.Item name="vdate" label="红字发票日期" rules={[{ required: true, message: '请选择日期' }]} style={{ width: 190 }}>
              <DatePicker style={{ width: '100%' }} format="YYYY-MM-DD" />
            </Form.Item>
            <Form.Item name="note" label="备注" style={{ flex: 1 }}>
              <Input placeholder="如：退货 / 折让 / 开票有误" maxLength={200} />
            </Form.Item>
          </div>
        </Form>
      </Modal>

      {/* 编辑草稿 */}
      <Drawer
        title={editRed ? `编辑红字发票草稿 · ${editRed.doc_no}` : '编辑红字发票草稿'}
        open={editOpen} onClose={() => setEditOpen(false)} width={980}
        extra={<Button type="primary" size="small" loading={saving} onClick={saveEdit}>保存草稿</Button>}
      >
        {editRed ? (
          <Form form={editForm} layout="vertical" size="small">
            <div className="mfg-form-row">
              <Form.Item name="vdate" label="红字发票日期" rules={[{ required: true, message: '请选择日期' }]} style={{ width: 190 }}>
                <DatePicker style={{ width: '100%' }} format="YYYY-MM-DD" />
              </Form.Item>
              <Form.Item label="原发票">
                <Input disabled value={`${editRed.original_invoice_doc_no || '—'} · ${editRed.partner_name || ''}`} />
              </Form.Item>
              <Form.Item name="note" label="备注" style={{ flex: 1 }}>
                <Input maxLength={200} placeholder="选填" />
              </Form.Item>
            </div>
            <div className="inv-section-title">红冲明细（金额为不含税红冲额，税额按原税率自动计算）</div>
            <Form.List name="lines">
              {(fields) => (
                <>
                  <div className="mfg-line-head mfg-line-head-red">
                    <span>原发票行 / 存货</span>
                    <span>税率</span>
                    <span>红冲金额（不含税）</span>
                    <span>预估税额</span>
                    <span>备注</span>
                  </div>
                  {fields.map((field) => (
                    <div key={field.key} className="mfg-line-row mfg-line-row-red">
                      <Form.Item {...field} name={[field.name, 'item_name']} style={{ marginBottom: 6 }}>
                        <Input disabled />
                      </Form.Item>
                      <Form.Item {...field} name={[field.name, 'tax_rate']} style={{ marginBottom: 6 }}>
                        <Input disabled />
                      </Form.Item>
                      <Form.Item
                        {...field} name={[field.name, 'amount']}
                        rules={[{ required: true, message: '请输入红冲金额' }]} style={{ marginBottom: 6 }}
                      >
                        <InputNumber min={0.01} step={10} precision={2} style={{ width: '100%' }} />
                      </Form.Item>
                      <Form.Item shouldUpdate noStyle>
                        {() => {
                          const lines = editForm.getFieldValue('lines') || []
                          const cur = lines[field.name] || {}
                          return (
                            <Input
                              disabled
                              value={money(calcRedLine(cur).tax)}
                            />
                          )
                        }}
                      </Form.Item>
                      <Form.Item {...field} name={[field.name, 'note']} style={{ marginBottom: 6 }}>
                        <Input placeholder="选填" maxLength={100} />
                      </Form.Item>
                    </div>
                  ))}
                </>
              )}
            </Form.List>
            <div className="inv-lines-note" style={{ marginTop: 10 }}>
              每行红冲金额不能超过原发票该行的可红冲余额（原不含税金额减去已提交红冲的累计净额，当前草稿本身不占用额度）。
              部分红冲时按金额比例冲减，不改变原发票数量/库存。保存仅更新草稿，提交后才生成红字凭证并核销往来。
            </div>
            {Object.keys(maxByLine).length ? (
              <div style={{ marginTop: 8, fontSize: 12, color: 'var(--muted)' }}>
                原发票剩余可红冲参考：
                {(editRed.lines || []).map((l) => {
                  const rem = Number(maxByLine[l.source_line_id] || 0)
                  return (
                    <span key={l.source_line_id} style={{ marginRight: 12 }}>
                      {l.item_name}：<b className="mono-num">{money(rem + Number(l.amount || 0))}</b>
                    </span>
                  )
                })}
              </div>
            ) : null}
          </Form>
        ) : null}
      </Drawer>

      {/* 详情 */}
      <Drawer
        title={detail ? `${kind === 'purchase' ? '采购' : '销售'}红字发票 · ${detail.doc_no}` : '红字发票'}
        open={!!detail} onClose={() => setDetail(null)} width={920}
        extra={detail ? (
          <Space>
            {!readOnly && detail.status === 'draft' ? <Button size="small" onClick={() => openEdit(detail)}>编辑</Button> : null}
            {!readOnly && detail.status === 'draft' ? (
              <Popconfirm title="提交红字发票？" description="将生成红字凭证并自动核销原发票往来挂账。" onConfirm={() => doSubmit(detail)}>
                <Button size="small" type="primary">提交</Button>
              </Popconfirm>
            ) : null}
            {!readOnly && detail.status === 'submitted' ? (
              <Popconfirm title="取消红字发票？" description="将作废红字凭证并清理对应核销。" onConfirm={() => doCancel(detail)}>
                <Button size="small" danger>取消</Button>
              </Popconfirm>
            ) : null}
          </Space>
        ) : null}
      >
        {detail ? (
          <>
            <Descriptions size="small" column={2} bordered items={[
              { key: 'no', label: '红字发票号', children: <span className="mono-num" style={{ color: 'var(--danger)' }}>{detail.doc_no}</span> },
              { key: 'status', label: '状态', children: <StatusTag status={detail.status} label={detail.status_label} /> },
              { key: 'date', label: '红字日期', children: detail.vdate },
              { key: 'orig', label: '原发票号', children: <span className="mono-num">{detail.original_invoice_doc_no || '—'}</span> },
              { key: 'partner', label: KL.partner, children: detail.partner_name || '—' },
              { key: 'voucher', label: '红字凭证', children: <VoucherLink id={detail.voucher_id} no={detail.voucher_no} status={detail.voucher_status} /> },
              { key: 'maker', label: '制单人', children: detail.maker || '—' },
              { key: 'gross', label: '红冲价税合计', children: <b className="mono-num" style={{ color: 'var(--danger)' }}>-¥ {money(detail.totals?.gross)}</b> },
              { key: 'note', label: '备注', span: 2, children: detail.note || '—' },
            ]} />
            <div className="mfg-cost-grid">
              <div className="mfg-cost-card">
                <span>红冲不含税金额</span>
                <b className="mono-num">-¥ {money(detail.totals?.net)}</b>
              </div>
              <div className="mfg-cost-card">
                <span>红冲税额</span>
                <b className="mono-num">-¥ {money(detail.totals?.tax)}</b>
              </div>
              <div className="mfg-cost-card mfg-cost-card-main">
                <span>红冲价税合计</span>
                <b className="mono-num">-¥ {money(detail.totals?.gross)}</b>
              </div>
            </div>
            <div className="inv-section-title" style={{ marginTop: 16 }}>红冲明细</div>
            <Table
              rowKey="id" size="small" pagination={false} dataSource={detail.lines || []}
              scroll={{ x: 760 }}
              columns={[
                { title: '行', dataIndex: 'line_no', width: 42 },
                { title: '原行', dataIndex: 'source_line_id', width: 58, render: (v) => <span className="mono-num">{v}</span> },
                { title: '存货', render: (_, l) => <span><span className="mono-num">{l.item_code}</span> {l.item_name}</span> },
                { title: '税率', dataIndex: 'tax_rate', width: 68, render: (v) => taxRateLabel(tm, v) },
                { title: '红冲金额', dataIndex: 'amount', width: 106, align: 'right', render: (v) => <span className="mono-num" style={{ color: 'var(--danger)' }}>-{money(v)}</span> },
                { title: '红冲税额', dataIndex: 'tax_amount', width: 100, align: 'right', render: (v) => <span className="mono-num" style={{ color: 'var(--danger)' }}>-{money(v)}</span> },
                { title: '价税合计', dataIndex: 'gross_amount', width: 110, align: 'right', render: (v) => <span className="mono-num" style={{ color: 'var(--danger)' }}>-{money(v)}</span> },
                { title: '备注', dataIndex: 'note', ellipsis: true, render: (v) => v || '—' },
              ]}
              summary={() => (
                <Table.Summary.Row>
                  <Table.Summary.Cell index={0} colSpan={4}><b>合计</b></Table.Summary.Cell>
                  <Table.Summary.Cell index={1} align="right"><b className="mono-num">-{money(detail.totals?.net)}</b></Table.Summary.Cell>
                  <Table.Summary.Cell index={2} align="right"><b className="mono-num">-{money(detail.totals?.tax)}</b></Table.Summary.Cell>
                  <Table.Summary.Cell index={3} align="right"><b className="mono-num">-{money(detail.totals?.gross)}</b></Table.Summary.Cell>
                  <Table.Summary.Cell index={4} />
                </Table.Summary.Row>
              )}
            />
            <div className="inv-lines-note" style={{ marginTop: 10 }}>
              {detail.status === 'draft'
                ? '红字草稿尚未入账；提交后生成红字凭证（采购：借应付/贷存货+进项税转出；销售：借收入+销项税/贷应收）并自动与原发票挂账行核销。'
                : detail.status === 'submitted'
                  ? `红字凭证 ${detail.voucher_no || ''} 已生成并自动核销原发票往来挂账；红字不移动库存，也不自动修改原发票的付款状态 / 未结金额。请到凭证页审核入账。`
                  : '红字发票已取消，凭证作废且核销已清理；原发票该部分可红冲额度已恢复。'}
            </div>
          </>
        ) : null}
      </Drawer>
    </div>
  )
}