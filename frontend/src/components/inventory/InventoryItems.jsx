import React, { useContext, useEffect, useState } from 'react'
import {
  App as AntApp, Button, Drawer, Form, Input, InputNumber, Select, Space, Switch, Table, Tag,
} from 'antd'
import { PlusOutlined, ReloadOutlined } from '@ant-design/icons'
import { api, errMsg, fmt } from '../../api'
import { AppCtx } from '../../context'
import { RATES, accountOptionLabel, qtyText, taxRateLabel } from './shared'
import useSubmitLock from '../../hooks/useSubmitLock'

export default function InventoryItems({ invMeta, rev, reload, readOnly }) {
  const { readOnly: ctxReadOnly } = useContext(AppCtx)
  const ro = readOnly ?? ctxReadOnly
  const [rows, setRows] = useState([])
  const [loading, setLoading] = useState(false)
  const [open, setOpen] = useState(false)
  const [editing, setEditing] = useState(null)
  const [form] = Form.useForm()
  const saveLock = useSubmitLock()
  const { message } = AntApp.useApp()

  const load = async () => {
    setLoading(true)
    try {
      const r = await api.inventoryItems()
      setRows(r.rows || [])
    } catch (e) {
      message.error(errMsg(e))
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    load()
  }, [rev])

  const openNew = () => {
    setEditing(null)
    form.resetFields()
    form.setFieldsValue({ category: 'goods', uom: '个', tax_rate: 1300, valuation_method: 'moving_avg', enabled: true })
    setOpen(true)
  }

  const openEdit = (r) => {
    setEditing(r)
    form.setFieldsValue({
      code: r.code,
      name: r.name,
      spec: r.spec,
      category: r.category,
      uom: r.uom,
      tax_rate: r.tax_rate,
      valuation_method: r.valuation_method,
      inventory_account_id: r.inventory_account_id || undefined,
      enabled: r.enabled,
      remark: r.remark,
    })
    setOpen(true)
  }

  const submit = () => saveLock(async () => {
    let v
    try {
      v = await form.validateFields()
    } catch {
      return
    }
    const payload = {
      ...v,
      inventory_account_id: v.inventory_account_id || null,
    }
    try {
      if (editing) await api.updateInventoryItem(editing.id, payload)
      else await api.createInventoryItem(payload)
      message.success('已保存')
      setOpen(false)
      await load()
      await reload()
    } catch (e) {
      message.error(errMsg(e))
    }
  })

  const columns = [
    { title: '编码', dataIndex: 'code', width: 82, render: (v) => <span className="mono-num">{v}</span> },
    {
      title: '名称', dataIndex: 'name', ellipsis: true,
      render: (v, r) => (
        <div>
          <div style={{ fontWeight: 500 }}>{v}</div>
          {r.spec ? <div style={{ fontSize: 11, color: 'var(--muted-soft)' }}>{r.spec}</div> : null}
        </div>
      ),
    },
    { title: '类别', dataIndex: 'category_label', width: 80, render: (v) => <Tag>{v}</Tag> },
    { title: '单位', dataIndex: 'uom', width: 52, align: 'center' },
    { title: '税率', dataIndex: 'tax_rate', width: 64, align: 'center', render: (v) => <Tag color="blue">{taxRateLabel(v)}</Tag> },
    {
      title: '计价方法', dataIndex: 'valuation_method_label', width: 112,
      render: (v) => <span style={{ fontSize: 12 }}>{v}</span>,
    },
    {
      title: '存货科目', dataIndex: 'inventory_account', width: 128, ellipsis: true,
      render: (v) => (v?.code ? <span style={{ fontSize: 12 }}><span className="mono-num">{v.code}</span> {v.name}</span> : '—'),
    },
    {
      title: '结存数量', dataIndex: 'stock_qty', width: 92, align: 'right', className: 'num',
      render: (v, r) => <span className="mono-num">{qtyText(v)} <span style={{ color: 'var(--muted-soft)', fontSize: 11 }}>{r.uom}</span></span>,
    },
    {
      title: '结存金额', dataIndex: 'stock_amount', width: 104, align: 'right', className: 'num',
      render: (v) => <span className="mono-num">{fmt(v)}</span>,
    },
    {
      title: '状态', dataIndex: 'enabled', width: 62, align: 'center',
      render: (v) => (v ? <Tag color="green">启用</Tag> : <Tag>停用</Tag>),
    },
    ...(ro ? [] : [{
      title: '', width: 52, align: 'right', fixed: 'right',
      render: (_, r) => <a onClick={() => openEdit(r)}>编辑</a>,
    }]),
  ]

  // 四种计价方法（P2 全部开放）
  const methodOptions = (invMeta?.valuation_methods || []).map((m) => ({
    value: m.value,
    label: m.label,
    disabled: !m.supported,
  }))

  return (
    <div>
      <div className="inv-toolbar">
        <span style={{ fontSize: 12, color: 'var(--muted)' }}>
          共 {rows.length} 个存货 · 计价方法：移动加权平均 / 先进先出 / 月末一次加权平均 / 个别计价（按批次）
        </span>
        <Space>
          <Button size="small" icon={<ReloadOutlined />} aria-label="刷新存货档案" onClick={load} />
          {!ro ? <Button size="small" type="primary" icon={<PlusOutlined />} onClick={openNew}>新增存货</Button> : null}
        </Space>
      </div>

      <Table
        rowKey="id"
        size="small"
        loading={loading}
        columns={columns}
        dataSource={rows}
        pagination={{ pageSize: 30, size: 'small', showTotal: (t) => `共 ${t} 个存货` }}
        scroll={{ x: 992, y: 'calc(100vh - 380px)' }}
      />

      <Drawer
        title={editing ? `编辑存货 · ${editing.name}` : '新增存货'}
        open={open}
        onClose={() => setOpen(false)}
        width={540}
        extra={<Button type="primary" size="small" onClick={submit}>保存</Button>}
      >
        <Form form={form} layout="vertical" size="small">
          <Space.Compact style={{ width: '100%' }}>
            <Form.Item name="code" label="存货编码" rules={[{ required: true, message: '必填' }]} style={{ width: '40%' }}>
              <Input placeholder="如 A001" />
            </Form.Item>
            <Form.Item name="name" label="存货名称" rules={[{ required: true, message: '必填' }]} style={{ width: '60%' }}>
              <Input />
            </Form.Item>
          </Space.Compact>
          <Form.Item name="spec" label="规格型号">
            <Input />
          </Form.Item>
          <Space.Compact style={{ width: '100%' }}>
            <Form.Item name="category" label="存货类别" rules={[{ required: true }]} style={{ width: '40%' }}>
              <Select options={(invMeta?.item_categories || []).map((c) => ({ value: c.value, label: c.label }))} />
            </Form.Item>
            <Form.Item name="uom" label="计量单位" rules={[{ required: true, message: '必填' }]} style={{ width: '25%' }}>
              <Input placeholder="个 / 千克 / 台" />
            </Form.Item>
            <Form.Item name="tax_rate" label="税率" style={{ width: '35%' }}>
              <Select options={RATES} />
            </Form.Item>
          </Space.Compact>
          <Form.Item
            name="valuation_method"
            label="计价方法"
            rules={[{ required: true }]}
            extra="存货一旦有库存流水，计价方法不可再修改"
          >
            <Select options={methodOptions} />
          </Form.Item>
          <Form.Item name="inventory_account_id" label="存货科目" extra="留空按类别自动匹配（原材料→1403.01 / 库存商品→1405.01 等）">
            <Select
              allowClear
              placeholder="按类别自动匹配"
              options={(invMeta?.inventory_accounts || []).map((a) => ({ value: a.id, label: accountOptionLabel(a) }))}
            />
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