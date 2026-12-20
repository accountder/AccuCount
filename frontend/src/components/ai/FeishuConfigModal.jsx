import React, { useEffect, useState } from 'react'
import {
  Alert, App as AntApp, Button, Form, Input, Modal, Radio, Select, Space, Switch, Typography,
} from 'antd'
import { ApiOutlined, SaveOutlined } from '@ant-design/icons'
import { api, errMsg } from '../../api'
import useSubmitLock from '../../hooks/useSubmitLock'

const EMPTY_FORM = {
  enabled: false,
  mode: 'long_connection',
  app_id: '',
  app_secret: '',
  verification_token: '',
  encrypt_key: '',
  reply_enabled: true,
  allowed_senders: [],
}

export default function FeishuConfigModal({ open, status, onClose, onSaved }) {
  const { message } = AntApp.useApp()
  const [form, setForm] = useState(EMPTY_FORM)
  const [saving, setSaving] = useState(false)
  const [testing, setTesting] = useState(false)
  const [testResult, setTestResult] = useState(null)
  const saveLock = useSubmitLock(700)
  const testLock = useSubmitLock(500)

  useEffect(() => {
    if (!open) return
    setForm({
      enabled: status?.configured ? !!status.enabled : true,
      mode: status?.mode || 'long_connection',
      app_id: status?.app_id || '',
      app_secret: '',
      verification_token: '',
      encrypt_key: '',
      reply_enabled: status?.reply_enabled ?? true,
      allowed_senders: status?.allowed_senders || [],
    })
    setTestResult(null)
    setTesting(false)
    // 仅弹窗打开时按当前状态初始化；后台轮询状态变化不覆盖正在编辑的表单
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open])

  const patch = (p) => setForm((cur) => ({ ...cur, ...p }))
  const webhook = status?.webhook || {}
  const webhookUrl = `${window.location.origin}${webhook.path || '/api/channels/feishu/events'}`
  const needSecret = !status?.has_secret

  const runTest = () => testLock(async () => {
    const appId = form.app_id.trim()
    if (!appId) {
      setTestResult({ ok: false, message: '请先填写 App ID' })
      return
    }
    setTesting(true)
    setTestResult(null)
    try {
      const r = await api.aiFeishuTest({ app_id: appId, app_secret: form.app_secret.trim() })
      setTestResult(r)
    } catch (e) {
      setTestResult({ ok: false, message: errMsg(e, '测试连接失败') })
    } finally {
      setTesting(false)
    }
  })

  const save = () => saveLock(async () => {
    const appId = form.app_id.trim()
    if (!appId) {
      message.warning('请填写 App ID')
      return
    }
    if (!form.app_secret.trim() && needSecret) {
      message.warning('请填写 App Secret')
      return
    }
    if (form.enabled && form.mode === 'webhook') {
      const hasToken = !!form.verification_token.trim() || !!webhook.has_verification_token
      const hasEncrypt = !!form.encrypt_key.trim() || !!webhook.has_encrypt_key
      if (!hasToken && !hasEncrypt) {
        message.warning('事件回调模式至少需要填写 Verification Token 或 Encrypt Key')
        return
      }
    }
    setSaving(true)
    try {
      const r = await api.aiFeishuSave({
        enabled: !!form.enabled,
        mode: form.mode,
        app_id: appId,
        app_secret: form.app_secret.trim(),
        verification_token: form.verification_token.trim(),
        encrypt_key: form.encrypt_key.trim(),
        reply_enabled: !!form.reply_enabled,
        allowed_senders: (form.allowed_senders || []).map((s) => String(s).trim()).filter(Boolean),
      })
      message.success(
        r.enabled && r.mode === 'long_connection'
          ? '配置已保存，正在建立飞书长连接…'
          : '飞书渠道配置已保存',
      )
      onSaved(r)
      onClose()
    } catch (e) {
      message.error(errMsg(e, '保存飞书配置失败'))
    } finally {
      setSaving(false)
    }
  })

  return (
    <Modal
      title="配置飞书收票渠道"
      open={open}
      width={660}
      onCancel={onClose}
      maskClosable={!saving}
      destroyOnClose
      styles={{ body: { maxHeight: 'calc(100vh - 190px)', overflowY: 'auto', paddingTop: 8 } }}
      footer={(
        <div className="ai-modal-footer">
          <span className="ai-muted">保存后立即生效，无需重启服务</span>
          <Space>
            <Button onClick={onClose} disabled={saving}>取消</Button>
            <Button type="primary" icon={<SaveOutlined />} loading={saving} onClick={save}>保存配置</Button>
          </Space>
        </div>
      )}
    >
      <Alert
        type="info"
        showIcon
        style={{ marginBottom: 14 }}
        message="票据发到飞书机器人，自动进入 AI 收件箱"
        description="支持文字票据要素，以及 XML / Excel / CSV / PDF / OFD / 图片文件；识别后会把处理结果回复到原消息，同一消息只处理一次，不会重复入账。"
      />

      <div className="ai-form-section-title">应用凭证</div>
      <Form layout="vertical" component="div">
        <div className="ai-form-grid">
          <Form.Item label="App ID" required style={{ marginBottom: 10 }}>
            <Input
              value={form.app_id}
              onChange={(e) => patch({ app_id: e.target.value })}
              placeholder="cli_xxxxxxxxxxxxxxxx"
              autoComplete="off"
              maxLength={80}
            />
          </Form.Item>
          <Form.Item
            label="App Secret"
            required={needSecret}
            style={{ marginBottom: 10 }}
            extra={status?.has_secret ? '已保存密钥；留空表示不修改' : '在开放平台「凭证与基础信息」中获取'}
          >
            <Input.Password
              value={form.app_secret}
              onChange={(e) => patch({ app_secret: e.target.value })}
              placeholder={status?.has_secret ? '已保存，留空不修改' : '请输入 App Secret'}
              autoComplete="new-password"
              maxLength={300}
            />
          </Form.Item>
        </div>
        <div className="ai-feishu-test-row">
          <Button icon={<ApiOutlined />} loading={testing} onClick={runTest}>测试连接</Button>
          <span className="ai-muted">校验 App ID / Secret 是否正确，以及应用是否已开启机器人能力</span>
        </div>
        {testResult ? (
          <Alert
            className="ai-feishu-test-result"
            type={testResult.ok ? 'success' : 'error'}
            showIcon
            message={testResult.message || (testResult.ok ? '连接成功' : '连接失败')}
          />
        ) : null}
      </Form>

      <div className="ai-form-section-title">接入方式</div>
      <Form layout="vertical" component="div">
        <Form.Item label="消息接收方式" style={{ marginBottom: 10 }}>
          <Radio.Group value={form.mode} onChange={(e) => patch({ mode: e.target.value })}>
            <Space direction="vertical" size={8}>
              <Radio value="long_connection">
                <b>长连接（推荐）</b>
                <span className="ai-muted"> — 本系统主动连接飞书，无需公网地址和 HTTPS 证书</span>
              </Radio>
              <Radio value="webhook">
                <b>事件回调</b>
                <span className="ai-muted"> — 飞书把消息事件推送到本系统，需要公网 HTTPS 地址</span>
              </Radio>
            </Space>
          </Radio.Group>
        </Form.Item>
        {form.mode === 'webhook' ? (
          <>
            <Alert
              type="warning"
              showIcon
              style={{ marginBottom: 10 }}
              message="事件回调需要公网可访问的 HTTPS 地址"
              description={(
                <span>
                  在飞书开放平台「事件与回调 → 事件配置」选择「将事件发送至开发者服务器」，请求地址填写：
                  <Typography.Text code copyable={{ text: webhookUrl, tooltips: ['复制', '已复制'] }}>{webhookUrl}</Typography.Text>
                </span>
              )}
            />
            <div className="ai-form-grid">
              <Form.Item
                label="Verification Token"
                style={{ marginBottom: 10 }}
                extra={webhook.has_verification_token ? '已保存；留空不修改' : '开放平台「事件与回调」页面显示'}
              >
                <Input
                  value={form.verification_token}
                  onChange={(e) => patch({ verification_token: e.target.value })}
                  placeholder={webhook.has_verification_token ? '已保存，留空不修改' : '请输入 Verification Token'}
                  autoComplete="off"
                />
              </Form.Item>
              <Form.Item
                label="Encrypt Key（可选）"
                style={{ marginBottom: 10 }}
                extra={webhook.has_encrypt_key ? '已保存；留空不修改' : '开启加密推送时填写，与 Token 至少填一项'}
              >
                <Input.Password
                  value={form.encrypt_key}
                  onChange={(e) => patch({ encrypt_key: e.target.value })}
                  placeholder={webhook.has_encrypt_key ? '已保存，留空不修改' : '未开启加密可不填'}
                  autoComplete="new-password"
                />
              </Form.Item>
            </div>
          </>
        ) : null}
      </Form>

      <div className="ai-form-section-title">收票规则</div>
      <Form layout="vertical" component="div">
        <div className="ai-form-grid">
          <Form.Item label="启用飞书渠道" style={{ marginBottom: 10 }}>
            <div className="ai-switch-line">
              <Switch checked={!!form.enabled} onChange={(v) => patch({ enabled: v })} />
              <span className="ai-muted">{form.enabled ? '接收并处理发来的票据' : '停用，保留配置'}</span>
            </div>
          </Form.Item>
          <Form.Item label="自动回复处理结果" style={{ marginBottom: 10 }}>
            <div className="ai-switch-line">
              <Switch checked={!!form.reply_enabled} onChange={(v) => patch({ reply_enabled: v })} />
              <span className="ai-muted">{form.reply_enabled ? '识别后在原消息下回复摘要' : '不回复，仅入收件箱'}</span>
            </div>
          </Form.Item>
        </div>
        <Form.Item
          label="允许发送人 open_id（可选）"
          style={{ marginBottom: 10 }}
          extra="留空表示允许机器人可见范围内全部成员。不在白名单的成员发消息会被拒绝，并收到自己的 open_id 方便加入白名单。"
        >
          <Select
            mode="tags"
            value={form.allowed_senders}
            onChange={(v) => patch({ allowed_senders: v })}
            tokenSeparators={[',', '，', ' ', '\n']}
            placeholder="留空不限制；可粘贴多个 open_id，如 ou_xxxxxxxx"
            open={false}
            suffixIcon={null}
          />
        </Form.Item>
      </Form>

      <div className="ai-channel-guide">
        <b>飞书开放平台一次性配置</b>
        <ol className="ai-channel-steps">
          <li>在飞书开放平台创建「企业自建应用」，到「凭证与基础信息」复制 App ID 与 App Secret。</li>
          <li>「添加应用能力」启用「机器人」；「权限管理」开通 <Typography.Text code>im:message</Typography.Text>（收发消息）和 <Typography.Text code>im:resource</Typography.Text>（下载文件/图片）。</li>
          <li>「事件与回调 → 事件配置」订阅 <Typography.Text code>im.message.receive_v1</Typography.Text>；长连接模式选择「使用长连接接收事件」，回调模式选择「将事件发送至开发者服务器」。</li>
          <li>创建应用版本并发布，可用范围覆盖需要发发票的同事，然后把机器人拉进群或直接私聊发票据。</li>
        </ol>
      </div>
    </Modal>
  )
}