import React, { useEffect, useMemo, useState } from 'react'
import { App as AntApp, Button, DatePicker, Empty, Select, Space, Table, Tag } from 'antd'
import { ReloadOutlined } from '@ant-design/icons'
import dayjs from 'dayjs'
import { api, errMsg, fmt } from '../../api'
import { PURPOSE_COLOR, qtyText, unitCostText } from './shared'

export default function InventoryLedger({ invMeta, rev, period }) {
  const { message } = AntApp.useApp()
  const [itemId, setItemId] = useState(undefined)
  const [whId, setWhId] = useState(undefined)
  const [fromP, setFromP] = useState(period || dayjs().format('YYYY-MM'))
  const [toP, setToP] = useState(period || dayjs().format('YYYY-MM'))
  const [data, setData] = useState(null)
  const [loading, setLoading] = useState(false)

  const items = invMeta?.items || []
  const warehouses = invMeta?.warehouses || []

  useEffect(() => {
    if (!itemId && items.length) setItemId(items[0].id)
    if (!whId && warehouses.length) setWhId(warehouses[0].id)
  }, [invMeta])

  const load = async () => {
    if (!itemId || !whId || !fromP || !toP) return
    setLoading(true)
    try {
      setData(await api.stockLedger({ item_id: itemId, warehouse_id: whId, period_from: fromP, period_to: toP }))
    } catch (e) {
      message.error(errMsg(e))
      setData(null)
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    load()
  }, [itemId, whId, fromP, toP, rev])

  const itemOptions = useMemo(
    () => items.map((i) => ({ value: i.id, label: `${i.code} ${i.name}` })),
    [items],
  )
  const whOptions = useMemo(
    () => warehouses.map((w) => ({ value: w.id, label: `${w.code} ${w.name}` })),
    [warehouses],
  )

  if (!items.length || !warehouses.length) {
    return <Empty description="请先在「存货档案」与「仓库」中建档，再查看明细账" />
  }

  const methodLabel = data?.item?.valuation_method_label || '移动加权平均'
  const hasLot = data?.item?.valuation_method === 'specific' || (data?.rows || []).some((r) => r.lot_code)

  const columns = [
    { title: '日期', dataIndex: 'vdate', width: 98 },
    {
      title: '单号', dataIndex: 'doc_no', width: 148,
      render: (v) => <span className="mono-num">{v || '—'}</span>,
    },
    {
      title: '业务类型', dataIndex: 'purpose_label', width: 150,
      render: (v, r) => (
        <Tag color={r.is_reversal || r.entry_status === 'cancelled' ? 'default' : (PURPOSE_COLOR[r.purpose] || 'default')}>
          {v}
        </Tag>
      ),
    },
    ...(hasLot ? [{
      title: '批次号', dataIndex: 'lot_code', width: 104,
      render: (v) => <span className="mono-num">{v || '—'}</span>,
    }] : []),
    {
      title: '数量', dataIndex: 'qty', width: 104, align: 'right', className: 'num',
      render: (v) => (
        <span className="mono-num" style={{ color: Number(v) < 0 ? 'var(--danger)' : 'var(--success)' }}>
          {Number(v) > 0 ? '+' : ''}{qtyText(v)}
        </span>
      ),
    },
    {
      title: '单位成本', dataIndex: 'unit_cost', width: 104, align: 'right', className: 'num',
      render: (v) => <span className="mono-num">{unitCostText(v)}</span>,
    },
    {
      title: '金额', dataIndex: 'amount', width: 120, align: 'right', className: 'num',
      render: (v) => <span className="mono-num">{fmt(v)}</span>,
    },
    {
      title: '结存数量', dataIndex: 'qty_after', width: 104, align: 'right', className: 'num',
      render: (v) => <span className="mono-num">{qtyText(v)}</span>,
    },
    {
      title: '结存金额', dataIndex: 'amount_after', width: 120, align: 'right', className: 'num',
      render: (v) => <span className="mono-num">{fmt(v)}</span>,
    },
  ]

  const unit = data?.item?.uom || ''

  return (
    <div>
      <div className="inv-toolbar">
        <Space wrap size={8}>
          <span style={{ fontSize: 12, color: 'var(--muted)' }}>存货</span>
          <Select
            size="small" showSearch optionFilterProp="label" style={{ width: 220 }}
            value={itemId} onChange={setItemId} options={itemOptions}
          />
          <span style={{ fontSize: 12, color: 'var(--muted)' }}>仓库</span>
          <Select
            size="small" style={{ width: 160 }}
            value={whId} onChange={setWhId} options={whOptions}
          />
          <DatePicker
            size="small" picker="month" allowClear={false} style={{ width: 112 }}
            value={dayjs(fromP)} onChange={(d) => d && setFromP(d.format('YYYY-MM'))}
          />
          <span style={{ color: 'var(--muted-soft)' }}>至</span>
          <DatePicker
            size="small" picker="month" allowClear={false} style={{ width: 112 }}
            value={dayjs(toP)} onChange={(d) => d && setToP(d.format('YYYY-MM'))}
          />
        </Space>
        <Button size="small" icon={<ReloadOutlined />} loading={loading} onClick={load}>查询</Button>
      </div>

      {data ? (
        <>
          <div className="inv-stat-row">
            <div className="inv-stat">
              <span>期初结存</span>
              <strong>{qtyText(data.opening_qty)} {unit}</strong>
              <span style={{ marginTop: 4 }}>{fmt(data.opening_amount)} 元</span>
            </div>
            <div className="inv-stat">
              <span>本期入库</span>
              <strong style={{ color: 'var(--success)' }}>+{qtyText(data.in_qty)} {unit}</strong>
              <span style={{ marginTop: 4 }}>{fmt(data.in_amount)} 元</span>
            </div>
            <div className="inv-stat">
              <span>本期出库</span>
              <strong style={{ color: 'var(--danger)' }}>-{qtyText(data.out_qty)} {unit}</strong>
              <span style={{ marginTop: 4 }}>{fmt(data.out_amount)} 元</span>
            </div>
            <div className="inv-stat">
              <span>期末结存（{methodLabel}）</span>
              <strong>{qtyText(data.closing_qty)} {unit}</strong>
              <span style={{ marginTop: 4 }}>{fmt(data.closing_amount)} 元</span>
            </div>
          </div>

          <Table
            rowKey="id"
            size="small"
            loading={loading}
            columns={columns}
            dataSource={data.rows || []}
            pagination={false}
            scroll={{ x: hasLot ? 1080 : 960, y: 'calc(100vh - 480px)' }}
            onRow={(r) => (
              (r.is_reversal || r.entry_status === 'cancelled')
                ? { style: { color: 'var(--muted-soft)', background: 'var(--surface-soft)' } }
                : {}
            )}
          />
          <div className="inv-lines-note" style={{ marginTop: 8 }}>
            已取消单据的原始行与红冲行仍保留展示（灰色），但不参与成本重算；成本按所选计价方法自动计算（移动加权逐笔滚动 / FIFO 按最早成本层 / 月末一次加权按整月均价并随本月入库重算 / 个别计价按批次）。
          </div>
        </>
      ) : (
        <Empty description={loading ? '加载中…' : '请选择存货、仓库与期间后查询'} />
      )}
    </div>
  )
}