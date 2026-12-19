import React, { useContext, useEffect, useState } from 'react'
import { App as AntApp, Button, Empty, Space, Table, Tag } from 'antd'
import {
  CheckCircleFilled,
  ExclamationCircleFilled,
  PlusOutlined,
  RightOutlined,
} from '@ant-design/icons'
import { useNavigate } from 'react-router-dom'
import { api, errMsg, fmt } from '../api'
import { AppCtx } from '../context'

const STATUS = {
  draft: { label: '未审核', color: 'default' },
  audited: { label: '已审核入账', color: 'green' },
  posted: { label: '已入账（旧）', color: 'green' },
  void: { label: '作废', color: 'red' },
}

export default function Dashboard() {
  const { period, meta, readOnly } = useContext(AppCtx)
  const [stats, setStats] = useState(null)
  const [chk, setChk] = useState(null)
  const [recent, setRecent] = useState([])
  const nav = useNavigate()
  const { message } = AntApp.useApp()

  useEffect(() => {
    let alive = true
    Promise.all([
      api.stats({ period }),
      api.check({ period }),
      api.vouchers({ size: 6, order: 'desc' }),
    ])
      .then(([s, c, v]) => {
        if (!alive) return
        setStats(s)
        setChk(c)
        setRecent(v.rows)
      })
      .catch((e) => message.error(errMsg(e, '加载失败')))
    return () => { alive = false }
  }, [period, message])

  const st = stats?.counts || {}
  const netProfit = Number(stats?.net_profit || 0)
  const vatCredit = Number(stats?.vat_credit || 0)
  const vatPayable = Number(stats?.vat_payable || 0)
  const cards = [
    {
      title: '资产总计',
      value: stats?.total_assets,
      to: '/reports/bs',
      hint: '资产与负债权益联动核对',
      tone: 'brand',
    },
    {
      title: '本期净利润',
      value: stats?.net_profit,
      to: '/reports/pl',
      hint: '本期损益结果',
      tone: netProfit > 0 ? 'success' : netProfit < 0 ? 'danger' : 'neutral',
    },
    {
      title: '货币资金',
      value: stats?.cash,
      to: '/reports/tb',
      hint: '现金、银行存款及其他货币资金',
      tone: 'brand',
    },
    {
      title: vatCredit > 0 ? '增值税留抵' : '应纳增值税',
      value: vatCredit > 0 ? vatCredit : vatPayable,
      to: '/vat',
      hint: vatCredit > 0 ? '可用于下期继续抵扣' : vatPayable > 0 ? '本期增值税测算结果' : '本期无应纳增值税',
      tone: vatCredit > 0 ? 'warning' : vatPayable > 0 ? 'danger' : 'neutral',
    },
  ]

  const metrics = [
    { label: '应收账款', value: stats?.ar, to: '/aging', hint: '客户欠款' },
    { label: '应付账款', value: stats?.ap, to: '/aging', hint: '欠供应商' },
    { label: '存货', value: stats?.inventory, to: '/reports/tb', hint: '原料、商品及周转材料' },
    { label: '本期收入', value: stats?.revenue, to: '/reports/pl', hint: '主营及其他业务收入' },
    { label: '本期费用', value: stats?.expense, to: '/reports/pl', hint: '税金及附加和期间费用' },
  ]

  const statusOk = chk && chk.ledger_balanced && chk.sheet_balanced && chk.unposted_count === 0
  const statusDetail = !chk
    ? '正在检查账务状态'
    : statusOk
      ? `累计借贷发生额各 ${fmt(chk.debit_total)} 元，资产负债表平衡。`
      : [
          !chk.ledger_balanced ? `借贷差额 ${fmt(chk.debit_total - chk.credit_total)} 元` : '',
          !chk.sheet_balanced ? `报表差额 ${fmt(chk.sheet_diff)} 元` : '',
          chk.unposted_count ? `${chk.unposted_count} 张凭证尚未审核` : '',
        ].filter(Boolean).join('；')

  return (
    <div className="dashboard-page">
      <div className="page-head">
        <div>
          <h1 className="page-title">财务概览</h1>
          <div className="page-desc">{meta.company.name} · {period} · {meta.company.standard}</div>
        </div>
        <Space size={8}>
          <Button onClick={() => nav('/vouchers')}>全部凭证</Button>
          {!readOnly ? (
            <Button type="primary" icon={<PlusOutlined />} onClick={() => nav('/vouchers/new')}>
              录入凭证
            </Button>
          ) : null}
        </Space>
      </div>

      {chk ? (
        <div className={`status-bar ${statusOk ? 'is-ok' : 'is-warn'}`}>
          <span className="status-icon">
            {statusOk ? <CheckCircleFilled /> : <ExclamationCircleFilled />}
          </span>
          <strong>{statusOk ? '账务状态正常' : '账务存在待处理事项'}</strong>
          <span className="status-detail">{statusDetail}</span>
          <span className="status-counts">
            待审 {st.draft ?? 0} · 已入账 {st.booked ?? st.audited ?? 0} · 作废 {st.void ?? 0}
          </span>
        </div>
      ) : null}

      <div className="kpi-band" role="group" aria-label="核心财务指标">
        {cards.map((card) => (
          <button
            type="button"
            key={card.title}
            className={`kpi-cell tone-${card.tone}`}
            onClick={() => nav(card.to)}
          >
            <span className="kpi-top">
              <span className="kpi-label">{card.title}</span>
              <span className="kpi-arrow" aria-hidden="true">↗</span>
            </span>
            <span className="kpi-value">
              {fmt(card.value || 0)}
              <span className="kpi-unit">元</span>
            </span>
            <span className="kpi-foot">{card.hint}</span>
          </button>
        ))}
      </div>

      <div className="dashboard-grid">
        <section className="dash-panel">
          <header className="panel-head">
            <div className="panel-title-group">
              <h2>最近凭证</h2>
              <span>最近 {recent.length} 条</span>
            </div>
            <button type="button" className="panel-link" onClick={() => nav('/vouchers')}>
              全部凭证 <RightOutlined aria-hidden="true" />
            </button>
          </header>
          {recent.length ? (
            <Table
              rowKey="id"
              size="small"
              pagination={false}
              scroll={{ x: 560 }}
              dataSource={recent}
              onRow={(r) => ({ onClick: () => nav(`/vouchers/${r.id}`), style: { cursor: 'pointer' } })}
              columns={[
                { title: '日期', dataIndex: 'date', width: 92, render: (v) => <span className="mono-num">{v}</span> },
                {
                  title: '凭证号', dataIndex: 'no', width: 88,
                  render: (v) => <span className="mono-num">{v}</span>,
                },
                { title: '摘要', dataIndex: 'summary', ellipsis: true },
                {
                  title: '金额', dataIndex: 'amount', width: 122, className: 'num', align: 'right',
                  render: (v) => fmt(v),
                },
                {
                  title: '状态', dataIndex: 'status', width: 96,
                  render: (v) => <Tag color={STATUS[v]?.color}>{STATUS[v]?.label || v}</Tag>,
                },
              ]}
            />
          ) : (
            <div className="panel-empty">
              <Empty
                image={Empty.PRESENTED_IMAGE_SIMPLE}
                description={<span>{readOnly ? '本期还没有凭证' : '本期还没有凭证，先从第一张记账凭证开始'}</span>}
              >
                {!readOnly ? (
                  <Button type="primary" size="small" icon={<PlusOutlined />} onClick={() => nav('/vouchers/new')}>
                    录入第一张凭证
                  </Button>
                ) : null}
              </Empty>
            </div>
          )}
        </section>

        <aside className="dash-panel metrics-panel">
          <header className="panel-head">
            <div className="panel-title-group">
              <h2>关键指标</h2>
              <span>{period}</span>
            </div>
          </header>

          <div className="metric-list">
            {metrics.map((metric) => (
              <button
                type="button"
                key={metric.label}
                className="metric-row"
                title={metric.hint}
                onClick={() => nav(metric.to)}
              >
                <span className="metric-label">{metric.label}</span>
                <span className="metric-value num">{fmt(metric.value || 0)}</span>
              </button>
            ))}
          </div>

          <div className="count-grid" aria-label="凭证状态数量">
            <div><span>待审核</span><b>{st.draft ?? 0}</b></div>
            <div><span>已入账</span><b>{st.booked ?? st.audited ?? 0}</b></div>
            <div><span>作废</span><b>{st.void ?? 0}</b></div>
          </div>

          <div className="quick-actions">
            <button type="button" onClick={() => nav('/reports/tb')}>科目余额表</button>
            <button type="button" onClick={() => nav('/reports/bs')}>资产负债表</button>
            <button type="button" onClick={() => nav('/reports/pl')}>利润表</button>
            <button type="button" onClick={() => nav('/periods')}>期末处理</button>
          </div>
        </aside>
      </div>
    </div>
  )
}