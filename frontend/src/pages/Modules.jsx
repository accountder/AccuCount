import React, { useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react'
import {
  Alert, App as AntApp, Button, Space, Skeleton, Switch, Tag, Tooltip,
} from 'antd'
import {
  AccountBookOutlined,
  ApiOutlined,
  AppstoreOutlined,
  CheckCircleFilled,
  DatabaseOutlined,
  LockOutlined,
  ProfileOutlined,
  ReloadOutlined,
  RobotOutlined,
  ShoppingCartOutlined,
  ToolOutlined,
} from '@ant-design/icons'
import { api, errMsg } from '../api'
import { AppCtx } from '../context'
import useSubmitLock from '../hooks/useSubmitLock'

const GROUP_ORDER = ['基础能力', '业务核算', '智能财税']
const GROUP_META = {
  基础能力: '所有企业都需要的核心核算能力，始终开启。',
  业务核算: '商贸、制造与资产管理按需开启，不用的模块不会出现在侧栏。',
  智能财税: '票据采集、识别与入账辅助，可按企业实际情况启用。',
}
const MODULE_ICONS = {
  core: <AccountBookOutlined />,
  inventory: <DatabaseOutlined />,
  trade: <ShoppingCartOutlined />,
  manufacturing: <ToolOutlined />,
  assets: <ProfileOutlined />,
  ai_tax: <RobotOutlined />,
  'ai_tax.feishu': <ApiOutlined />,
}

function formatTime(value) {
  return value ? value.slice(0, 16).replace('T', ' ') : ''
}

export default function Modules() {
  const { reloadMeta, user } = useContext(AppCtx)
  const { message, modal } = AntApp.useApp()
  const [modules, setModules] = useState([])
  const [loading, setLoading] = useState(true)
  const [busyCode, setBusyCode] = useState('')
  const confirmOpenRef = useRef(false)
  const switchGuardRef = useRef(0)
  const toggleLock = useSubmitLock(700)

  const load = useCallback(async (silent = false) => {
    if (!silent) setLoading(true)
    try {
      const r = await api.modules()
      setModules(r.modules || [])
    } catch (e) {
      message.error(errMsg(e, '加载功能模块失败'))
    } finally {
      if (!silent) setLoading(false)
    }
  }, [message])

  useEffect(() => { load() }, [load])

  const byCode = useMemo(
    () => Object.fromEntries(modules.map((m) => [m.code, m])),
    [modules],
  )

  const groups = useMemo(() => {
    const map = new Map()
    modules.forEach((m) => {
      const group = m.group || '其他'
      if (!map.has(group)) map.set(group, [])
      map.get(group).push(m)
    })
    const names = [...GROUP_ORDER.filter((g) => map.has(g)), ...Array.from(map.keys()).filter((g) => !GROUP_ORDER.includes(g))]
    return names.map((name) => [name, map.get(name)])
  }, [modules])

  const enabledCount = modules.filter((m) => m.enabled).length

  const dependsOn = useCallback((mod, target) => {
    return (mod.requires || []).some((req) => (
      req === target || (byCode[req] ? dependsOn(byCode[req], target) : false)
    ))
  }, [byCode])

  const doToggle = (mod, next) => toggleLock(async () => {
    setBusyCode(mod.code)
    try {
      const r = await api.setModule(mod.code, next)
      if (r.modules) setModules(r.modules)
      await reloadMeta()
      const autoNames = (r.auto_enabled || [])
        .map((code) => (r.modules || []).find((m) => m.code === code)?.name || byCode[code]?.name || code)
      if (next) {
        message.success(
          autoNames.length
            ? `已启用「${mod.name}」，并同时启用依赖：${autoNames.join('、')}`
            : `已启用「${mod.name}」`,
        )
      } else {
        message.success(`已停用「${mod.name}」，历史数据已保留，可随时重新启用`)
      }
    } catch (e) {
      message.error(errMsg(e, '切换模块失败'))
    } finally {
      setBusyCode('')
    }
  })

  const onSwitchChange = (mod, checked) => {
    const now = Date.now()
    if (now < switchGuardRef.current) return
    switchGuardRef.current = now + 500
    if (checked) {
      doToggle(mod, true)
      return
    }
    const dependents = modules.filter((m) => m.code !== mod.code && m.enabled && dependsOn(m, mod.code))
    if (dependents.length) {
      message.warning(`请先停用依赖「${mod.name}」的模块：${dependents.map((m) => m.name).join('、')}`)
      return
    }
    if (confirmOpenRef.current) return
    confirmOpenRef.current = true
    modal.confirm({
      title: `停用「${mod.name}」？`,
      icon: <LockOutlined style={{ color: 'var(--warning)' }} />,
      content: (
        <div className="module-confirm-copy">
          <p>停用后左侧菜单会隐藏该模块，相关页面与接口停止服务，<b>历史数据完整保留</b>。</p>
          <p>需要时可随时重新启用，无需重新安装或迁移数据。</p>
        </div>
      ),
      okText: '确认停用',
      cancelText: '取消',
      okButtonProps: { danger: true },
      centered: true,
      afterClose: () => { confirmOpenRef.current = false },
      onOk: () => doToggle(mod, false),
    })
  }

  const refreshAll = async () => {
    await load()
    await reloadMeta()
  }

  return (
    <div className="modules-page">
      <div className="page-head">
        <div>
          <h1 className="page-title">功能模块</h1>
          <div className="page-desc">
            按企业实际业务启用功能，只保留用得上的入口；停用模块不会删除任何历史数据。
          </div>
        </div>
        <Space>
          <Button icon={<ReloadOutlined />} loading={loading} onClick={refreshAll}>刷新</Button>
        </Space>
      </div>

      <div className="module-summary">
        <div className="module-summary-card">
          <span className="module-summary-label">已启用模块</span>
          <strong className="module-summary-value">{enabledCount}<small> / {modules.length} 项</small></strong>
        </div>
        <div className="module-summary-card">
          <span className="module-summary-label">基础记账</span>
          <strong className="module-summary-value">始终开启<small> 必选</small></strong>
        </div>
        <div className="module-summary-card">
          <span className="module-summary-label">停用策略</span>
          <strong className="module-summary-value">保留数据<small> 可恢复</small></strong>
        </div>
      </div>

      <Alert
        className="module-tip"
        type="info"
        showIcon
        message="启用子功能时会自动启用它依赖的模块；停用被依赖的模块前，需要先停用依赖它的模块。所有开关变更都会写入操作日志。"
      />

      {loading && !modules.length ? (
        <div className="module-grid">
          {[0, 1, 2, 3].map((i) => (
            <div className="module-card module-card-skeleton" key={i}><Skeleton active paragraph={{ rows: 3 }} /></div>
          ))}
        </div>
      ) : (
        <div className="module-groups">
          {groups.map(([group, items]) => (
            <section className="module-group" key={group}>
              <div className="module-group-head">
                <div>
                  <h3>{group}</h3>
                  <p>{GROUP_META[group] || '按需启用该分组下的功能模块。'}</p>
                </div>
                <span className="module-group-count">
                  <CheckCircleFilled /> {items.filter((m) => m.enabled).length} / {items.length} 已启用
                </span>
              </div>

              <div className={`module-grid ${items.length === 1 ? 'is-single' : ''}`}>
                {items.map((m) => {
                  const deps = (m.requires || []).map((code) => byCode[code]?.name || code)
                  const isBusy = busyCode === m.code
                  return (
                    <article
                      key={m.code}
                      className={[
                        'module-card',
                        m.enabled ? 'is-enabled' : 'is-disabled',
                        m.kind === 'submodule' ? 'is-submodule' : '',
                      ].filter(Boolean).join(' ')}
                    >
                      <div className="module-card-top">
                        <div className="module-icon">{MODULE_ICONS[m.code] || <AppstoreOutlined />}</div>
                        <div className="module-identity">
                          <div className="module-name-row">
                            <span className="module-name">{m.name}</span>
                            {m.kind === 'submodule' ? <Tag bordered={false} className="module-kind-tag">子功能</Tag> : null}
                            {m.locked ? <Tag color="blue" bordered={false}>基础必选</Tag> : null}
                          </div>
                          <span className="module-code">{m.code}</span>
                        </div>
                        {m.locked ? (
                          <Tooltip title="基础记账为必选模块，不能停用">
                            <span className="module-switch-locked"><Switch checked disabled size="small" /></span>
                          </Tooltip>
                        ) : (
                          <Switch
                            checked={m.enabled}
                            loading={isBusy}
                            disabled={!!busyCode && !isBusy}
                            onChange={(checked) => onSwitchChange(m, checked)}
                            aria-label={`切换${m.name}`}
                          />
                        )}
                      </div>

                      <p className="module-desc">{m.description}</p>

                      <div className="module-card-foot">
                        <div className="module-tags">
                          <Tag color={m.enabled ? 'green' : 'default'} bordered={false}>
                            {m.enabled ? '已启用' : '已停用'}
                          </Tag>
                          {deps.length ? <span className="module-dependency">依赖：{deps.join('、')}</span> : null}
                        </div>
                        <span
                          className="module-updated"
                          title={m.updated_by ? `${m.updated_by} 修改于 ${formatTime(m.updated_at)}` : '沿用系统默认配置'}
                        >
                          {m.updated_at ? `${m.updated_by || '系统'} · ${formatTime(m.updated_at)}` : '默认配置'}
                        </span>
                      </div>
                    </article>
                  )
                })}
              </div>
            </section>
          ))}
        </div>
      )}

      {user?.role !== 'admin' ? (
        <Alert type="warning" showIcon message="仅管理员可以修改功能模块开关。" style={{ marginTop: 14 }} />
      ) : null}
    </div>
  )
}