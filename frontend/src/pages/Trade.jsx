import React, { useContext, useEffect, useMemo, useState } from 'react'
import { App as AntApp, Button, Card, Space, Spin, Tabs, Tag } from 'antd'
import {
  AccountBookOutlined,
  CarryOutOutlined,
  FileDoneOutlined,
  ReloadOutlined,
  WalletOutlined,
} from '@ant-design/icons'
import { api, errMsg } from '../api'
import { AppCtx } from '../context'
import useSubmitLock from '../hooks/useSubmitLock'
import TradeOrders from '../components/trade/TradeOrders'
import TradeEntries from '../components/trade/TradeEntries'
import TradeInvoices from '../components/trade/TradeInvoices'
import TradePayments from '../components/trade/TradePayments'
import TradeReturns from '../components/trade/TradeReturns'
import TradeRedInvoices from '../components/trade/TradeRedInvoices'

const SOURCE_HINT = {
  purchase: '采购订单 → 采购入库（暂估）→ 采购发票（冲暂估 / 进项税 / 价差）→ 付款；退货按原入库单下推。',
  sales: '销售订单 → 销售发货（结转成本）→ 销售发票（收入 / 销项税）→ 收款；退货按原发货单下推。',
}

function FlowBar({ kind }) {
  const steps = kind === 'purchase'
    ? [
      { icon: <FileDoneOutlined />, title: '采购订单', desc: '约定数量与价格，不产生凭证' },
      { icon: <CarryOutOutlined />, title: '采购入库', desc: '暂估入库 · 借存货 / 贷应付' },
      { icon: <AccountBookOutlined />, title: '采购发票', desc: '冲暂估 · 确认进项税与价差' },
      { icon: <WalletOutlined />, title: '付款单', desc: '借应付账款 / 贷银行存款' },
    ]
    : [
      { icon: <FileDoneOutlined />, title: '销售订单', desc: '约定数量与价格，不产生凭证' },
      { icon: <CarryOutOutlined />, title: '销售发货', desc: '结转成本 · 借主营成本 / 贷存货' },
      { icon: <AccountBookOutlined />, title: '销售发票', desc: '确认收入 · 销项税 / 应收' },
      { icon: <WalletOutlined />, title: '收款单', desc: '借银行存款 / 贷应收账款' },
    ]
  return (
    <div className="trade-flow">
      {steps.map((s, i) => (
        <React.Fragment key={s.title}>
          <div className="trade-flow-step">
            <span className="trade-flow-icon">{s.icon}</span>
            <div>
              <b>{s.title}</b>
              <span>{s.desc}</span>
            </div>
          </div>
          {i < steps.length - 1 ? <span className="trade-flow-arrow">→</span> : null}
        </React.Fragment>
      ))}
    </div>
  )
}

