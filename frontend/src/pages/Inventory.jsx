import React, { useContext, useEffect, useState } from 'react'
import { App as AntApp, Button, Card, Space, Spin, Tabs, Tag } from 'antd'
import { ReloadOutlined } from '@ant-design/icons'
import { api, errMsg } from '../api'
import { AppCtx } from '../context'
import InventoryEntries from '../components/inventory/InventoryEntries'
import InventoryItems from '../components/inventory/InventoryItems'
import InventoryWarehouses from '../components/inventory/InventoryWarehouses'
import InventoryLedger from '../components/inventory/InventoryLedger'
import InventoryBalance from '../components/inventory/InventoryBalance'

export default function Inventory() {
  const { meta, period, readOnly } = useContext(AppCtx)
  const { message } = AntApp.useApp()
  const [invMeta, setInvMeta] = useState(null)
  const [rev, setRev] = useState(0)
  const [loading, setLoading] = useState(true)
  const [refreshing, setRefreshing] = useState(false)
  const [tab, setTab] = useState('entries')

  const fetchMeta = async () => api.inventoryMeta()

  useEffect(() => {
    fetchMeta()
      .then(setInvMeta)
      .catch((e) => message.error(errMsg(e, '加载库存基础档案失败')))
      .finally(() => setLoading(false))
  }, [])

  // 从其他页面/窗口返回时静默刷新档案，确保新建的存货/仓库立即出现在下拉里
  useEffect(() => {
    const onFocus = () => {
      fetchMeta().then(setInvMeta).catch(() => {})
    }
    window.addEventListener('focus', onFocus)
    return () => window.removeEventListener('focus', onFocus)
  }, [])

  const reload = async () => {
    setRefreshing(true)
    try {
      const m = await fetchMeta()
      setInvMeta(m)
      setRev((v) => v + 1)
    } catch (e) {
      message.error(errMsg(e, '刷新库存档案失败'))
    } finally {
      setRefreshing(false)
    }
  }

  const taxLabel = invMeta?.company?.taxpayer_type_label

  return (
    <div>
      <div className="page-head">
        <div>
          <div className="page-title">库存管理</div>
          <div className="page-desc">
            业财一体库存底座 · 存货 / 仓库 / 库存单据（其他出入库、盘点、调拨）/ 数量金额式明细账 / 台账与总账勾稽
            {meta?.company?.name ? ` · ${meta.company.name}` : ''}
          </div>
        </div>
        <Space wrap>
          {taxLabel ? <Tag color="blue">{taxLabel}</Tag> : null}
          <Tag>移动加权 / FIFO / 月末加权 / 个别计价</Tag>
          <Button size="small" icon={<ReloadOutlined />} loading={refreshing} onClick={reload}>刷新档案</Button>
        </Space>
      </div>

      <Card size="small" bordered={false}>
        {loading || !invMeta ? (
          <div style={{ padding: 48, textAlign: 'center' }}><Spin /></div>
        ) : (
          <Tabs
            size="small"
            activeKey={tab}
            onChange={setTab}
            items={[
              {
                key: 'entries',
                label: '库存单据',
                children: (
                  <InventoryEntries
                    invMeta={invMeta}
                    period={period}
                    meta={meta}
                    reload={reload}
                    readOnly={readOnly}
                  />
                ),
              },
              {
                key: 'items',
                label: `存货档案（${invMeta.items?.length || 0}）`,
                children: (
                  <InventoryItems invMeta={invMeta} rev={rev} reload={reload} readOnly={readOnly} />
                ),
              },
              {
                key: 'warehouses',
                label: `仓库（${invMeta.warehouses?.length || 0}）`,
                children: (
                  <InventoryWarehouses invMeta={invMeta} reload={reload} readOnly={readOnly} />
                ),
              },
              {
                key: 'ledger',
                label: '库存明细账',
                children: (
                  <InventoryLedger invMeta={invMeta} rev={rev} period={period} />
                ),
              },
              {
                key: 'balances',
                label: '结存与勾稽',
                children: (
                  <InventoryBalance meta={meta} period={period} rev={rev} />
                ),
              },
            ]}
          />
        )}
      </Card>
    </div>
  )
}