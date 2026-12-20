import React, { useCallback, useContext, useEffect, useMemo, useState } from 'react'
import {
  Alert, App as AntApp, Button, Card, Form, Input, InputNumber, Modal, Popconfirm, Select,
  Space, Switch, Table, Tag,
} from 'antd'
import { PlusOutlined, ReloadOutlined } from '@ant-design/icons'
import { api, errMsg } from '../../api'
import { AppCtx } from '../../context'
import useSubmitLock from '../../hooks/useSubmitLock'

const optList = (obj) => Object.entries(obj || {}).map(([value, label]) => ({ value, label }))

export default function RulesAdmin({ aiMeta, onMetaChange }) {
  const { readOnly } = useContext(AppCtx)
  const { message } = AntApp.useApp()
  const [rows, setRows] = useState([])
  const [loading, setLoading] = useState(false)
  const [modalOpen, setModalOpen] = useState(false)
  const [editing, setEditing] = useState(null)
  const [saving, setSaving] = useState(false)
  const [form] = Form.useForm()
  const isDefault = Form.useWatch('is_default', form)
  const saveLock = useSubmitLock(600)
  const toggleLock = useSubmitLock(600)
  const removeLock = useSubmitLock(600)

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const r = await api.aiRules()
      setRows(r.rows || [])
    } catch (e) {
      message.error(errMsg(e, '加载规则失败'))
    } finally {
      setLoading(false)
    }
  }, [message])

  useEffect(() => { load() }, [load])

  const accountOptions = useMemo(() => {
    const list = [...(aiMeta?.accounts || [])]
    list.sort((a, b) => String(a.code).localeCompare(String(b.code)))
    return list.map((a) => ({ value: a.id, label: `${a.code} ${a.name}` }))
  }, [aiMeta])

  const openNew = () => {
    setEditing(null)
    form.resetFields()
    form.setFieldsValue({
      priority: 50, enabled: true, direction: '', category: 'expense', keyword: '', is_default: false, remark: '',
    })
    setModalOpen(true)
  }

  const openEdit = (row) => {
    setEditing(row)
    form.resetFields()
    form.setFieldsValue({
      code: row.code,
      name: row.name,
      priority: row.priority,
      enabled: row.enabled,
      direction: row.direction || '',
      category: row.category || '',
      keyword: row.keyword || '',
      debit_account_id: row.debit_account_id,
      credit_account_id: row.credit_account_id,
      is_default: row.is_default,
      remark: row.remark || '',
    })
    setModalOpen(true)
  }

  const submit = () => saveLock(async () => {
    try {
      const vals = await form.validateFields()
      const payload = {
        ...vals,
        direction: vals.direction || '',
        category: vals.category || '',
        keyword: vals.is_default ? '' : (vals.keyword || ''),
        remark: vals.remark || '',
        priority: Number(vals.priority || 0),
      }
      setSaving(true)
      if (editing) {
        await api.aiUpdateRule(editing.id, payload)
        message.success(`规则 ${payload.name} 已更新`)
      } else {
        await api.aiCreateRule(payload)
        message.success(`规则 ${payload.name} 已新增`)
      }
      setModalOpen(false)
      await load()
      if (onMetaChange) onMetaChange()
    } catch (e) {
      if (e?.errorFields) return
      message.error(errMsg(e, '保存规则失败'))
    } finally {
      setSaving(false)
    }
  })

  const toggleEnabled = (row, checked) => toggleLock(async () => {
    try {
      await api.aiUpdateRule(row.id, { enabled: checked })
      message.success(`${row.name} 已${checked ? '启用' : '停用'}`)
      await load()
      if (onMetaChange) onMetaChange()
    } catch (e) {
      message.error(errMsg(e, '更新启用状态失败'))
    }
  })

  const removeRule = (row) => removeLock(async () => {
    try {
      await api.aiDeleteRule(row.id)
      message.success(`规则 ${row.name} 已删除`)
      await load()
      if (onMetaChange) onMetaChange()
    } catch (e) {
      message.error(errMsg(e, '删除规则失败'))
    }
  })

  const columns = [
    { title: '优先级', dataIndex: 'priority', width: 72, sorter: (a, b) => a.priority - b.priority },
    {
      title: '规则',
      key: 'rule',
      width: 170,
      render: (_, r) => (
        <div>
          <b>{r.name}</b>
          {r.is_default ? <Tag color="purple" style={{ marginLeft: 6 }}>兜底默认</Tag> : null}
          <div className="ai-sub">{r.code}</div>
        </div>
      ),
    },
    {
      title: '适用条件',
      key: 'cond',
      width: 124,
      render: (_, r) => (
        <Space size={4} wrap>
          <Tag>{r.direction_label || '不限方向'}</Tag>
          <Tag>{r.category_label || '不限分类'}</Tag>
        </Space>
      ),
    },
    {
      title: '匹配关键词',
      dataIndex: 'keyword',
      render: (v, r) => (r.is_default ? (
        <span className="ai-muted">无关键词命中时使用</span>
      ) : (
        <Space size={4} wrap>
          {String(v || '').split('|').filter(Boolean).map((k) => <Tag key={k}>{k}</Tag>)}
        </Space>
      )),
    },
    {
      title: '借 / 贷科目',
      key: 'accounts',
      width: 220,
      render: (_, r) => (
        <div style={{ lineHeight: 1.65 }}>
          <div style={{ display: 'flex', gap: 6 }}>
            <span className="ai-muted" style={{ flex: '0 0 auto' }}>借</span>
            <span>{r.debit_account_code} {r.debit_account_name}</span>
          </div>
          <div style={{ display: 'flex', gap: 6 }}>
            <span className="ai-muted" style={{ flex: '0 0 auto' }}>贷</span>
            <span>{r.credit_account_code} {r.credit_account_name}</span>
          </div>
        </div>
      ),
    },
    {
      title: '启用',
      dataIndex: 'enabled',
      width: 60,
      render: (v, r) => (
        <Switch
          size="small"
          checked={!!v}
          disabled={readOnly}
          onChange={(checked) => toggleEnabled(r, checked)}
        />
      ),
    },
    {
      title: '操作',
      key: 'actions',
      width: 100,
      fixed: 'right',
      render: (_, r) => (
        <Space size={8}>
          <Button type="link" size="small" style={{ padding: 0 }} disabled={readOnly} onClick={() => openEdit(r)}>编辑</Button>
          <Popconfirm
            title={`删除规则「${r.name}」？`}
            description="删除后已生成的草稿不受影响，但新草稿将不再匹配此规则。"
            onConfirm={() => removeRule(r)}
            disabled={readOnly}
          >
            <Button type="link" size="small" style={{ padding: 0 }} danger disabled={readOnly}>删除</Button>
          </Popconfirm>
        </Space>
      ),
    },
  ]

  return (
    <div>
      <Alert
        type="info"
        showIcon
        style={{ marginBottom: 12 }}
        message="规则匹配顺序：按优先级从高到低匹配发票项目名称、备注、销售方名称中的关键词；未命中任何普通规则时回退到「兜底默认」规则（默认 管理费用-其他、贷应付账款）。"
      />
      <div className="filter-bar ai-toolbar-card">
        <span className="ai-muted">
          共 {rows.length} 条规则，启用 {rows.filter((r) => r.enabled).length} 条
          {aiMeta?.company ? ` · ${aiMeta.company.name}（${aiMeta.company.taxpayer_type_label}）` : ''}
        </span>
        <div style={{ flex: 1 }} />
        <Button icon={<ReloadOutlined />} onClick={load}>刷新</Button>
        {!readOnly ? (
          <Button type="primary" icon={<PlusOutlined />} onClick={openNew}>新增规则</Button>
        ) : null}
      </div>

      <Card size="small" bordered={false} className="ai-table-card">
        <Table
          rowKey="id"
          size="small"
          loading={loading}
          columns={columns}
          dataSource={rows}
          scroll={{ x: 920 }}
          pagination={{ pageSize: 20, showSizeChanger: false }}
        />
      </Card>

      <Modal
        title={editing ? `编辑规则 · ${editing.code}` : '新增 AI 记账规则'}
        open={modalOpen}
        onCancel={() => setModalOpen(false)}
        onOk={submit}
        confirmLoading={saving}
        okText="保存规则"
        width={700}
        destroyOnClose
      >
        <Form form={form} layout="vertical" preserve={false}>
          <div className="ai-form-grid">
            <Form.Item
              label="规则编码"
              name="code"
              rules={[{ required: true, message: '请输入规则编码' }, { pattern: /^[A-Za-z0-9_]+$/, message: '仅支持字母、数字、下划线' }]}
            >
              <Input maxLength={40} placeholder="如 EXP_TRAVEL" disabled={!!editing} />
            </Form.Item>
            <Form.Item label="规则名称" name="name" rules={[{ required: true, message: '请输入规则名称' }]}>
              <Input maxLength={80} placeholder="如 差旅费" />
            </Form.Item>
            <Form.Item label="优先级（越大越先匹配）" name="priority" rules={[{ required: true }]}>
              <InputNumber style={{ width: '100%' }} precision={0} />
            </Form.Item>
            <Form.Item label="启用" name="enabled" valuePropName="checked">
              <Switch aria-label="启用状态" />
            </Form.Item>
            <Form.Item label="适用进销项（留空=不限）" name="direction">
              <Select allowClear placeholder="不限方向" options={optList(aiMeta?.options?.directions)} />
            </Form.Item>
            <Form.Item label="适用票据分类（留空=不限）" name="category">
              <Select allowClear placeholder="不限分类" options={optList(aiMeta?.options?.categories)} />
            </Form.Item>
          </div>

          <Form.Item
            label="匹配关键词（多个用 | 分隔，命中项目名称 / 备注 / 销售方名称）"
            name="keyword"
            rules={[{ required: !isDefault, message: '非默认规则必须填写关键词' }]}
          >
            <Input maxLength={200} disabled={isDefault} placeholder="如 差旅|住宿|酒店|机票|火车票" />
          </Form.Item>

          <div className="ai-form-grid">
            <Form.Item label="借方科目（明细科目）" name="debit_account_id" rules={[{ required: true, message: '请选择借方科目' }]}>
              <Select
                showSearch
                optionFilterProp="label"
                placeholder="搜索科目编码或名称"
                options={accountOptions}
              />
            </Form.Item>
            <Form.Item label="贷方科目（明细科目）" name="credit_account_id" rules={[{ required: true, message: '请选择贷方科目' }]}>
              <Select
                showSearch
                optionFilterProp="label"
                placeholder="通常为 2202 应付账款"
                options={accountOptions}
              />
            </Form.Item>
          </div>

          <Form.Item
            label="兜底默认规则"
            name="is_default"
            valuePropName="checked"
            extra="勾选后无需关键词，仅在没有任何普通规则命中时使用；通常只保留一条。"
          >
            <Switch aria-label="启用状态" />
          </Form.Item>
          <Form.Item label="备注" name="remark">
            <Input.TextArea rows={2} maxLength={200} />
          </Form.Item>
        </Form>
      </Modal>
    </div>
  )
}