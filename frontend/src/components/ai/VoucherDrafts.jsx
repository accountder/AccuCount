import React, { useCallback, useContext, useEffect, useState } from 'react'
import {
  Alert, App as AntApp, Button, Card, DatePicker, Descriptions, Drawer, Input, Select, Space, Table, Tag, Tooltip,
} from 'antd'
import { CheckCircleOutlined, ReloadOutlined, SearchOutlined } from '@ant-design/icons'
import { useNavigate, useSearchParams } from 'react-router-dom'
import dayjs from 'dayjs'
import { api, errMsg, fmt } from '../../api'
import { AppCtx } from '../../context'
import useSubmitLock from '../../hooks/useSubmitLock'
import { DRAFT_COLOR, rateText, shortTime } from './shared'

const VOUCHER_STATUS = { draft: '待审核', audited: '已审核', posted: '已记账', void: '已作废' }

export default function VoucherDrafts({ aiMeta }) {
  const { readOnly } = useContext(AppCtx)
  const { message } = AntApp.useApp()
  const navigate = useNavigate()
  const [searchParams, setSearchParams] = useSearchParams()
  const [filters, setFilters] = useState({ status: 'pending' })
  const [query, setQuery] = useState({ status: 'pending', page: 1, size: 20 })
  const [data, setData] = useState({ rows: [], total: 0 })
  const [loading, setLoading] = useState(false)
  const [detail, setDetail] = useState(null)
  const [detailLoading, setDetailLoading] = useState(false)
  const [vdate, setVdate] = useState(null)
  const [confirming, setConfirming] = useState(false)
  const confirmLock = useSubmitLock(700)

  const load = useCallback(async (q = query) => {
    setLoading(true)
    try {
      const params = Object.fromEntries(Object.entries(q).filter(([, v]) => v !== undefined && v !== '' && v !== null))
      const r = await api.aiDrafts(params)
      setData(r)
    } catch (e) {
      message.error(errMsg(e, '加载凭证草稿失败'))
    } finally {
      setLoading(false)
    }
  }, [message, query])

  useEffect(() => { load(query) }, [query, load])

  const openDetail = useCallback(async (id) => {
    setDetailLoading(true)
    try {
      const d = await api.aiDraft(id)
      setDetail(d)
      setVdate(d.invoice?.invoice_date ? dayjs(d.invoice.invoice_date) : dayjs())
    } catch (e) {
      message.error(errMsg(e, '加载草稿详情失败'))
    } finally {
      setDetailLoading(false)
    }
  }, [message])

  useEffect(() => {
    const focus = searchParams.get('focus')
    if (focus) {
      openDetail(Number(focus))
      setSearchParams({}, { replace: true })
    }
  }, [searchParams, setSearchParams, openDetail])

  const apply = () => setQuery({ ...filters, page: 1, size: query.size })

  const confirmDraft = () => confirmLock(async () => {
    if (!detail) return
    setConfirming(true)
    try {
      const r = await api.aiConfirmDraft(detail.id, { vdate: vdate ? vdate.format('YYYY-MM-DD') : undefined })
      setDetail(r.draft)
      const v = r.voucher
      message.success(`已生成凭证 ${v.word}-${String(v.seq).padStart(4, '0')}，请到凭证页审核入账`)
      await load()
    } catch (e) {
      message.error(errMsg(e, '确认草稿失败'))
    } finally {
      setConfirming(false)
    }
  })

  const columns = [
    { title: '草稿', dataIndex: 'id', width: 52, render: (v) => `#${v}` },
    {
      title: '发票',
      key: 'invoice',
      width: 196,
      render: (_, r) => (
        <div>
          <b>{r.invoice?.invoice_number || '—'}</b>
          <div
            className="ai-sub"
            title={`${r.invoice?.invoice_date || ''} · ${r.invoice?.seller_name || '—'}`}
            style={{ whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}
          >
            {r.invoice?.invoice_date} · {r.invoice?.seller_name || '—'}
          </div>
        </div>
      ),
    },
    {
      title: '匹配规则 / 置信度',
      key: 'rule',
      render: (_, r) => (
        <div>
          <div>{r.rule_name || '—'}</div>
          <div className="ai-sub">
            置信度 {r.confidence}%{(r.warnings || []).length ? ` · ${r.warnings.length} 条提示` : ''}
          </div>
        </div>
      ),
    },
    {
      title: '借贷金额',
      dataIndex: 'total_debit',
      width: 102,
      align: 'right',
      render: (v) => <span className="ai-num ai-strong">{fmt(v)}</span>,
    },
    {
      title: '状态',
      dataIndex: 'status',
      width: 86,
      render: (v, r) => <Tag color={DRAFT_COLOR[v]}>{r.status_label || v}</Tag>,
    },
    {
      title: '关联凭证',
      key: 'voucher',
      width: 128,
      render: (_, r) => (r.voucher_id ? (
        <div>
          <Button
            type="link"
            size="small"
            style={{ padding: 0 }}
            onClick={() => navigate(`/vouchers/${r.voucher_id}`)}
          >
            {r.voucher_no} →
          </Button>
          <div className="ai-sub">{VOUCHER_STATUS[r.voucher_status] || r.voucher_status || '待审核'}</div>
        </div>
      ) : <span className="ai-muted">未生成</span>),
    },
    { title: '创建时间', dataIndex: 'created_at', width: 140, render: shortTime },
    {
      title: '操作',
      key: 'actions',
      width: 88,
      fixed: 'right',
      render: (_, r) => (
        <Button type="link" size="small" style={{ padding: 0 }} onClick={() => openDetail(r.id)}>
          {r.status === 'pending' ? '查看 / 确认' : '查看'}
        </Button>
      ),
    },
  ]

  const lineColumns = [
    { title: '摘要', dataIndex: 'summary', ellipsis: true },
    {
      title: '会计科目',
      key: 'account',
      width: 190,
      render: (_, l) => (
        <div>
          <div>{l.account_code} {l.account_name}</div>
          {l.aux_name ? <div className="ai-sub">{l.aux_type || '辅助'}：{l.aux_name}</div> : null}
        </div>
      ),
    },
    { title: '借方', dataIndex: 'debit', width: 104, align: 'right', render: (v) => (Number(v) ? fmt(v) : '') },
    { title: '贷方', dataIndex: 'credit', width: 104, align: 'right', render: (v) => (Number(v) ? fmt(v) : '') },
    { title: '税率', dataIndex: 'tax_rate', width: 64, align: 'right', render: (v) => (Number(v) ? rateText(v) : '—') },
  ]

  const canConfirm = detail && detail.status === 'pending' && !readOnly

  return (
    <div>
      <Alert
        type="info"
        showIcon
        style={{ marginBottom: 12 }}
        message="凭证草稿不会直接记账：确认后先生成「待审核」凭证，仍需在凭证页审核，发票才会变为「已入账」。"
      />
      <div className="filter-bar ai-toolbar-card">
        <span className="lb">状态</span>
        <Select
          allowClear
          placeholder="全部状态"
          style={{ width: 132 }}
          value={filters.status}
          onChange={(v) => setFilters({ ...filters, status: v })}
          options={[
            { value: 'pending', label: '待确认' },
            { value: 'confirmed', label: '已确认' },
            { value: 'cancelled', label: '已失效' },
          ]}
        />
        <span className="lb">期间</span>
        <Select
          allowClear
          placeholder="全部期间"
          style={{ width: 130 }}
          value={filters.period}
          onChange={(v) => setFilters({ ...filters, period: v })}
          options={(aiMeta?.periods || []).map((p) => ({ value: p.code, label: p.code }))}
        />
        <Input
          allowClear
          prefix={<SearchOutlined />}
          placeholder="发票号 / 销售方 / 规则名"
          style={{ width: 240 }}
          value={filters.q}
          onChange={(e) => setFilters({ ...filters, q: e.target.value })}
          onPressEnter={apply}
        />
        <Button type="primary" onClick={apply}>查询</Button>
        <Button onClick={() => { setFilters({ status: 'pending' }); setQuery({ status: 'pending', page: 1, size: query.size }) }}>
          重置
        </Button>
        <div style={{ flex: 1 }} />
        <Button icon={<ReloadOutlined />} onClick={() => load()}>刷新</Button>
      </div>

      <Card size="small" bordered={false} className="ai-table-card">
        <Table
          rowKey="id"
          size="small"
          loading={loading}
          columns={columns}
          dataSource={data.rows || []}
          scroll={{ x: 940 }}
          pagination={{
            current: query.page,
            pageSize: query.size,
            total: data.total || 0,
            showSizeChanger: true,
            pageSizeOptions: [20, 50, 100],
            showTotal: (t) => `共 ${t} 张草稿`,
            onChange: (page, size) => setQuery((q) => ({ ...q, page, size })),
          }}
        />
      </Card>

      <Drawer
        title={detail ? `凭证草稿 #${detail.id} · ${detail.status_label || detail.status}` : '凭证草稿详情'}
        width={800}
        open={!!detail}
        onClose={() => setDetail(null)}
        extra={detail ? (
          <Tag color={DRAFT_COLOR[detail.status]}>{detail.status_label || detail.status}</Tag>
        ) : null}
        footer={detail ? (
          <div className="ai-drawer-footer">
            <div>
              {canConfirm ? (
                <Space>
                  <span className="ai-muted">记账日期</span>
                  <DatePicker value={vdate} onChange={setVdate} allowClear={false} style={{ width: 140 }} />
                </Space>
              ) : detail.voucher_id ? (
                <Space>
                  <CheckCircleOutlined style={{ color: 'var(--success)' }} />
                  <span>已生成凭证 {detail.voucher_no}（{VOUCHER_STATUS[detail.voucher_status] || detail.voucher_status || '待审核'}）</span>
                </Space>
              ) : (
                <span className="ai-muted">{detail.status === 'cancelled' ? '该草稿已失效，请到发票台账重新生成。' : '已确认'}</span>
              )}
            </div>
            <Space>
              {detail.voucher_id ? (
                <Button onClick={() => { setDetail(null); navigate(`/vouchers/${detail.voucher_id}`) }}>
                  查看凭证
                </Button>
              ) : null}
              {canConfirm ? (
                <Tooltip title="生成待审核凭证，不会直接记账">
                  <Button type="primary" icon={<CheckCircleOutlined />} loading={confirming} onClick={confirmDraft}>
                    确认生成凭证
                  </Button>
                </Tooltip>
              ) : null}
            </Space>
          </div>
        ) : null}
      >
        {detailLoading && !detail ? <div className="ai-muted">加载中…</div> : null}
        {detail ? (
          <>
            <Descriptions size="small" column={2} bordered>
              <Descriptions.Item label="规则">{detail.rule_name || '—'}</Descriptions.Item>
              <Descriptions.Item label="置信度">{detail.confidence}%</Descriptions.Item>
              <Descriptions.Item label="发票号码">{detail.invoice?.invoice_number || '—'}</Descriptions.Item>
              <Descriptions.Item label="开票日期">{detail.invoice?.invoice_date || '—'}</Descriptions.Item>
              <Descriptions.Item label="销售方" span={2}>{detail.invoice?.seller_name || '—'}</Descriptions.Item>
              <Descriptions.Item label="价税合计">
                <b className="ai-num">¥ {fmt(detail.invoice?.total_amount || 0)}</b>
              </Descriptions.Item>
              <Descriptions.Item label="借贷合计">
                <span className="ai-num">借 {fmt(detail.total_debit)} / 贷 {fmt(detail.total_credit)}</span>
              </Descriptions.Item>
              <Descriptions.Item label="创建时间">{shortTime(detail.created_at)}</Descriptions.Item>
              <Descriptions.Item label="确认信息">
                {detail.confirmed_at ? `${detail.confirmed_by || '—'} · ${shortTime(detail.confirmed_at)}` : '未确认'}
              </Descriptions.Item>
              {detail.voucher_id ? (
                <Descriptions.Item label="关联凭证" span={2}>
                  <Button type="link" size="small" style={{ padding: 0 }} onClick={() => navigate(`/vouchers/${detail.voucher_id}`)}>
                    {detail.voucher_no}（{VOUCHER_STATUS[detail.voucher_status] || detail.voucher_status}）→
                  </Button>
                </Descriptions.Item>
              ) : null}
            </Descriptions>

            {(detail.warnings || []).length ? (
              <Alert
                type="warning"
                showIcon
                style={{ marginTop: 12 }}
                message="需要人工确认的提示"
                description={(
                  <ul className="ai-tight-list">
                    {detail.warnings.map((w, i) => <li key={i}>{w}</li>)}
                  </ul>
                )}
              />
            ) : null}

            <div className="ai-drawer-section-title">建议分录</div>
            <Table
              rowKey="id"
              size="small"
              pagination={false}
              columns={lineColumns}
              dataSource={detail.lines || []}
              summary={() => (
                <Table.Summary.Row>
                  <Table.Summary.Cell index={0} colSpan={2}><b>合计</b></Table.Summary.Cell>
                  <Table.Summary.Cell index={2} align="right"><b className="ai-num">{fmt(detail.total_debit)}</b></Table.Summary.Cell>
                  <Table.Summary.Cell index={3} align="right"><b className="ai-num">{fmt(detail.total_credit)}</b></Table.Summary.Cell>
                  <Table.Summary.Cell index={4} />
                </Table.Summary.Row>
              )}
            />
            <div className="ai-muted" style={{ marginTop: 8, fontSize: 12 }}>
              确认后将调用现有凭证编号规则生成一张「待审核」凭证；审核后由凭证状态自动回写发票为已入账。
            </div>
          </>
        ) : null}
      </Drawer>
    </div>
  )
}