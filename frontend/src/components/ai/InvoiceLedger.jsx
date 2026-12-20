import React, { useCallback, useContext, useEffect, useMemo, useState } from 'react'
import {
  Alert, App as AntApp, Button, Card, DatePicker, Descriptions, Drawer, Empty, Form, Input, InputNumber,
  Modal, Popconfirm, Select, Space, Statistic, Table, Tag,
} from 'antd'
import {
  FileAddOutlined, PlusOutlined, ReloadOutlined, SearchOutlined,
} from '@ant-design/icons'
import { useNavigate, useSearchParams } from 'react-router-dom'
import dayjs from 'dayjs'
import { api, errMsg, fmt } from '../../api'
import { AppCtx } from '../../context'
import useSubmitLock from '../../hooks/useSubmitLock'
import {
  CATEGORY_COLOR, DIRECTION_COLOR, ENTRY_COLOR, INVOICE_STATUS_COLOR, rateText, shortTime,
} from './shared'

const optList = (obj) => Object.entries(obj || {}).map(([value, label]) => ({ value, label }))

export default function InvoiceLedger({ aiMeta }) {
  const { readOnly } = useContext(AppCtx)
  const { message } = AntApp.useApp()
  const navigate = useNavigate()
  const [searchParams, setSearchParams] = useSearchParams()
  const [filters, setFilters] = useState({})
  const [query, setQuery] = useState({ page: 1, size: 20 })
  const [data, setData] = useState({ rows: [], total: 0, summary: {} })
  const [loading, setLoading] = useState(false)
  const [selectedKeys, setSelectedKeys] = useState([])
  const [generating, setGenerating] = useState(false)
  const [detail, setDetail] = useState(null)
  const [detailLoading, setDetailLoading] = useState(false)
  const [editForm] = Form.useForm()
  const [saving, setSaving] = useState(false)
  const [manualOpen, setManualOpen] = useState(false)
  const [manualForm] = Form.useForm()
  const [manualSaving, setManualSaving] = useState(false)
  const [genResult, setGenResult] = useState(null)
  const [generatingOne, setGeneratingOne] = useState(null)
  const generateLock = useSubmitLock(600)
  const saveLock = useSubmitLock()
  const manualLock = useSubmitLock()
  const removeLock = useSubmitLock(500)

  const hasActiveFilters = Object.values(filters || {}).some((v) => v !== undefined && v !== null && v !== '')

  const load = useCallback(async (q = query) => {
    setLoading(true)
    try {
      const params = Object.fromEntries(Object.entries(q).filter(([, v]) => v !== undefined && v !== '' && v !== null))
      const r = await api.aiInvoices(params)
      setData(r)
    } catch (e) {
      message.error(errMsg(e, '加载发票台账失败'))
    } finally {
      setLoading(false)
    }
  }, [message, query])

  useEffect(() => { load(query) }, [query, load])

  const openDetail = useCallback(async (id, syncPeriod = false) => {
    setDetailLoading(true)
    try {
      const d = await api.aiInvoice(id)
      setDetail(d)
      editForm.setFieldsValue({ direction: d.direction, category: d.category, remark: d.remark || '' })
      if (syncPeriod && d.period) {
        setFilters((f) => ({ ...f, period: d.period }))
        setQuery((q) => ({ ...q, period: d.period, page: 1 }))
      }
    } catch (e) {
      message.error(errMsg(e, '加载发票详情失败'))
    } finally {
      setDetailLoading(false)
    }
  }, [editForm, message])

  useEffect(() => {
    const focus = searchParams.get('focus')
    if (focus) {
      openDetail(Number(focus), true)
      setSearchParams({}, { replace: true })
    }
  }, [searchParams, setSearchParams, openDetail])

  const applyFilters = () => {
    setSelectedKeys([])
    setQuery({ ...filters, page: 1, size: query.size })
  }

  const resetFilters = () => {
    const next = {}
    setFilters(next)
    setSelectedKeys([])
    setQuery({ ...next, page: 1, size: query.size })
  }

  const refreshAll = async () => {
    await load()
    if (detail?.id) await openDetail(detail.id)
  }

  const generateOne = (id) => generateLock(async () => {
    setGeneratingOne(id)
    try {
      const draft = await api.aiGenerateInvoiceDraft(id)
      message.success(`已生成凭证草稿 #${draft.id}（规则：${draft.rule_name}）`)
      await refreshAll()
    } catch (e) {
      message.error(errMsg(e, '生成草稿失败'))
    } finally {
      setGeneratingOne(null)
    }
  })

  const generateBatch = () => {
    if (!selectedKeys.length) return
    return generateLock(async () => {
      setGenerating(true)
      try {
        const r = await api.aiGenerateDrafts(selectedKeys)
        setGenResult(r)
        setSelectedKeys([])
        await load()
      } catch (e) {
        message.error(errMsg(e, '批量生成草稿失败'))
      } finally {
        setGenerating(false)
      }
    })
  }

  const removeInvoice = (id) => removeLock(async () => {
    try {
      await api.aiDeleteInvoice(id)
      message.success('发票已删除')
      if (detail?.id === id) setDetail(null)
      await load()
    } catch (e) {
      message.error(errMsg(e, '删除失败'))
    }
  })

  const saveClassification = () => saveLock(async () => {
    if (!detail) return
    try {
      const vals = await editForm.validateFields()
      setSaving(true)
      const updated = await api.aiUpdateInvoice(detail.id, vals)
      message.success('票据分类已更新')
      setDetail(updated)
      await load()
    } catch (e) {
      if (e?.errorFields) return
      message.error(errMsg(e, '保存失败'))
    } finally {
      setSaving(false)
    }
  })

  const submitManual = () => manualLock(async () => {
    try {
      const vals = await manualForm.validateFields()
      setManualSaving(true)
      const payload = {
        ...vals,
        invoice_date: vals.invoice_date.format('YYYY-MM-DD'),
        invoice_code: vals.invoice_code || '',
        amount: Number(vals.amount || 0),
        tax_amount: Number(vals.tax_amount || 0),
        total_amount: Number(vals.total_amount || 0),
      }
      const r = await api.aiCreateInvoice(payload)
      message.success('手工票据已补录到台账')
      setManualOpen(false)
      manualForm.resetFields()
      await load()
      if (r?.id) openDetail(r.id)
    } catch (e) {
      if (e?.errorFields) return
      message.error(errMsg(e, '补录失败'))
    } finally {
      setManualSaving(false)
    }
  })

  const summary = data.summary || {}

  const columns = useMemo(() => [
    {
      title: '开票日期',
      dataIndex: 'invoice_date',
      width: 94,
      render: (v, r) => (
        <div>
          <div className="ai-num">{v}</div>
          <div className="ai-sub">{r.period}</div>
        </div>
      ),
    },
    {
      title: '发票号码 / 种类',
      key: 'num',
      width: 190,
      render: (_, r) => (
        <div>
          <b>{r.invoice_number}</b>
          <div className="ai-sub">
            {r.invoice_type_label}{r.invoice_code ? ` · ${r.invoice_code}` : ' · 数电票'}
          </div>
        </div>
      ),
    },
    {
      title: '销售方',
      dataIndex: 'seller_name',
      ellipsis: true,
      render: (v, r) => (
        <div>
          <div title={v}>{v || '—'}</div>
          {r.seller_tax_no ? <div className="ai-sub">{r.seller_tax_no}</div> : null}
        </div>
      ),
    },
    {
      title: '方向 / 分类',
      key: 'dc',
      width: 134,
      render: (_, r) => (
        <Space size={4} wrap>
          <Tag color={DIRECTION_COLOR[r.direction]}>{r.direction_label}</Tag>
          <Tag color={CATEGORY_COLOR[r.category]}>{r.category_label}</Tag>
        </Space>
      ),
    },
    {
      title: '价税合计',
      dataIndex: 'total_amount',
      width: 120,
      align: 'right',
      render: (v, r) => (
        <div>
          <div className="ai-num ai-strong">{fmt(v)}</div>
          <div className="ai-sub">不含税 {fmt(r.amount)} / 税 {fmt(r.tax_amount)}</div>
        </div>
      ),
    },
    {
      title: '入账状态',
      key: 'entry',
      width: 126,
      render: (_, r) => (
        <div>
          <Space size={4} wrap>
            <Tag color={ENTRY_COLOR[r.entry_status]}>{r.entry_status_label}</Tag>
            {r.invoice_status !== 'normal' ? (
              <Tag color={INVOICE_STATUS_COLOR[r.invoice_status]}>{r.invoice_status_label}</Tag>
            ) : null}
          </Space>
          {r.voucher_id ? (
            <div>
              <Button
                type="link"
                size="small"
                style={{ padding: 0, height: 'auto' }}
                onClick={() => navigate(`/vouchers/${r.voucher_id}`)}
              >
                凭证 {r.voucher_no} →
              </Button>
            </div>
          ) : r.draft_id ? <div className="ai-sub">草稿 #{r.draft_id}</div> : null}
        </div>
      ),
    },
    {
      title: '操作',
      key: 'actions',
      width: 132,
      fixed: 'right',
      render: (_, r) => (
        <Space size={8} wrap>
          <Button type="link" size="small" style={{ padding: 0 }} onClick={() => openDetail(r.id)}>详情</Button>
          {!readOnly && r.can_generate_draft ? (
            <Button
              type="link"
              size="small"
              style={{ padding: 0 }}
              loading={generatingOne === r.id}
              disabled={generating || (generatingOne !== null && generatingOne !== r.id)}
              onClick={() => generateOne(r.id)}
            >
              {r.draft_id ? '重生成草稿' : '生成草稿'}
            </Button>
          ) : null}
          {!readOnly && !r.voucher_id ? (
            <Popconfirm title={`删除发票 ${r.invoice_number}？`} onConfirm={() => removeInvoice(r.id)}>
              <Button type="link" size="small" style={{ padding: 0 }} danger>删除</Button>
            </Popconfirm>
          ) : null}
        </Space>
      ),
    },
  ], [readOnly, detail, openDetail, generating, generatingOne, load])

  const linesColumns = [
    { title: '项目名称', dataIndex: 'item_name', ellipsis: true },
    { title: '规格', dataIndex: 'spec', width: 90, render: (v) => v || '—' },
    { title: '数量', dataIndex: 'qty', width: 76, align: 'right' },
    { title: '单价', dataIndex: 'unit_price', width: 96, align: 'right', render: (v) => fmt(v) },
    { title: '金额', dataIndex: 'amount', width: 100, align: 'right', render: (v) => fmt(v) },
    { title: '税率', dataIndex: 'tax_rate', width: 70, align: 'right', render: rateText },
    { title: '税额', dataIndex: 'tax_amount', width: 100, align: 'right', render: (v) => fmt(v) },
  ]

  const locked = detail && ['voucher_draft', 'booked'].includes(detail.entry_status)

  return (
    <div>
      <div className="ai-toolbar-card">
        <div className="filter-bar ai-ledger-filters">
          <span className="lb">期间</span>
          <Select
            allowClear
            placeholder="全部期间"
            style={{ width: 130 }}
            value={filters.period}
            onChange={(v) => setFilters({ ...filters, period: v })}
            options={(aiMeta?.periods || []).map((p) => ({
              value: p.code,
              label: `${p.code}${p.status === 'closed' ? '（已结账）' : ''}`,
            }))}
          />
          <span className="lb">方向</span>
          <Select
            allowClear
            placeholder="全部"
            style={{ width: 104 }}
            value={filters.direction}
            onChange={(v) => setFilters({ ...filters, direction: v })}
            options={optList(aiMeta?.options?.directions)}
          />
          <span className="lb">分类</span>
          <Select
            allowClear
            placeholder="全部"
            style={{ width: 152 }}
            value={filters.category}
            onChange={(v) => setFilters({ ...filters, category: v })}
            options={optList(aiMeta?.options?.categories)}
          />
          <span className="lb">状态</span>
          <Select
            allowClear
            placeholder="全部"
            style={{ width: 136 }}
            value={filters.entry_status}
            onChange={(v) => setFilters({ ...filters, entry_status: v })}
            options={optList(aiMeta?.options?.entry_statuses)}
          />
          <Input
            allowClear
            prefix={<SearchOutlined />}
            placeholder="发票号 / 代码 / 销售方 / 备注"
            style={{ width: 220 }}
            value={filters.q}
            onChange={(e) => setFilters({ ...filters, q: e.target.value })}
            onPressEnter={applyFilters}
          />
          <Button type="primary" onClick={applyFilters}>查询</Button>
          <Button onClick={resetFilters}>重置</Button>
          {!readOnly ? (
            <Button
              icon={<PlusOutlined />}
              style={{ marginLeft: 'auto' }}
              onClick={() => { manualForm.resetFields(); setManualOpen(true) }}
            >
              手工补录
            </Button>
          ) : null}
          <Button
            icon={<ReloadOutlined />}
            style={{ marginLeft: readOnly ? 'auto' : undefined }}
            onClick={() => load()}
          >
            刷新
          </Button>
        </div>
      </div>

      <div className="ai-stat-grid">
        <div className="ai-stat-card">
          <Statistic title="发票张数（当前筛选）" value={summary.count || 0} suffix="张" />
        </div>
        <div className="ai-stat-card is-blue">
          <Statistic title="价税合计" value={fmt(summary.total_amount || 0)} prefix="¥" />
        </div>
        <div className="ai-stat-card is-green">
          <Statistic title="进项合计" value={fmt(summary.input_total || 0)} prefix="¥" />
        </div>
        <div className="ai-stat-card is-purple">
          <Statistic title="销项合计" value={fmt(summary.output_total || 0)} prefix="¥" />
        </div>
      </div>

      {!readOnly && selectedKeys.length ? (
        <div className="ai-batch-bar">
          <span>已选择 <b>{selectedKeys.length}</b> 张可生成草稿的发票</span>
          <Space>
            <Button size="small" onClick={() => setSelectedKeys([])}>取消选择</Button>
            <Button
              size="small"
              type="primary"
              icon={<FileAddOutlined />}
              loading={generating}
              disabled={generatingOne !== null}
              onClick={generateBatch}
            >
              批量生成凭证草稿
            </Button>
          </Space>
        </div>
      ) : null}

      <Card size="small" bordered={false} className="ai-table-card">
        <Table
          rowKey="id"
          size="small"
          loading={loading}
          columns={columns}
          dataSource={data.rows || []}
          locale={{
            emptyText: (
              <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={hasActiveFilters ? '当前筛选条件下没有发票' : '还没有发票记录'}>
                {hasActiveFilters ? (
                  <Button size="small" onClick={resetFilters}>清空筛选</Button>
                ) : !readOnly ? (
                  <Button size="small" type="primary" onClick={() => navigate('/ai/import')}>去批量导入发票</Button>
                ) : null}
              </Empty>
            ),
          }}
          scroll={{ x: 880 }}
          rowSelection={readOnly ? undefined : {
            selectedRowKeys: selectedKeys,
            onChange: setSelectedKeys,
            getCheckboxProps: (r) => ({ disabled: !r.can_generate_draft, title: r.can_generate_draft ? '' : '仅进项费用票据可生成 AI 草稿' }),
          }}
          pagination={{
            current: query.page,
            pageSize: query.size,
            total: data.total || 0,
            showSizeChanger: true,
            pageSizeOptions: [20, 50, 100],
            showTotal: (t) => `共 ${t} 张发票`,
            onChange: (page, size) => setQuery((q) => ({ ...q, page, size })),
          }}
        />
      </Card>

      <Drawer
        title={detail ? `发票详情 #${detail.id}` : '发票详情'}
        width={760}
        open={!!detail}
        onClose={() => setDetail(null)}
        destroyOnClose
        extra={detail ? (
          <Space>
            {!readOnly && detail.can_generate_draft ? (
              <Button
                type="primary"
                size="small"
                loading={generatingOne === detail.id}
                disabled={generating || (generatingOne !== null && generatingOne !== detail.id)}
                onClick={() => generateOne(detail.id)}
              >
                {detail.draft_id ? '重新生成草稿' : '生成凭证草稿'}
              </Button>
            ) : null}
          </Space>
        ) : null}
      >
        {detailLoading && !detail ? <div className="ai-muted">加载中…</div> : null}
        {detail ? (
          <>
            <Descriptions size="small" column={2} bordered>
              <Descriptions.Item label="发票号码"><b>{detail.invoice_number}</b></Descriptions.Item>
              <Descriptions.Item label="发票种类">
                {detail.invoice_type_label}
                {detail.invoice_status !== 'normal' ? (
                  <Tag color={INVOICE_STATUS_COLOR[detail.invoice_status]} style={{ marginLeft: 6 }}>
                    {detail.invoice_status_label}
                  </Tag>
                ) : null}
              </Descriptions.Item>
              <Descriptions.Item label="发票代码">{detail.invoice_code || '（数电票无代码）'}</Descriptions.Item>
              <Descriptions.Item label="开票日期">{detail.invoice_date}（所属期 {detail.period}）</Descriptions.Item>
              <Descriptions.Item label="销售方" span={2}>
                {detail.seller_name || '—'}{detail.seller_tax_no ? ` · ${detail.seller_tax_no}` : ''}
              </Descriptions.Item>
              <Descriptions.Item label="购买方" span={2}>
                {detail.buyer_name || '—'}{detail.buyer_tax_no ? ` · ${detail.buyer_tax_no}` : ''}
              </Descriptions.Item>
              <Descriptions.Item label="不含税金额">¥ {fmt(detail.amount)}</Descriptions.Item>
              <Descriptions.Item label="税额">¥ {fmt(detail.tax_amount)}</Descriptions.Item>
              <Descriptions.Item label="价税合计">
                <b className="ai-num">¥ {fmt(detail.total_amount)}</b>
              </Descriptions.Item>
              <Descriptions.Item label="来源">
                {detail.source_label}{detail.source_batch_id ? ` · 批次 #${detail.source_batch_id}` : ''}
                {detail.source_intake_id ? ` · 收件箱 #${detail.source_intake_id}` : ''}
              </Descriptions.Item>
              <Descriptions.Item label="入账状态">
                <Tag color={ENTRY_COLOR[detail.entry_status]}>{detail.entry_status_label}</Tag>
                {detail.voucher_id ? (
                  <Button type="link" size="small" onClick={() => { setDetail(null); navigate(`/vouchers/${detail.voucher_id}`) }}>
                    凭证 {detail.voucher_no} →
                  </Button>
                ) : detail.draft_id ? (
                  <Button type="link" size="small" onClick={() => { setDetail(null); navigate(`/ai/drafts?focus=${detail.draft_id}`) }}>
                    草稿 #{detail.draft_id}（{detail.draft_status_label}）→
                  </Button>
                ) : null}
              </Descriptions.Item>
              <Descriptions.Item label="备注" span={2}>{detail.remark || '—'}</Descriptions.Item>
            </Descriptions>

            {(detail.warnings || []).length ? (
              <Alert
                type="warning"
                showIcon
                style={{ marginTop: 12 }}
                message="系统提示"
                description={(
                  <ul className="ai-tight-list">
                    {detail.warnings.map((w, i) => <li key={i}>{w}</li>)}
                  </ul>
                )}
              />
            ) : null}

            <div className="ai-drawer-section-title">票据分类</div>
            {locked ? (
              <Alert
                type="info"
                showIcon
                message="该发票已关联凭证，方向与分类已锁定；如需调整，请先在凭证页反审核或删除凭证。"
              />
            ) : (
              <div className="ai-classify-form">
                <Form form={editForm} layout="inline" disabled={readOnly}>
                  <Form.Item label="进销项" name="direction" rules={[{ required: true }]}>
                    <Select style={{ width: 116 }} options={optList(aiMeta?.options?.directions)} />
                  </Form.Item>
                  <Form.Item label="分类" name="category" rules={[{ required: true }]}>
                    <Select style={{ width: 168 }} options={optList(aiMeta?.options?.categories)} />
                  </Form.Item>
                  <Form.Item label="备注" name="remark">
                    <Input style={{ width: 210 }} maxLength={300} placeholder="可选" />
                  </Form.Item>
                  {!readOnly ? (
                    <Form.Item>
                      <Button type="primary" loading={saving} onClick={saveClassification}>保存分类</Button>
                    </Form.Item>
                  ) : null}
                </Form>
              </div>
            )}

            {(detail.lines || []).length ? (
              <>
                <div className="ai-drawer-section-title">发票明细（{detail.lines.length}）</div>
                <Table
                  rowKey="id"
                  size="small"
                  pagination={false}
                  columns={linesColumns}
                  dataSource={detail.lines}
                  scroll={{ x: 680 }}
                />
              </>
            ) : null}

            {(detail.attachments || []).length ? (
              <>
                <div className="ai-drawer-section-title">原始附件（{detail.attachments.length}）</div>
                <Space direction="vertical" size={4} style={{ width: '100%' }}>
                  {detail.attachments.map((a) => (
                    <div key={a.id} className="ai-attachment-row">
                      <span>{a.filename}</span>
                      <span className="ai-sub">{a.mime || '未知类型'} · {shortTime(a.created_at)} · SHA {String(a.sha256 || '').slice(0, 12)}…</span>
                    </div>
                  ))}
                </Space>
              </>
            ) : null}
          </>
        ) : null}
      </Drawer>

      <Modal
        title="手工补录发票"
        open={manualOpen}
        onCancel={() => setManualOpen(false)}
        onOk={submitManual}
        confirmLoading={manualSaving}
        okText="补录到台账"
        width={680}
      >
        <Form
          form={manualForm}
          layout="vertical"
          initialValues={{
            invoice_type: 'normal', direction: 'input', category: 'expense', invoice_status: 'normal',
          }}
        >
          <div className="ai-form-grid">
            <Form.Item label="发票种类" name="invoice_type" rules={[{ required: true }]}>
              <Select options={optList(aiMeta?.options?.invoice_types)} />
            </Form.Item>
            <Form.Item label="开票日期" name="invoice_date" rules={[{ required: true, message: '请选择开票日期' }]}>
              <DatePicker style={{ width: '100%' }} />
            </Form.Item>
            <Form.Item label="发票代码（数电票可空）" name="invoice_code">
              <Input maxLength={30} />
            </Form.Item>
            <Form.Item label="发票号码" name="invoice_number" rules={[{ required: true, message: '请输入发票号码' }]}>
              <Input maxLength={40} />
            </Form.Item>
            <Form.Item label="进销项" name="direction" rules={[{ required: true }]}>
              <Select options={optList(aiMeta?.options?.directions)} />
            </Form.Item>
            <Form.Item label="票据分类" name="category" rules={[{ required: true }]}>
              <Select options={optList(aiMeta?.options?.categories)} />
            </Form.Item>
            <Form.Item label="销售方名称" name="seller_name">
              <Input maxLength={120} />
            </Form.Item>
            <Form.Item label="销售方税号" name="seller_tax_no">
              <Input maxLength={30} />
            </Form.Item>
            <Form.Item label="购买方名称" name="buyer_name">
              <Input maxLength={120} />
            </Form.Item>
            <Form.Item label="购买方税号" name="buyer_tax_no">
              <Input maxLength={30} />
            </Form.Item>
            <Form.Item label="不含税金额" name="amount">
              <InputNumber style={{ width: '100%' }} min={0} precision={2} placeholder="0.00" />
            </Form.Item>
            <Form.Item label="税额" name="tax_amount">
              <InputNumber style={{ width: '100%' }} min={0} precision={2} placeholder="0.00" />
            </Form.Item>
            <Form.Item label="价税合计（可自动补算）" name="total_amount">
              <InputNumber style={{ width: '100%' }} min={0} precision={2} placeholder="0.00" />
            </Form.Item>
            <Form.Item label="备注" name="remark">
              <Input maxLength={300} />
            </Form.Item>
          </div>
        </Form>
      </Modal>

      <Modal
        title="批量生成草稿结果"
        open={!!genResult}
        onCancel={() => setGenResult(null)}
        footer={<Button type="primary" onClick={() => setGenResult(null)}>知道了</Button>}
      >
        {genResult ? (
          <>
            <Alert
              type={genResult.skipped_count ? 'warning' : 'success'}
              showIcon
              message={`成功生成 ${genResult.generated_count} 张草稿，跳过 ${genResult.skipped_count} 张`}
            />
            {genResult.generated?.length ? (
              <div style={{ marginTop: 12 }}>
                <div className="ai-sub">已生成草稿：</div>
                <Space wrap style={{ marginTop: 6 }}>
                  {genResult.generated.map((g) => (
                    <Tag key={g.draft_id} color="blue">发票 #{g.invoice_id} → 草稿 #{g.draft_id}（{g.rule_name}）</Tag>
                  ))}
                </Space>
              </div>
            ) : null}
            {genResult.skipped?.length ? (
              <div style={{ marginTop: 12 }}>
                <div className="ai-sub">跳过原因：</div>
                <ul className="ai-tight-list">
                  {genResult.skipped.map((s) => <li key={s.invoice_id}>发票 #{s.invoice_id}：{s.reason}</li>)}
                </ul>
              </div>
            ) : null}
            <div style={{ textAlign: 'right', marginTop: 14 }}>
              <Button type="link" onClick={() => { setGenResult(null); navigate('/ai/drafts') }}>
                前往凭证草稿核对 →
              </Button>
            </div>
          </>
        ) : null}
      </Modal>
    </div>
  )
}