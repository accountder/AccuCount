import React from 'react'
import { Button, Card, Tag, Tooltip, Typography } from 'antd'
import { ApiOutlined, ReloadOutlined, SettingOutlined } from '@ant-design/icons'
import { shortTime } from './shared'

const STATE_COLOR = {
  unconfigured: 'default',
  disabled: 'default',
  webhook: 'cyan',
  connecting: 'gold',
  connected: 'green',
  error: 'red',
  stopped: 'orange',
}

export default function FeishuChannelCard({ status, loading, readOnly, onConfigure, onRefresh }) {
  const runtime = status?.runtime || {}
  const state = runtime.state || 'unconfigured'
  const color = STATE_COLOR[state] || 'default'
  const configured = !!status?.configured
  const enabled = !!status?.enabled
  const allowed = status?.allowed_senders || []
  const webhook = status?.webhook || {}
  const webhookUrl = `${window.location.origin}${webhook.path || '/api/channels/feishu/events'}`
  const primaryAction = !configured || !enabled || state === 'error'
  const hasRuntimeExtra = (
    (state === 'webhook' && configured && enabled)
    || runtime.last_event_at
    || runtime.last_error
    || runtime.last_reply_error
    || (state === 'connected' && runtime.connected_at)
  )

  const desc = !configured
    ? '尚未配置飞书机器人。配置后，同事在飞书里把发票文件或文字发给机器人，就会自动进入 AI 收件箱识别并回写结果。'
    : (runtime.detail || '飞书渠道已配置')

  return (
    <Card size="small" className="ai-channel-card" bordered={false}>
      <div className="ai-channel-main">
        <div className="ai-channel-logo" aria-hidden>飞</div>
        <div className="ai-channel-info">
          <div className="ai-channel-title">
            <span>飞书收票渠道</span>
            <Tag color={color} style={{ marginInlineEnd: 0 }}>{runtime.state_label || '未配置'}</Tag>
            {configured ? <Tag bordered={false}>{status.mode_label || (status.mode === 'webhook' ? '事件回调' : '长连接')}</Tag> : null}
          </div>
          <div className="ai-channel-desc">{desc}</div>
          <div className="ai-channel-meta">
            <span>App ID：<b className="ai-num">{status?.app_id || '未填写'}</b></span>
            <span>自动回复：<b>{status?.reply_enabled ? '开启' : '关闭'}</b></span>
            <span>允许发送人：<b>{allowed.length ? `${allowed.length} 人白名单` : '不限制'}</b></span>
            {configured && status.mode === 'webhook' ? (
              <span>回调校验：<b>{[webhook.has_verification_token && 'Token', webhook.has_encrypt_key && 'Encrypt Key'].filter(Boolean).join(' + ') || '未配置'}</b></span>
            ) : null}
          </div>
        </div>
        <div className="ai-channel-actions">
          <Tooltip title="刷新渠道状态">
            <Button icon={<ReloadOutlined />} loading={loading && !status} onClick={onRefresh} aria-label="刷新飞书渠道状态" />
          </Tooltip>
          {!readOnly ? (
            <Button
              type={primaryAction ? 'primary' : 'default'}
              icon={configured ? <SettingOutlined /> : <ApiOutlined />}
              onClick={onConfigure}
            >
              {configured ? '修改配置' : '配置飞书渠道'}
            </Button>
          ) : null}
        </div>
      </div>
      {hasRuntimeExtra ? (
        <div className="ai-channel-runtime">
          {state === 'webhook' && configured && enabled ? (
            <span>
              事件回调地址：
              <Typography.Text code copyable={{ text: webhookUrl, tooltips: ['复制', '已复制'] }}>{webhookUrl}</Typography.Text>
            </span>
          ) : null}
          {state === 'connected' && runtime.connected_at ? (
            <span>已连接：{shortTime(runtime.connected_at)}</span>
          ) : null}
          {runtime.last_event_at ? (
            <span>最近收票：{shortTime(runtime.last_event_at)}{runtime.last_event_summary ? ` · ${runtime.last_event_summary}` : ''}</span>
          ) : null}
          {runtime.last_reply_error ? (
            <span className="ai-channel-error">回复失败：{runtime.last_reply_error}</span>
          ) : null}
          {runtime.last_error ? (
            <span className="ai-channel-error">异常：{runtime.last_error}</span>
          ) : null}
        </div>
      ) : null}
    </Card>
  )
}