import React, { useContext, useEffect, useMemo, useState } from 'react'
import {
  Alert, App as AntApp, Button, Drawer, Form, Input, InputNumber, Popconfirm, Select,
  Space, Switch, Table, Tag,
} from 'antd'
import { DeleteOutlined, EditOutlined, PlusOutlined, ReloadOutlined, SearchOutlined } from '@ant-design/icons'
import { api, errMsg } from '../../api'
import { AppCtx } from '../../context'
import useSubmitLock from '../../hooks/useSubmitLock'
import { itemSelectOptions, itemText } from './shared'
import { ItemSelect } from '../MasterSelects'
import { qtyText } from '../trade/shared'

const lossText = (lr) => {
  const n = Number(lr) || 0
  if (!n) return ''
  return `${Math.round((n / 100) * 100) / 100}%`
}

export default function MfgBoms({ mm, reloadKey, onChanged, onRefresh }) {
  const { readOnly } = useContext(AppCtx)
  const { message } = AntApp.useApp()
  const actionLock = useSubmitLock(600)
  const [rows, setRows] = useState([])
  const [loading, setLoading] = useState(false)
  const [qInput, setQInput] = useState('')
  const [q, setQ] = useState('')
  const [open, setOpen] = useState(false)
  const [editing, setEditing] = useState(null)
  const [saving, setSaving] = useState(false)
  const [form] = Form.useForm()
  const watchedItemId = Form.useWatch('item_id', form)
  const itemById = useMemo(() => {
    const m = {}
    ;(mm?.items || []).forEach((i) => { m[i.id] = i })
    return m
  }, [mm])
  const itemOptions = useMemo(() => itemSelectOptions(mm?.items), [mm])
  const productLine = useMemo(() => {
    const it = itemById[watchedItemId]
    return it ? `${it.code} ${it.name} · ${it.uom || ''}` : ''
  }, [watchedItemId, itemById])

  const load = async (keyword = q) => {
    setLoading(true)
    try {
      const r = await api.manufacturingBoms({ q: keyword || undefined })
      setRows(r.rows || [])
    } catch (e) {
      message.error(errMsg(e))
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => { load() }, [reloadKey])
  useEffect(() => { load(q) }, [q])

  useEffect(() => {
    if (!open) return
    form.resetFields()
    if (editing) {
      form.setFieldsValue({
        item_id: editing.item_id,
        qty: editing.qty,
        version: editing.version,
        enabled: editing.enabled,
        note: editing.note || '',
        lines: (editing.lines || []).map((l) => ({
          item_id: l.item_id,
          qty: l.qty,
          loss_percent: (Number(l.loss_rate) || 0) / 100,
          note: l.note || '',
        })),
      })
    } else {
      form.setFieldsValue({
        item_id: undefined,
        qty: 1,
        version: 'V1.0',
        enabled: true,
        note: '',
        lines: [{ item_id: undefined, qty: undefined, loss_percent: 0, note: '' }],
      })
    }
    // 仅在抽屉打开时初始化表单
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, editing])

  const openNew = () => {
    onRefresh?.()
    setEditing(null)
    setOpen(true)
  }

  const openEdit = (bom) => {
    onRefresh?.()
    setEditing(bom)
    setOpen(true)
  }

  const locked = !!editing?.referenced

  const save = () => actionLock(async () => {
    let v
    try {
      v = await form.validateFields()
    } catch {
      return
    }
    const lines = (v.lines || [])
      .filter((l) => l.item_id && Number(l.qty) > 0)
      .map((l) => ({
        item_id: l.item_id,
        qty: Number(l.qty),
        loss_rate: Math.round((Number(l.loss_percent) || 0) * 100),
        note: l.note || '',
      }))
    setSaving(true)
    try {
      if (editing) {
        if (editing.referenced) {
          await api.updateManufacturingBom(editing.id, {
            enabled: v.enabled,
            note: v.note || '',
          })
          message.success('BOM 已被工单引用，仅更新了启用状态与备注')
        } else {
          await api.updateManufacturingBom(editing.id, {
            item_id: v.item_id,
            qty: Number(v.qty),
            version: v.version || 'V1.0',
            enabled: v.enabled,
            note: v.note || '',
            lines,
          })
          message.success('BOM 已更新')
        }
      } else {
        await api.createManufacturingBom({
          item_id: v.item_id,
          qty: Number(v.qty),
          version: v.version || 'V1.0',
          enabled: v.enabled,
          note: v.note || '',
          lines,
        })
        message.success('BOM 已创建')
      }
      setOpen(false)
      await load()
      onChanged?.()
    } catch (e) {
      message.error(errMsg(e))
    } finally {
      setSaving(false)
    }
  })

  const doToggle = (bom, enabled) => actionLock(async () => {
    try {
      await api.updateManufacturingBom(bom.id, { enabled })
      message.success(enabled ? 'BOM 已启用' : 'BOM 已停用')
      await load()
      onChanged?.()
    } catch (e) {
      message.error(errMsg(e))
    }
  })

  const doDelete = (bom) => actionLock(async () => {
    try {
      await api.deleteManufacturingBom(bom.id)
      message.success('BOM 已删除')
      await load()
      onChanged?.()
    } catch (e) {
      message.error(errMsg(e))
    }
  })

  const lineSummary = (bom) => {
    if (!bom.lines?.length) return <span style={{ color: 'var(--muted-soft)' }}>—</span>
    return (
      <span className="mfg-lines-text">
        {bom.lines.map((l) => (
          <span key={l.id || l.item_id} className="mfg-line-chip">
            <span className="mono-num">{l.item_code}</span> {l.item_name} ×{qtyText(l.qty)}{l.uom}
            {Number(l.loss_rate) > 0 ? <em> 损耗{lossText(l.loss_rate)}</em> : null}
          </span>
        ))}
      </span>
    )
  }

  const columns = [
    {
      title: 'BOM 单号', dataIndex: 'doc_no', width: 132,
      render: (v, r) => (
        <div>
          <span className="mono-num">{v}</span>
          {r.referenced ? <div style={{ marginTop: 3 }}><Tag color="geekblue" style={{ marginInlineEnd: 0, fontSize: 11 }}>已被工单引用</Tag></div> : null}
        </div>
      ),
    },
    {
      title: '成品', width: 200,
      render: (_, r) => (
        <div>
          <div><span className="mono-num">{r.item_code}</span> {r.item_name}</div>
          <div style={{ fontSize: 11, color: 'var(--muted-soft)' }}>产出 {qtyText(r.qty)} {r.uom} · 版本 {r.version}</div>
        </div>
      ),
    },
    { title: '原料配方（单位产出用量 / 标准损耗）', ellipsis: true, render: (_, r) => lineSummary(r) },
    {
      title: '状态', dataIndex: 'enabled', width: 76,
      render: (v) => (v ? <Tag color="green">启用</Tag> : <Tag>停用</Tag>),
    },
    { title: '备注', dataIndex: 'note', width: 140, ellipsis: true, render: (v) => v || '—' },
    {
      title: '', width: 156, align: 'right', fixed: 'right',
      render: (_, r) => (
        <Space size={8}>
          {!readOnly ? <a onClick={() => openEdit(r)}>编辑</a> : null}
          {!readOnly ? (
            <a onClick={() => doToggle(r, !r.enabled)}>{r.enabled ? '停用' : '启用'}</a>
          ) : null}
          {!readOnly ? (
            r.referenced ? (
              <span style={{ color: 'var(--muted-soft)', fontSize: 12 }} title="已被生产工单引用，不可删除">删除</span>
            ) : (
              <Popconfirm title="删除该 BOM？" onConfirm={() => doDelete(r)}>
                <a style={{ color: 'var(--danger)' }}>删除</a>
              </Popconfirm>
            )
          ) : null}
        </Space>
      ),
    },
  ]

  return (
    <div>
      <div className="inv-toolbar">
        <Space wrap size={8}>
          <Input
            size="small" allowClear prefix={<SearchOutlined style={{ color: 'var(--muted-soft)' }} />}
            placeholder="BOM 单号 / 备注" style={{ width: 190 }}
            value={qInput} onChange={(e) => setQInput(e.target.value)}
            onPressEnter={() => setQ(qInput)}
          />
          <Button size="small" onClick={() => setQ(qInput)}>查询</Button>
          <Button size="small" icon={<ReloadOutlined />} aria-label="刷新 BOM 列表" onClick={() => load()} />
        </Space>
        <Space>
          {!readOnly ? (
            <Button
              size="small" type="primary" icon={<PlusOutlined />} onClick={openNew}
            >
              新增 BOM
            </Button>
          ) : null}
        </Space>
      </div>

      <Table
        rowKey="id" size="small" loading={loading} columns={columns} dataSource={rows}
        scroll={{ x: 1180 }}
        pagination={{ pageSize: 10, size: 'small', showTotal: (t) => `共 ${t} 个 BOM` }}
        locale={{ emptyText: '暂无 BOM，点击右上角「新增 BOM」定义成品与原料配方' }}
      />

      <Drawer
        title={editing ? `编辑 BOM · ${editing.doc_no}` : '新增 BOM'}
        open={open} onClose={() => setOpen(false)} width={920}
        extra={<Button type="primary" size="small" loading={saving} onClick={save}>保存</Button>}
      >
        {locked ? (
          <Alert
            type="warning" showIcon style={{ marginBottom: 12 }}
            message="该 BOM 已被生产工单引用"
            description="为保证工单用料口径一致，仅可修改启用状态与备注；成品、版本、产出数量与原料配方已锁定。如需调整配方，请新建一个 BOM 版本。"
          />
        ) : null}
        <Form form={form} layout="vertical" size="small">
          <div className="mfg-form-row">
            <Form.Item
              name="item_id" label="成品存货" style={{ flex: 1 }}
              rules={[{ required: true, message: '请选择成品存货' }]}
            >
              <ItemSelect
                placeholder={locked ? '选择生产的成品' : '选择生产的成品（可下拉新增）'}
                options={itemOptions}
                defaultCategory="goods"
                onRefresh={onRefresh}
                disabled={locked}
              />
            </Form.Item>
            <Form.Item name="qty" label="BOM 产出数量" rules={[{ required: true, message: '请输入产出数量' }]} style={{ width: 150 }}>
              <InputNumber min={0.0001} step={1} style={{ width: '100%' }} disabled={locked} />
            </Form.Item>
            <Form.Item name="version" label="版本" rules={[{ required: true, message: '请输入版本号' }]} style={{ width: 120 }}>
              <Input placeholder="V1.0" maxLength={20} disabled={locked} />
            </Form.Item>
            <Form.Item name="enabled" label="启用" valuePropName="checked" style={{ width: 70 }}>
              <Switch size="small" />
            </Form.Item>
          </div>
          {productLine ? (
            <div style={{ marginBottom: 8, fontSize: 12, color: 'var(--muted)' }}>
              成品：<b>{productLine}</b>（单位用量按 1 单位产出的原料消耗，含标准损耗率）
            </div>
          ) : null}
          <div className="inv-section-title">原料配方</div>
          <Form.List
            name="lines"
            rules={[{
              validator: async (_, value) => {
                const valid = (value || []).filter((l) => l && l.item_id && Number(l.qty) > 0)
                if (!valid.length) throw new Error('请至少添加一行原料明细')
                if (watchedItemId && valid.some((l) => l.item_id === watchedItemId)) {
                  throw new Error('原料不能与成品相同')
                }
              },
            }]}
          >
            {(fields, { add, remove }, { errors }) => (
              <>
                <div className="mfg-line-head mfg-line-head-bom">
                  <span>原料存货</span>
                  <span>单位用量</span>
                  <span>损耗率（%）</span>
                  <span>备注</span>
                  <span />
                </div>
                {fields.map((field) => (
                  <div key={field.key} className="mfg-line-row mfg-line-row-bom">
                    <Form.Item
                      {...field} name={[field.name, 'item_id']}
                      rules={[{ required: true, message: '请选择原料' }]} style={{ marginBottom: 6 }}
                    >
                      <ItemSelect
                        placeholder={locked ? '选择原料存货' : '选择原料存货（可下拉新增）'}
                        options={itemOptions}
                        defaultCategory="raw"
                        onRefresh={onRefresh}
                        disabled={locked}
                      />
                    </Form.Item>
                    <Form.Item
                      {...field} name={[field.name, 'qty']}
                      rules={[{ required: true, message: '请输入用量' }]} style={{ marginBottom: 6 }}
                    >
                      <InputNumber min={0} step={1} style={{ width: '100%' }} placeholder="用量" disabled={locked} />
                    </Form.Item>
                    <Form.Item {...field} name={[field.name, 'loss_percent']} style={{ marginBottom: 6 }}>
                      <InputNumber min={0} max={99.99} step={0.5} precision={2} style={{ width: '100%' }} placeholder="0" disabled={locked} />
                    </Form.Item>
                    <Form.Item {...field} name={[field.name, 'note']} style={{ marginBottom: 6 }}>
                      <Input placeholder="选填" maxLength={100} disabled={locked} />
                    </Form.Item>
                    <Button
                      type="text" danger size="small" icon={<DeleteOutlined />}
                      disabled={fields.length <= 1 || locked}
                      onClick={() => remove(field.name)}
                    />
                  </div>
                ))}
                <Form.ErrorList errors={errors} />
                <Button
                  size="small" type="dashed" icon={<PlusOutlined />} style={{ marginTop: 8 }}
                  disabled={locked}
                  onClick={() => add({ item_id: undefined, qty: undefined, loss_percent: 0, note: '' })}
                >
                  添加原料行
                </Button>
              </>
            )}
          </Form.List>
          <Form.Item name="note" label="备注" style={{ marginTop: 14 }}>
            <Input.TextArea rows={2} maxLength={200} placeholder="选填，如适用产品型号 / 工艺说明" />
          </Form.Item>
          <div className="inv-lines-note">
            标准用量 = 单位用量 × 工单数量 ×（1 + 损耗率）；工单领料时按此计算「应领数量」并与实际领料对比。
            原料与成品可在下拉底部直接新增（成品默认「库存商品」、原料默认「原材料」），也可到「库存管理 → 存货档案」统一维护。
          </div>
        </Form>
        {!locked ? null : (
          <div style={{ marginTop: 12, fontSize: 12, color: 'var(--muted-soft)' }}>
            <EditOutlined /> 提示：需修改配方时请停用旧 BOM 并新建版本。
          </div>
        )}
      </Drawer>
    </div>
  )
}