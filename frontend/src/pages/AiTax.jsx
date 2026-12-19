import React, { useCallback, useContext, useEffect, useState } from 'react'
import { App as AntApp, Button, Space, Spin, Tag } from 'antd'
import {
  AuditOutlined,
  CloudUploadOutlined,
  ControlOutlined,
  FileDoneOutlined,
  FileSearchOutlined,
  InboxOutlined,
  ReloadOutlined,
} from '@ant-design/icons'
import { useNavigate } from 'react-router-dom'
import { api, errMsg } from '../api'
import { AppCtx } from '../context'
import IntakeInbox from '../components/ai/IntakeInbox'
import BatchImport from '../components/ai/BatchImport'
import InvoiceLedger from '../components/ai/InvoiceLedger'
import VoucherDrafts from '../components/ai/VoucherDrafts'
import ReconcileCenter from '../components/ai/ReconcileCenter'
import RulesAdmin from '../components/ai/RulesAdmin'

const STEPS = [
  { key: 'intake', path: '/ai/intake', icon: <InboxOutlined />, title: '票据收件箱', desc: '文件 / 文字投递' },
  { key: 'import', path: '/ai/import', icon: <CloudUploadOutlined />, title: '批量导入', desc: 'Excel / CSV 入库' },
  { key: 'invoices', path: '/ai/invoices', icon: <FileSearchOutlined />, title: '发票台账', desc: '发票统一事实源' },
  { key: 'drafts', path: '/ai/drafts', icon: <FileDoneOutlined />, title: '凭证草稿', desc: '规则生成草稿' },
  { key: 'reconcile', path: '/ai/reconcile', icon: <AuditOutlined />, title: '核对中心', desc: '防重防漏核对' },
  { key: 'rules', path: '/ai/rules', icon: <ControlOutlined />, title: 'AI 规则', desc: '借贷科目映射' },
]

const STEP_BADGES = {
  intake: 'intake_pending',
  invoices: 'unbooked',
  drafts: 'pending_drafts',
}

export default function AiTax({ tab }) {
  const { message } = AntApp.useApp()
  const { readOnly } = useContext(AppCtx)
  const navigate = useNavigate()
  const [aiMeta, setAiMeta] = useState(null)
  const [loading, setLoading] = useState(true)
  const [refreshing, setRefreshing] = useState(false)

  const refreshMeta = useCallback(async (silent = false) => {
    if (silent) setRefreshing(true)
    try {
      const m = await api.aiMeta()
      setAiMeta(m)
      return m
    } catch (e) {
      if (!silent) message.error(errMsg(e, '加载 AI 财税配置失败'))
      return null
    } finally {
      setLoading(false)
      if (silent) setRefreshing(false)
    }
  }, [message])

  useEffect(() => {
    if (!aiMeta) setLoading(true)
    refreshMeta(true)
  }, [tab, refreshMeta])

  const counts = aiMeta?.counts || {}

  return (
    <div className="ai-page">
      <div className="page-head">
        <div>
          <h1 className="page-title">AI 财税</h1>
          <div className="page-desc">
            票据采集、识别到凭证入账的统一入口；AI 只生成建议草稿，入账仍走人工确认与凭证审核
            {aiMeta?.company?.name ? ` · ${aiMeta.company.name}` : ''}
          </div>
        </div>
        <Space wrap>
          {aiMeta?.company?.taxpayer_type_label ? (
            <Tag color={aiMeta.company.taxpayer_type === 'general' ? 'blue' : 'cyan'}>
              {aiMeta.company.taxpayer_type_label}
            </Tag>
          ) : null}
          {counts.intake_pending ? <Tag color="gold">待处理收件 {counts.intake_pending}</Tag> : null}
          {counts.unbooked ? <Tag color="orange">未入账 {counts.unbooked}</Tag> : null}
          {counts.pending_drafts ? <Tag color="blue">待确认草稿 {counts.pending_drafts}</Tag> : null}
          {readOnly ? <Tag>只读模式</Tag> : null}
          <Button size="small" icon={<ReloadOutlined />} loading={refreshing} onClick={() => { refreshMeta(true); }}>
            刷新状态
          </Button>
        </Space>
      </div>

      <nav className="ai-step-nav" aria-label="AI 财税流程">
        {STEPS.map((s, i) => {
          const badge = counts[STEP_BADGES[s.key]] || 0
          return (
            <button
              key={s.key}
              type="button"
              className={`ai-step-item ${tab === s.key ? 'is-active' : ''}`}
              aria-current={tab === s.key ? 'page' : undefined}
              onClick={() => navigate(s.path)}
            >
              <span className="ai-step-index">{String(i + 1).padStart(2, '0')}</span>
              <span className="ai-step-icon">{s.icon}</span>
              <span className="ai-step-text">
                <b>{s.title}</b>
                <span>{s.desc}</span>
              </span>
              {badge > 0 ? <em className="ai-step-badge">{badge}</em> : null}
            </button>
          )
        })}
      </nav>

      {loading ? (
        <div style={{ padding: 56, textAlign: 'center' }}><Spin /></div>
      ) : (
        <>
          {tab === 'intake' ? <IntakeInbox /> : null}
          {tab === 'import' ? <BatchImport aiMeta={aiMeta} /> : null}
          {tab === 'invoices' ? <InvoiceLedger aiMeta={aiMeta} /> : null}
          {tab === 'drafts' ? <VoucherDrafts aiMeta={aiMeta} /> : null}
          {tab === 'reconcile' ? <ReconcileCenter aiMeta={aiMeta} /> : null}
          {tab === 'rules' ? <RulesAdmin aiMeta={aiMeta} onMetaChange={() => refreshMeta(true)} /> : null}
        </>
      )}
    </div>
  )
}