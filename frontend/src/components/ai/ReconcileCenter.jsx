import React, { useCallback, useContext, useEffect, useState } from 'react'
import {
  Alert, App as AntApp, Button, Card, Empty, Select, Space, Spin, Statistic, Table, Tag,
} from 'antd'
import { ReloadOutlined } from '@ant-design/icons'
import { useNavigate } from 'react-router-dom'
import { api, errMsg, fmt } from '../../api'
import { AppCtx } from '../../context'
import { CATEGORY_COLOR, DIRECTION_COLOR, ENTRY_COLOR } from './shared'

const ISSUE_TYPE = { error: 'error', warning: 'warning', info: 'info', ok: 'success' }

export default function ReconcileCenter({ aiMeta }) {
  const { period } = useContext(AppCtx)
  const { message } = AntApp.useApp()
  const navigate = useNavigate()
  const [curPeriod, setCurPeriod] = useState(period || '')
  const [data, setData] = useState(null)
  const [loading, setLoading] = useState(false)

  useEffect(() => {
    if (period) setCurPeriod(period)
  }, [period])

  const load = useCallback(async (p) => {
    if (!p) return
    setLoading(true)
    try {
      setData(await api.aiReconcile(p))
    } catch (e) {
      message.error(errMsg(e, '加载核对结果失败'))
      setData(null)
    } finally {
      setLoading(false)
    }
  }, [message])

  useEffect(() => { load(curPeriod) }, [curPeriod, load])

  const unbookedColumns = [
    {
      title: '发票号码 / 日期',
      key: 'inv',
      width: 200,
      render: (_, r) => (
        <div>
          <b>{r.invoice_number}</b>
          <div className="ai-sub">{r.invoice_date} · {r.invoice_type_label}</div>
        </div>
      ),
    },
    { title: '销售方', dataIndex: 'seller_name', ellipsis: true, render: (v) => v || '—' },
    {
      title: '方向 / 分类',
      key: 'dc',
      width: 150,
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
      width: 110,
      align: 'right',
      render: (v) => <span className="ai-num">{fmt(v)}</span>,
    },
    {
      title: '状态',
      key: 'st',
      width: 122,
      render: (_, r) => <Tag color={ENTRY_COLOR[r.entry_status]}>{r.entry_status_label}</Tag>,
    },
    {
      title: '下一步',
      key: 'next',
      width: 150,
      render: (_, r) => (
        <Space size={2} wrap>
          <Button type="link" size="small" style={{ padding: 0 }} onClick={() => navigate(`/ai/invoices?focus=${r.id}`)}>
            查看发票
          </Button>
          {r.entry_status === 'draft_ready' && r.draft_id ? (
            <Button type="link" size="small" style={{ padding: 0 }} onClick={() => navigate(`/ai/drafts?focus=${r.draft_id}`)}>
              确认草稿
            </Button>
          ) : null}
        </Space>
      ),
    },
  ]

  const mismatchColumns = [
    { title: '发票号', dataIndex: 'invoice_number' },
    { title: '关联凭证', dataIndex: 'voucher_no', width: 100 },
    { title: '发票金额', dataIndex: 'invoice_total', width: 110, align: 'right', render: (v) => fmt(v) },
    { title: '凭证借方合计', dataIndex: 'voucher_total', width: 130, align: 'right', render: (v) => fmt(v) },
    { title: '差额', dataIndex: 'diff', width: 100, align: 'right', render: (v) => <span style={{ color: 'var(--danger)' }}>{fmt(v)}</span> },
  ]

  return (
    <div>
      <div className="filter-bar ai-toolbar-card">
        <span className="lb">核对期间</span>
        <Select
          style={{ width: 160 }}
          value={curPeriod || undefined}
          placeholder="选择期间"
          onChange={setCurPeriod}
          options={(aiMeta?.periods || []).map((p) => ({
            value: p.code,
            label: `${p.code}${p.status === 'closed' ? '（已结账）' : ''}`,
          }))}
        />
        <Button icon={<ReloadOutlined />} onClick={() => load(curPeriod)} loading={loading}>刷新核对</Button>
        <div style={{ flex: 1 }} />
        <span className="ai-muted">
          「已入账」由关联凭证审核状态自动派生，不接受手工勾选
        </span>
      </div>

      {loading && !data ? (
        <Card size="small" bordered={false}><div style={{ padding: 40, textAlign: 'center' }}><Spin /></div></Card>
      ) : null}

      {data ? (
        <>
          <div className="ai-stat-grid">
            <div className="ai-stat-card">
              <Statistic title="发票台账（有效票据）" value={data.ledger.count} suffix="张" />
              <div className="ai-stat-sub">价税合计 ¥ {fmt(data.ledger.total)}</div>
              {data.void_count ? <div className="ai-stat-sub">另有作废 {data.void_count} 张未计入</div> : null}
            </div>
            <div className="ai-stat-card is-green">
              <Statistic title="已入账" value={data.booked.count} suffix="张" />
              <div className="ai-stat-sub">价税合计 ¥ {fmt(data.booked.total)}</div>
            </div>
            <div className="ai-stat-card is-blue">
              <Statistic title="凭证待审核" value={data.voucher_draft.count} suffix="张" />
              <div className="ai-stat-sub">价税合计 ¥ {fmt(data.voucher_draft.total)}</div>
            </div>
            <div className="ai-stat-card is-gold">
              <Statistic title="未生成凭证" value={data.unbooked.count} suffix="张" />
              <div className="ai-stat-sub">价税合计 ¥ {fmt(data.unbooked.total)}</div>
              <div className="ai-stat-sub">其中草稿待确认 {data.draft_ready.count} 张（¥ {fmt(data.draft_ready.total)}）</div>
            </div>
          </div>

          <Space direction="vertical" size={8} style={{ width: '100%', marginBottom: 14 }}>
            {(data.issues || []).map((it, i) => (
              <Alert
                key={i}
                type={ISSUE_TYPE[it.level] || 'info'}
                showIcon
                message={it.message}
              />
            ))}
          </Space>

          {data.mismatches?.length ? (
            <Card size="small" title="金额不一致明细" className="ai-section-card">
              <Table
                rowKey={(r) => `${r.invoice_id}-${r.voucher_id}`}
                size="small"
                pagination={false}
                columns={mismatchColumns}
                dataSource={data.mismatches}
              />
            </Card>
          ) : null}

          <Card
            size="small"
            title={`待处理发票（${data.unbooked.count}）`}
            extra={<span className="ai-muted">最多展示前 50 张，完整列表请到发票台账筛选</span>}
          >
            {data.unbooked_rows?.length ? (
              <Table
                rowKey="id"
                size="small"
                columns={unbookedColumns}
                dataSource={data.unbooked_rows}
                pagination={{ pageSize: 10, showSizeChanger: false }}
                scroll={{ x: 880 }}
              />
            ) : (
              <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="本期没有未生成凭证的发票" />
            )}
          </Card>

          <div className="ai-reconcile-note">
            <b>核对口径：</b>
            发票台账按开票日期所属期间归集；作废发票不计入有效台账；一张发票仅允许关联一张有效凭证；
            凭证删除或作废后自动解除关联，发票回到「未生成凭证」并可重新生成草稿。
          </div>
        </>
      ) : null}

      {!data && !loading ? (
        <Card size="small" bordered={false}><Empty description="请选择期间后查看核对结果" /></Card>
      ) : null}
    </div>
  )
}