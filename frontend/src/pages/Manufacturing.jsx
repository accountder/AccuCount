import React, { useContext, useEffect, useMemo, useState } from 'react'
import { Alert, App as AntApp, Button, Card, Space, Spin, Tabs, Tag } from 'antd'
import {
  CarryOutOutlined, CheckCircleOutlined, FileDoneOutlined, InboxOutlined,
  PercentageOutlined, ReloadOutlined, UnorderedListOutlined,
} from '@ant-design/icons'
import { api, errMsg } from '../api'
import { AppCtx } from '../context'
import { defaultBusinessDate } from '../components/trade/shared'
import MfgOrders from '../components/manufacturing/MfgOrders'
import MfgBoms from '../components/manufacturing/MfgBoms'
import MfgEntries from '../components/manufacturing/MfgEntries'
import MfgCosts from '../components/manufacturing/MfgCosts'

const FLOW = [
  { icon: <UnorderedListOutlined />, title: 'BOM 清单', desc: '定义成品配方与标准用量' },
  { icon: <FileDoneOutlined />, title: '生产工单', desc: '选择 BOM 与计划数量' },
  { icon: <CarryOutOutlined />, title: '生产领料', desc: '借 4001.01 / 贷 原材料' },
  { icon: <PercentageOutlined />, title: '费用归集', desc: '人工、制造费用计入工单' },
  { icon: <CheckCircleOutlined />, title: '完工入库', desc: '借 库存商品 / 贷 4001.01' },
]

export default function Manufacturing() {
  const { meta, period, readOnly } = useContext(AppCtx)
  const { message } = AntApp.useApp()
  const [mm, setMm] = useState(null)
  const [loading, setLoading] = useState(true)
  const [refreshing, setRefreshing] = useState(false)
  const [tab, setTab] = useState('orders')
  const [reloadKey, setReloadKey] = useState(0)

  const businessDate = useMemo(
    () => defaultBusinessDate(period, meta?.periods || []),
    [period, meta],
  )

  const fetchMeta = async () => api.manufacturingMeta()

  useEffect(() => {
    setLoading(true)
    fetchMeta()
      .then(setMm)
      .catch((e) => message.error(errMsg(e, '加载生产制造基础档案失败')))
      .finally(() => setLoading(false))
  }, [])

  const refreshMeta = async () => {
    setRefreshing(true)
    try {
      setMm(await fetchMeta())
      setReloadKey((k) => k + 1)
    } catch (e) {
      message.error(errMsg(e, '刷新制造档案失败'))
    } finally {
      setRefreshing(false)
    }
  }

  // 从其他页面/窗口返回时静默刷新档案
  useEffect(() => {
    const onFocus = () => {
      fetchMeta().then(setMm).catch(() => {})
    }
    window.addEventListener('focus', onFocus)
    return () => window.removeEventListener('focus', onFocus)
  }, [])

  const bump = () => setReloadKey((k) => k + 1)

  const missingItems = mm && !mm.items?.length
  const missingNormal = mm && !mm.normal_warehouses?.length
  const missingWip = mm && !mm.wip_warehouses?.length
  const company = meta?.company

  return (
    <div>
      <div className="page-head">
        <div>
          <div className="page-title">生产管理</div>
          <div className="page-desc">
            业财一体制造链 · BOM 清单 → 生产工单 → 生产领料 → 费用归集 → 完工入库
            {company?.name ? ` · ${company.name}` : ''}
          </div>
        </div>
        <Space wrap>
          {mm ? (
            <>
              <Tag color="blue">存货 {mm.items?.length || 0} 项</Tag>
              <Tag color={missingWip ? 'orange' : 'cyan'}>在制品仓 {mm.wip_warehouses?.length || 0} 个</Tag>
            </>
          ) : null}
          <Button size="small" icon={<ReloadOutlined />} loading={refreshing} onClick={refreshMeta}>刷新档案</Button>
        </Space>
      </div>

      <div className="trade-flow mfg-flow">
        {FLOW.map((s, i) => (
          <React.Fragment key={s.title}>
            <div className="trade-flow-step">
              <span className="trade-flow-icon">{s.icon}</span>
              <div>
                <b>{s.title}</b>
                <span>{s.desc}</span>
              </div>
            </div>
            {i < FLOW.length - 1 ? <span className="trade-flow-arrow">→</span> : null}
          </React.Fragment>
        ))}
      </div>

      {missingItems || missingNormal || missingWip ? (
        <Alert
          type={missingWip || missingNormal || missingItems ? 'warning' : 'info'}
          showIcon
          style={{ marginBottom: 12 }}
          message="生产制造基础档案尚未完备"
          description={(
            <span>
              {missingItems ? '尚未维护「存货档案」；' : ''}
              {missingNormal ? '尚未建立普通仓库（原料仓 / 成品仓）；' : ''}
              {missingWip ? '尚未建立「在制品仓（WIP）」；' : ''}
              可直接在 BOM / 生产工单的存货、仓库下拉底部点击「新增」即时建档（仓库类型按字段自动匹配），也可以到「库存管理」统一维护。
            </span>
          )}
        />
      ) : null}

      <Card size="small" bordered={false}>
        {loading || !mm ? (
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
                label: '生产工单',
                children: (
                  <MfgOrders
                    mm={mm} businessDate={businessDate} reloadKey={reloadKey}
                    onChanged={bump} onRefresh={refreshMeta}
                  />
                ),
              },
              {
                key: 'boms',
                label: 'BOM 清单',
                children: <MfgBoms mm={mm} reloadKey={reloadKey} onChanged={bump} onRefresh={refreshMeta} />,
              },
              {
                key: 'issues',
                label: '生产领料',
                children: (
                  <MfgEntries
                    purpose="material_issue" mm={mm} businessDate={businessDate}
                    reloadKey={reloadKey} onChanged={bump}
                  />
                ),
              },
              {
                key: 'finishes',
                label: '完工入库',
                children: (
                  <MfgEntries
                    purpose="finished_in" mm={mm} businessDate={businessDate}
                    reloadKey={reloadKey} onChanged={bump}
                  />
                ),
              },
              {
                key: 'costs',
                label: '费用归集',
                children: (
                  <MfgCosts mm={mm} businessDate={businessDate} reloadKey={reloadKey} onChanged={bump} />
                ),
              },
            ]}
          />
        )}
      </Card>

      {!readOnly && mm?.wip_warehouses?.length && mm?.normal_warehouses?.length && mm?.items?.length ? (
        <div className="inv-lines-note" style={{ marginTop: 10 }}>
          <InboxOutlined /> 制造链提示：先维护「BOM 清单」，再在「生产工单」新建并下达工单；生产中工单可依次领料、归集人工 / 制造费用并办理完工入库。
          在途成本通过「在制品仓 + 4001.01 基本生产成本」归集，期末可到「期末处理」核对存货与总账勾稽。
        </div>
      ) : null}
    </div>
  )
}