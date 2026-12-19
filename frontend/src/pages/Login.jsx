import React, { useState } from 'react'
import { App as AntApp, Button, Form, Input } from 'antd'
import {
  AccountBookOutlined,
  LockOutlined,
  UserOutlined,
} from '@ant-design/icons'
import { api, errMsg } from '../api'

export default function Login({ onOk }) {
  const [loading, setLoading] = useState(false)
  const { message } = AntApp.useApp()

  const submit = async (v) => {
    setLoading(true)
    try {
      const data = await api.login(v.username, v.password)
      message.success('登录成功')
      onOk(data)
    } catch (e) {
      message.error(errMsg(e, '登录失败'))
    } finally {
      setLoading(false)
    }
  }

  return (
    <div className="login-shell">
      <aside className="login-rail">
        <div className="login-rail-top">
          <div className="login-brand">
            <span className="brand-mark"><AccountBookOutlined /></span>
            <span className="login-brand-name">AccuCount</span>
          </div>
          <span className="login-edition">企业财务核算工作台</span>
        </div>

        <div className="login-rail-main">
          <div className="login-eyebrow">复式记账 · 业财一体</div>
          <h1 className="login-title">把每一笔业务，<br />记成一本清楚的账。</h1>
          <p className="login-description">
            凭证、账簿、报表、进销存、生产与税务核算在同一账套内完成，
            每笔记录可查、可核、可追溯。
          </p>

          <div className="login-ledger" aria-label="复式记账平衡示意">
            <div className="login-ledger-head">
              <span>业务事实</span>
              <span>会计表达</span>
            </div>
            <div className="login-ledger-row">
              <span>凭证、账簿与报表</span>
              <strong>逐笔对应</strong>
            </div>
            <div className="login-ledger-row">
              <span>借方发生额</span>
              <strong>1,437,000.00</strong>
            </div>
            <div className="login-ledger-row">
              <span>贷方发生额</span>
              <strong>1,437,000.00</strong>
            </div>
            <div className="login-ledger-balance">
              <span>借贷平衡</span>
              <span>差额 0.00</span>
            </div>
          </div>
        </div>

        <div className="login-rail-foot">
          <span>小企业会计准则</span>
          <span>账套数据本地存储</span>
        </div>
      </aside>

      <main className="login-panel">
        <div className="login-card">
          <div className="login-mobile-brand">
            <span className="brand-mark"><AccountBookOutlined /></span>
            <span>
              <strong>AccuCount</strong>
              <em>复式记账 · 业财一体</em>
            </span>
          </div>
          <div className="login-card-head">
            <div className="login-card-eyebrow">账套登录</div>
            <h2 className="brand-title">登录 AccuCount</h2>
            <p className="brand-sub">使用分配给你的账号进入当前账套。</p>
          </div>

          <Form layout="vertical" onFinish={submit} initialValues={{ username: 'admin' }} requiredMark={false}>
            <Form.Item name="username" label="用户名" rules={[{ required: true, message: '请输入用户名' }]}>
              <Input prefix={<UserOutlined />} placeholder="用户名" autoComplete="username" />
            </Form.Item>
            <Form.Item name="password" label="密码" rules={[{ required: true, message: '请输入密码' }]}>
              <Input.Password prefix={<LockOutlined />} placeholder="密码" autoComplete="current-password" />
            </Form.Item>
            <Button type="primary" htmlType="submit" block loading={loading} style={{ marginTop: 4, height: 36 }}>
              登录
            </Button>
          </Form>

          <div className="login-hint">
            初始账号 admin / admin123。首次登录后请在右上角「修改密码」中更换密码。
          </div>
        </div>
      </main>
    </div>
  )
}