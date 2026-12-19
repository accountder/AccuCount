import React, { useEffect, useState } from 'react'
import { Alert, App as AntApp, Button, Empty, Select, Space, Table, Tag } from 'antd'
import { ReloadOutlined } from '@ant-design/icons'
import { api, errMsg, fmt } from '../../api'
import { qtyText, unitCostText } from './shared'

export default function InventoryBalance({ meta, period, rev }) {
  const { message } = AntApp.useApp()
  const [p, setP] = useState(period || '')
  const [bal, setBal] = useState(null)
  const [rec, setRec] = useState(null)
  const [loading, setLoading] = useState(false)

  const load = async (target = p) => {
    if (!target) return
    setLoading(true)
    try {
      const [b, r] = await Promise.all([
        api.stockBalances({ period: target }),
        api.stockReconcile({ period: target }),
      ])
      setBal(b)
      setRec(r)
    } catch (e) {
      message.error(errMsg(e))
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    load(p)
  }, [p, rev])

  const periodOptions = (meta?.periods || []).map((x) => ({
    value: x.code, label: `${x.code}${x.status === 'closed' ? '（已结）' : ''}`,
  }))

  const balColumns = [
    { title: '存货编码', dataIndex: 'item_code', width: 104, render: (v) => <span className="mono-num">{v}</span> },
    { title: '存货名称', dataIndex: 'item_name', ellipsis: true, render: (v) => <span style={{ fontWeight: 500 }}>{v}</span> },
    { title: '仓库', dataIndex: 'warehouse_name', width: 140 },
    {
      title: '结存数量', dataIndex: 'qty', width: 116, align: 'right', className: 'num',
      render: (v, r) => <span className="mono-num">{qtyText(v)} <span style={{ color: 'var(--muted-soft)', fontSize: 11 }}>{r.uom}</span></span>,
    },
    {
      title: '移动加权单位成本', dataIndex: 'unit_cost', width: 140, align: 'right', className: 'num',
      render: (v) => <span className="mono-num">{unitCostText(v)}</span>,
    },
    {
      title: '结存金额', dataIndex: 'amount', width: 128, align: 'right', className: 'num',
      render: (v) => <span className="mono-num" style={{ fontWeight: 600 }}>{fmt(v)}</span>,
    },
  ]

  const recColumns = [
    {
      title: '存货科目', width: 220,
      render: (_, r) => <span><span className="mono-num">{r.code}</span> {r.name}</span>,
    },
    {
      title: '存货台账金额（库存流水）', dataIndex: 'stock_amount', align: 'right', className: 'num',
      render: (v) => <span className="mono-num">{fmt(v)}</span>,
    },
    {
      title: '总账余额（已审核凭证）', dataIndex: 'ledger_amount', align: 'right', className: 'num',
      render: (v) => <span className="mono-num">{fmt(v)}</span>,
    },
    {
      title: '差异', dataIndex: 'diff', width: 130, align: 'right', className: 'num',
      render: (v) => (
        <span className="mono-num" style={{ color: Number(v) === 0 ? 'var(--success)' : 'var(--danger)', fontWeight: 600 }}>
          {fmt(v)}
        </span>
      ),
    },
  ]

  return (
    <div>
      <div className="inv-toolbar">
        <Space size={8}>
          <span style={{ fontSize: 12, color: 'var(--muted)' }}>期间末</span>
          <Select
            size="small" style={{ width: 140 }} value={p} onChange={setP} options={periodOptions}
          />
        </Space>
        <Button size="small" icon={<ReloadOutlined />} loading={loading} onClick={() => load(p)}>
          刷新结存与勾稽
        </Button>
      </div>

      <div className="inv-section-title">库存结存表（数量金额式）</div>
      <Table
        rowKey={(r) => `${r.item_id}-${r.warehouse_id}`}
        size="small"
        loading={loading}
        columns={balColumns}
        dataSource={bal?.rows || []}
        pagination={false}
        scroll={{ x: 760, y: 'calc(100vh - 470px)' }}
        locale={{ emptyText: <Empty description="该期间末无库存结存" /> }}
        summary={() => (bal?.rows?.length ? (
          <Table.Summary.Row>
            <Table.Summary.Cell index={0} colSpan={3}><b>合计</b></Table.Summary.Cell>
            <Table.Summary.Cell index={3} align="right" className="num">
              <span title="不同存货的计量单位不同，数量不作合计" style={{ color: 'var(--muted-soft)' }}>—</span>
            </Table.Summary.Cell>
            <Table.Summary.Cell index={4} />
            <Table.Summary.Cell index={5} align="right" className="num">
              <b className="mono-num">{fmt(bal.total_amount)}</b>
            </Table.Summary.Cell>
          </Table.Summary.Row>
        ) : null)}
      />

      <div className="inv-section-title" style={{ marginTop: 18, display: 'flex', alignItems: 'center', gap: 8 }}>
        <span>存货台账 ↔ 总账勾稽</span>
        {rec ? (rec.ok ? <Tag color="green">勾稽一致</Tag> : <Tag color="red">存在差异</Tag>) : null}
      </div>
      {rec ? (
        rec.ok ? (
          <Alert
            type="success"
            showIcon
            style={{ marginBottom: 10 }}
            message={`勾稽一致：${p} 期末存货台账与总账余额均为 ${fmt(rec.total_stock)} 元`}
          />
        ) : (
          <Alert
            type="error"
            showIcon
            style={{ marginBottom: 10 }}
            message={`勾稽不一致：台账 ${fmt(rec.total_stock)} 元 / 总账 ${fmt(rec.total_ledger)} 元，差异 ${fmt(rec.diff)} 元`}
            description="常见原因：库存单据提交后生成的凭证尚未审核入账；或总账存货科目存在未对应库存流水的凭证。请先核对后再结账。"
          />
        )
      ) : null}
      <Table
        rowKey="code"
        size="small"
        loading={loading}
        columns={recColumns}
        dataSource={rec?.rows || []}
        pagination={false}
        locale={{ emptyText: <Empty description="尚无库存流水与存货科目余额，勾稽视为一致" /> }}
      />
    </div>
  )
}