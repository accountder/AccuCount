import React, { useState } from 'react'
import {
  App as AntApp, Button, Drawer, Form, Input, Select, Space, Switch, Table, Tag,
} from 'antd'
import { PlusOutlined, ReloadOutlined } from '@ant-design/icons'
import { api, errMsg } from '../../api'
import useSubmitLock from '../../hooks/useSubmitLock'

export default function InventoryWarehouses({ invMeta, reload, readOnly }) {
  const [open, setOpen] = useState(false)
  const [editing, setEditing] = useState(null)
  const [form] = Form.useForm()
  const saveLock = useSubmitLock()
  const { message } = AntApp.useApp()
  const rows = invMeta?.warehouses || []
  const kinds = invMeta?.warehouse_kinds || []

  const openNew = () => {
    setEditing(null)
    form.resetFields()
    form.setFieldsValue({ kind: 'normal', enabled: true })
    setOpen(true)
  }

  const openEdit = (r) => {
    setEditing(r)
    form.setFieldsValue(r)
    setOpen(true)
  }

  const submit = () => saveLock(async () => {
    let v
    try {
      v = await form.validateFields()
    } catch {
      return
    }
    try {
      if (editing) await api.updateWarehouse(editing.id, v)
      else await api.createWarehouse(v)
      message.success('已保存')
      setOpen(false)
      await reload()
    } catch (e) {
      message.error(errMsg(e))
    }
  })

  const columns = [
    { title: '编码', dataIndex: 'code', width: 110, render: (v) => <span className="mono-num">{v}</span> },
    { title: '仓库名称', dataIndex: 'name', render: (v) => <span style={{ fontWeight: 500 }}>{v}</span> },
    {
      title: '类型', dataIndex: 'kind_label', width: 110,
      render: (v, r) => <Tag color={r.kind === 'wip' ? 'purple' : r.kind === 'consignment' ? 'cyan' : 'default'}>{v}</Tag>,
    },
    { title: '备注', dataIndex: 'remark', ellipsis: true, render: (v) => v || '—' },
    {
      title: '状态', dataIndex: 'enabled', width: 70, align: 'center',
      render: (v) => (v ? <Tag color="green">启用</Tag> : <Tag>停用</Tag>),
    },
    ...(readOnly ? [] : [{
      title: '', width: 60, align: 'right',
      render: (_, r) => <a onClick={() => openEdit(r)}>编辑</a>,
    }]),
  ]

  return (
    <div>
      <div className="inv-toolbar">
        <span style={{ fontSize: 12, color: 'var(--muted)' }}>
          仓库是库存流水的核算维度；在制品仓（WIP）与委外仓将在制造 / 委外阶段启用
        </span>
        <Space>
          <Button size="small" icon={<ReloadOutlined />} aria-label="刷新仓库档案" onClick={reload} />
          {!readOnly ? <Button size="small" type="primary" icon={<PlusOutlined />} onClick={openNew}>新增仓库</Button> : null}
        </Space>
      </div>
      <Table
        rowKey="id"
        size="small"
        columns={columns}
        dataSource={rows}
        pagination={false}
        scroll={{ x: 720 }}
      />
      <Drawer
        title={editing ? `编辑仓库 · ${editing.name}` : '新增仓库'}
        open={open}
        onClose={() => setOpen(false)}
        width={460}
        extra={<Button type="primary" size="small" onClick={submit}>保存</Button>}
      >
        <Form form={form} layout="vertical" size="small">
          <Space.Compact style={{ width: '100%' }}>
            <Form.Item name="code" label="仓库编码" rules={[{ required: true, message: '必填' }]} style={{ width: '42%' }}>
              <Input placeholder="如 WH01" />
            </Form.Item>
            <Form.Item name="name" label="仓库名称" rules={[{ required: true, message: '必填' }]} style={{ width: '58%' }}>
              <Input placeholder="如 主仓" />
            </Form.Item>
          </Space.Compact>
          <Form.Item name="kind" label="仓库类型" rules={[{ required: true }]}>
            <Select options={kinds.map((k) => ({ value: k.value, label: k.label }))} />
          </Form.Item>
          <Form.Item name="enabled" label="启用" valuePropName="checked">
            <Switch aria-label="启用状态" />
          </Form.Item>
          <Form.Item name="remark" label="备注">
            <Input.TextArea rows={2} />
          </Form.Item>
        </Form>
      </Drawer>
    </div>
  )
}