export default function Trade({ kind }) {
  const { meta, period, readOnly } = useContext(AppCtx)
  const { message } = AntApp.useApp()
  const actionLock = useSubmitLock(700)
  const [tm, setTm] = useState(null)
  const [loading, setLoading] = useState(true)
  const [refreshing, setRefreshing] = useState(false)
  const [tab, setTab] = useState('orders')
  const [paymentPrefill, setPaymentPrefill] = useState(null)
  const [redPrefill, setRedPrefill] = useState(null)
  const isPurchase = kind === 'purchase'

  const fetchMeta = async () => {
    const m = await api.tradeMeta()
    return { ...m, periods: meta?.periods || [] }
  }

  useEffect(() => {
    setTab('orders')
    setTm(null)
    setLoading(true)
    fetchMeta()
      .then(setTm)
      .catch((e) => message.error(errMsg(e, '加载购销基础档案失败')))
      .finally(() => setLoading(false))
  }, [kind])

  const reload = async () => {
    setRefreshing(true)
    try {
      setTm(await fetchMeta())
    } catch (e) {
      message.error(errMsg(e, '刷新购销档案失败'))
    } finally {
      setRefreshing(false)
    }
  }

  // 从其他页面/窗口返回时静默刷新档案，避免新建的供应商/存货/仓库在单据里选不到
  useEffect(() => {
    const onFocus = () => {
      fetchMeta().then(setTm).catch(() => {})
    }
    window.addEventListener('focus', onFocus)
    return () => window.removeEventListener('focus', onFocus)
  }, [kind, meta?.periods])

  const openPaymentForInvoice = (invoice) => {
    setPaymentPrefill({
      kind,
      invoice_id: invoice.id,
      partner_id: invoice.partner_id,
      amount: invoice.unpaid_amount,
      nonce: Date.now(),
    })
    setTab('payments')
  }

  const openRedForInvoice = (invoice) => actionLock(async () => {
    try {
      const red = await api.tradeInvoiceToRed(invoice.id, {})
      message.success(`已按原发票 ${invoice.doc_no} 下推红字发票草稿 ${red.doc_no}`)
      setRedPrefill({ redId: red.id, nonce: Date.now() })
      setTab('reds')
    } catch (e) {
      message.error(errMsg(e))
    }
  })

  const pageTitle = isPurchase ? '采购管理' : '销售管理'
  const pageDesc = isPurchase
    ? '采购订单 / 采购入库（暂估）/ 采购发票（冲暂估、进项税、价差）/ 付款单 / 采购退货'
    : '销售订单 / 销售发货（结转成本）/ 销售发票（收入、销项税）/ 收款单 / 销售退货'

  const missingBase = tm && (!tm.items?.length || !tm.warehouses?.length)
  const company = meta?.company

  return (
    <div>
      <div className="page-head">
        <div>
          <h1 className="page-title">{pageTitle}</h1>
          <div className="page-desc">
            {pageDesc}
            {company?.name ? ` · ${company.name}` : ''}
          </div>
        </div>
        <Space wrap>
          {tm?.company?.taxpayer_type_label ? (
            <Tag color={tm.company.taxpayer_type === 'general' ? 'blue' : 'cyan'}>{tm.company.taxpayer_type_label}</Tag>
          ) : null}
          {tm?.taxpayer_type ? (
            <Tag>默认税率 {(tm.tax_rates || []).find((r) => r.value === tm.default_tax_rate)?.label || '—'}</Tag>
          ) : null}
          <Button size="small" icon={<ReloadOutlined />} loading={refreshing} onClick={reload}>刷新档案</Button>
        </Space>
      </div>

      <FlowBar kind={kind} />

      {missingBase ? (
        <div className="trade-base-warning">
          尚未维护{!tm.items?.length ? '「存货档案」' : ''}{!tm.items?.length && !tm.warehouses?.length ? '和' : ''}{!tm.warehouses?.length ? '「仓库」' : ''}
          ：可直接在单据的存货 / 仓库下拉底部点击「新增」即时建档，也可以到「库存管理」统一维护。
        </div>
      ) : null}

      <Card size="small" bordered={false}>
        {loading || !tm ? (
          <div style={{ padding: 48, textAlign: 'center' }}><Spin /></div>
        ) : (
          <Tabs
            size="small"
            activeKey={tab}
            onChange={setTab}
            destroyInactiveTabPane
            items={[
              {
                key: 'orders',
                label: isPurchase ? '采购订单' : '销售订单',
                children: <TradeOrders kind={kind} tm={tm} onGoTab={setTab} reloadMeta={reload} />,
              },
              {
                key: 'entries',
                label: isPurchase ? '采购入库' : '销售发货',
                children: <TradeEntries kind={kind} tm={tm} onGoTab={setTab} reloadMeta={reload} />,
              },
              {
                key: 'invoices',
                label: isPurchase ? '采购发票' : '销售发票',
                children: (
                  <TradeInvoices
                    kind={kind} tm={tm} onGoTab={setTab}
                    onPayInvoice={openPaymentForInvoice} onRedInvoice={openRedForInvoice} reloadMeta={reload}
                  />
                ),
              },
              {
                key: 'reds',
                label: '红字发票',
                children: (
                  <TradeRedInvoices
                    kind={kind} tm={tm}
                    prefill={redPrefill}
                    onPrefillConsumed={() => setRedPrefill(null)}
                    reloadMeta={reload}
                  />
                ),
              },
              {
                key: 'payments',
                label: isPurchase ? '付款单' : '收款单',
                children: (
                  <TradePayments
                    kind={kind} tm={tm}
                    prefill={paymentPrefill}
                    onPrefillConsumed={() => setPaymentPrefill(null)}
                    reloadMeta={reload}
                  />
                ),
              },
              {
                key: 'returns',
                label: isPurchase ? '采购退货' : '销售退货',
                children: <TradeReturns kind={kind} tm={tm} reloadMeta={reload} />,
              },
            ]}
          />
        )}
      </Card>
    </div>
  )
}