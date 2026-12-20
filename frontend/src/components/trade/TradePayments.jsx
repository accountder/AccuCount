import React, { useContext, useEffect, useMemo, useState } from 'react'
import {
  Alert, App as AntApp, Button, DatePicker, Descriptions, Drawer, Form, Input, InputNumber,
  Popconfirm, Select, Space, Table,
} from 'antd'
import { PlusOutlined, ReloadOutlined, SearchOutlined } from '@ant-design/icons'
import dayjs from 'dayjs'
import { api, errMsg } from '../../api'
import { AppCtx } from '../../context'
import { StatusTag, VoucherLink } from './TradeBits'
import { PartnerSelect } from '../MasterSelects'
import { KIND_LABEL, STATUS, defaultBusinessDate, money, settlementAccounts } from './shared'
import useSubmitLock from '../../hooks/useSubmitLock'

export default function TradePayments({ kind, tm, prefill, onPrefillConsumed, reloadMeta }) {
  const KL = KIND_LABEL[kind]
  const { readOnly, period } = useContext(AppCtx)
  const { message } = AntApp.useApp()
  const [rows, setRows] = useState([])
  const [loading, setLoading] = useState(false)
  const [statusFilter, setStatusFilter] = useState()
  const [qInput, setQInput] = useState('')
  const [q, setQ] = useState('')
  const [openInvoices, setOpenInvoices] = useState([])
  const [formOpen, setFormOpen] = useState(false)
  const [editing, setEditing] = useState(null)
  const [detail, setDetail] = useState(null)
  const [saving, setSaving] = useState(false)
  const [form] = Form.useForm()
  const saveLock = useSubmitLock(600)
  const actionLock = useSubmitLock(600)
  const watchedInvoiceId = Form.useWatch('invoice_id', form)

  const accountOpts = useMemo(() => settlementAccounts(tm), [tm])
  const defaultAccountId = useMemo(() => {
    const preferred = accountOpts.find((a) => String(a.label).startsWith('1002.01'))
    return preferred?.value || accountOpts[0]?.value
  }, [accountOpts])

  const load = async (nextQ = q, nextStatus = statusFilter) => {
    setLoading(true)
    try {
      const r = await api.tradePayments({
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

  const fetchOpenInvoices = async () => {
    const r = await api.tradeInvoices({ kind, status: 'submitted' })
    const list = (r.rows || []).filter((x) => Number(x.unpaid_amount) > 0.0001)
    setOpenInvoices(list)
    return list
  }

  const defaultVdate = () => defaultBusinessDate(period, tm?.periods)

  const resetForm = (vals = {}) => {
    form.resetFields()
    form.setFieldsValue({
      vdate: defaultVdate(),
      invoice_id: undefined,
      partner_id: undefined,
      account_id: defaultAccountId,
      amount: undefined,
      note: '',
      ...vals,
    })
  }

  const openNew = async (prefillVals) => {
    reloadMeta?.()
    try {
      await fetchOpenInvoices()
    } catch (e) {
      message.error(errMsg(e, `加载未结${KL.invoice}失败`))
    }
    setEditing(null)
    resetForm(prefillVals || {})
    setFormOpen(true)
  }

  useEffect(() => {
    if (!prefill || prefill.kind !== kind) return
    openNew({
      invoice_id: prefill.invoice_id,
      partner_id: prefill.partner_id,
      amount: prefill.amount,
    })
    onPrefillConsumed?.()
  }, [prefill?.nonce])

  const openEdit = async (p) => {
    reloadMeta?.()
    setDetail(null)
    try {
      await fetchOpenInvoices()
    } catch { /* 忽略 */ }
    setEditing(p)
    form.resetFields()
    form.setFieldsValue({
      vdate: dayjs(p.vdate),
      invoice_id: p.invoice_id || undefined,
      partner_id: p.partner_id,
      account_id: p.account_id,
      amount: p.amount,
      note: p.note || '',
    })
    setFormOpen(true)
  }

  const onValuesChange = (changed) => {
    if ('invoice_id' in changed) {
      const inv = openInvoices.find((x) => x.id === changed.invoice_id)
      if (inv) {
        form.setFieldsValue({ partner_id: inv.partner_id, amount: inv.unpaid_amount })
      }
    }
  }

  const save = () => saveLock(async () => {
    let v
    try {
      v = await form.validateFields()
    } catch {
      return
    }
    const payload = {
      kind,
      vdate: v.vdate.format('YYYY-MM-DD'),
      partner_id: v.partner_id,
      invoice_id: v.invoice_id || null,
      account_id: v.account_id,
      amount: v.amount,
      note: v.note || '',
    }
    setSaving(true)
    try {
      if (editing) await api.updateTradePayment(editing.id, payload)
      else await api.createTradePayment(payload)
      message.success(editing ? '草稿已更新' : `${KL.payment}已创建（草稿）`)
      setFormOpen(false)
      await load()
    } catch (e) {
      message.error(errMsg(e))
    } finally {
      setSaving(false)
    }
  })

  const doSubmit = (p) => actionLock(async () => {
    try {
      const r = await api.submitTradePayment(p.id)
      message.success(`已提交，生成凭证 ${r.voucher_no || ''}`)
      if (detail?.id === p.id) setDetail(r)
      await load()
      await reloadMeta?.()
    } catch (e) {
      message.error(errMsg(e))
    }
  })

  const doCancel = (p) => actionLock(async () => {
    try {
      const r = await api.cancelTradePayment(p.id)
      message.success('已取消，草稿凭证已作废')
      if (detail?.id === p.id) setDetail(r)
      await load()
      await reloadMeta?.()
    } catch (e) {
      message.error(errMsg(e))
    }
  })

  const doDelete = (p) => actionLock(async () => {
    try {
      await api.deleteTradePayment(p.id)
      message.success('草稿已删除')
      if (detail?.id === p.id) setDetail(null)
      await load()
    } catch (e) {
      message.error(errMsg(e))
    }
  })

  const columns = [
    {
      title: '单号', dataIndex: 'doc_no', width: 168,
      render: (v, r) => <a className="mono-num" onClick={() => setDetail(r)}>{v}</a>,
    },
    { title: '日期', dataIndex: 'vdate', width: 98 },
    { title: KL.partner, dataIndex: 'partner_name', width: 150, ellipsis: true, render: (v) => v || '—' },
    {
      title: `关联${KL.invoice}`, dataIndex: 'invoice_doc_no', width: 166,
      render: (v) => (v ? <span className="mono-num" style={{ fontSize: 12 }}>{v}</span> : <span style={{ color: 'var(--muted-soft)' }}>未指定（按往来单位）</span>),
    },
    { title: '结算科目', dataIndex: 'account_name', width: 150, ellipsis: true },
    {
      title: '金额', dataIndex: 'amount', width: 118, align: 'right',
      render: (v) => <span className="mono-num"><b>{money(v)}</b></span>,
    },
    { title: '状态', dataIndex: 'status', width: 82, render: (v, r) => <StatusTag status={v} label={r.status_label} /> },
    { title: '凭证', width: 112, render: (_, r) => <VoucherLink id={r.voucher_id} no={r.voucher_no} status={r.voucher_status} /> },
    {
      title: '', width: 160, align: 'right', fixed: 'right',
      render: (_, r) => (
        <Space size={7} wrap={false}>
          <a onClick={() => setDetail(r)}>查看</a>
          {!readOnly && r.status === 'draft' ? <a onClick={() => openEdit(r)}>编辑</a> : null}
          {!readOnly && r.status === 'draft' ? (
            <Popconfirm
              title={`提交${KL.payment}？`}
              description={kind === 'purchase' ? '借 应付账款 / 贷 结算科目' : '借 结算科目 / 贷 应收账款'}
              onConfirm={() => doSubmit(r)}
            >
              <a>提交</a>
            </Popconfirm>
          ) : null}
          {!readOnly && r.status === 'submitted' ? (
            <Popconfirm title={`取消${KL.payment}？`} description="关联凭证已审核时需先反审核。" onConfirm={() => doCancel(r)}>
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

  const invoiceLabel = (inv) => `${inv.doc_no} · ${inv.partner_name} · 未结 ${money(inv.unpaid_amount)}`
  const invoiceOptions = useMemo(() => {
    const opts = openInvoices.map((inv) => ({ value: inv.id, label: invoiceLabel(inv) }))
    if (editing?.invoice_id && !opts.some((o) => o.value === editing.invoice_id)) {
      opts.unshift({
        value: editing.invoice_id,
        label: `${editing.invoice_doc_no || '原发票'} · ${editing.partner_name}`,
      })
    }
    return opts
  }, [openInvoices, editing])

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
          <Button size="small" icon={<ReloadOutlined />} aria-label="刷新收付款记录" onClick={() => load()} />
        </Space>
        <Space>
          {!readOnly ? (
            <Button
              size="small" type="primary" icon={<PlusOutlined />} onClick={() => openNew()}
              disabled={!accountOpts.length || !tm?.partners?.some((p) => p.ptype === KL.partnerType)}
            >
              新增{KL.payment}
            </Button>
          ) : null}
        </Space>
      </div>

      <Table
        rowKey="id" size="small" loading={loading} columns={columns} dataSource={rows}
        scroll={{ x: 1120 }}
        pagination={{ pageSize: 12, size: 'small', showTotal: (t) => `共 ${t} 张${KL.payment}` }}
      />

      {/* 新建 / 编辑 */}
      <Drawer
        title={editing ? `编辑草稿 · ${editing.doc_no}` : `新增${KL.payment}`}
        open={formOpen} onClose={() => setFormOpen(false)} width={620}
        extra={<Button type="primary" size="small" loading={saving} onClick={save}>保存草稿</Button>}
      >
        <Alert
          type="info" showIcon style={{ marginBottom: 12 }}
          message={kind === 'purchase'
            ? '付款单提交时生成凭证：借 应付账款（供应商辅助核算）/ 贷 结算科目；关联发票时不能超额付款。'
            : '收款单提交时生成凭证：借 结算科目 / 贷 应收账款（客户辅助核算）；关联发票时不能超额收款。'}
        />
        <Form form={form} layout="vertical" size="small" onValuesChange={onValuesChange}>
          <Space.Compact style={{ width: '100%' }}>
            <Form.Item name="vdate" label="业务日期" rules={[{ required: true, message: '请选择日期' }]} style={{ width: '40%' }}>
              <DatePicker style={{ width: '100%' }} format="YYYY-MM-DD" />
            </Form.Item>
            <Form.Item name="invoice_id" label={`关联${KL.invoice}（选填）`} style={{ width: '60%' }}>
              <Select
                allowClear showSearch optionFilterProp="label"
                placeholder={`不指定则按${KL.partner}挂账`}
                options={invoiceOptions}
              />
            </Form.Item>
          </Space.Compact>
          <Space.Compact style={{ width: '100%' }}>
            <Form.Item name="partner_id" label={KL.partner} rules={[{ required: true, message: `请选择${KL.partner}` }]} style={{ width: '46%' }}>
              <PartnerSelect
                kind={kind} tm={tm}
                disabled={!!watchedInvoiceId}
                onCreated={() => reloadMeta?.()}
              />
            </Form.Item>
            <Form.Item name="account_id" label="结算科目" rules={[{ required: true, message: '请选择结算科目' }]} style={{ width: '54%' }}>
              <Select showSearch optionFilterProp="label" placeholder="银行存款 / 库存现金等" options={accountOpts} />
            </Form.Item>
          </Space.Compact>
          <Form.Item
            name="amount"
            label="金额（元）"
            rules={[{ required: true, message: '请填写金额' }]}
          >
            <InputNumber precision={2} min={0.01} style={{ width: '100%' }} placeholder="本次收付金额" />
          </Form.Item>
          <Form.Item name="note" label="备注">
            <Input.TextArea rows={2} placeholder="选填" />
          </Form.Item>
          {watchedInvoiceId ? (
            <div className="inv-lines-note">
              已关联发票：{KL.partner}自动锁定为发票往来单位，金额默认带出未结金额，可在未结金额内调整（支持部分{kind === 'purchase' ? '付款' : '收款'}）。
            </div>
          ) : null}
        </Form>
      </Drawer>

      {/* 详情 */}
      <Drawer
        title={detail ? `${KL.payment} · ${detail.doc_no}` : KL.payment}
        open={!!detail} onClose={() => setDetail(null)} width={640}
        extra={detail ? (
          <Space>
            {!readOnly && detail.status === 'draft' ? <Button size="small" onClick={() => openEdit(detail)}>编辑</Button> : null}
            {!readOnly && detail.status === 'draft' ? (
              <Popconfirm title={`提交${KL.payment}？`} onConfirm={() => doSubmit(detail)}>
                <Button size="small" type="primary">提交</Button>
              </Popconfirm>
            ) : null}
            {!readOnly && detail.status === 'submitted' ? (
              <Popconfirm title={`取消${KL.payment}？`} onConfirm={() => doCancel(detail)}>
                <Button size="small" danger>取消</Button>
              </Popconfirm>
            ) : null}
          </Space>
        ) : null}
      >
        {detail ? (
          <Descriptions size="small" column={2} bordered items={[
            { key: 'no', label: '单号', children: <span className="mono-num">{detail.doc_no}</span> },
            { key: 'status', label: '状态', children: <StatusTag status={detail.status} label={detail.status_label} /> },
            { key: 'date', label: '业务日期', children: detail.vdate },
            { key: 'partner', label: KL.partner, children: detail.partner_name || '—' },
            {
              key: 'invoice', label: `关联${KL.invoice}`,
              children: detail.invoice_doc_no ? <span className="mono-num">{detail.invoice_doc_no}</span> : '未指定（按往来单位）',
            },
            { key: 'account', label: '结算科目', children: detail.account_name || '—' },
            { key: 'amount', label: '金额', children: <b className="mono-num">¥ {money(detail.amount)}</b> },
            {
              key: 'voucher', label: '关联凭证',
              children: <VoucherLink id={detail.voucher_id} no={detail.voucher_no} status={detail.voucher_status} />,
            },
            { key: 'maker', label: '制单人', children: detail.maker || '—' },
            { key: 'note', label: '备注', children: detail.note || '—' },
          ]} />
        ) : null}
      </Drawer>
    </div>
  )
}