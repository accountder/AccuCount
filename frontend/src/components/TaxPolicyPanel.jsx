import React, { useContext, useEffect, useState } from 'react'
import {
  Alert, App as AntApp, Button, Card, DatePicker, Form, Input, InputNumber, Modal,
  Popconfirm, Radio, Space, Table, Tag,
} from 'antd'
import { PlusOutlined, ReloadOutlined, SaveOutlined } from '@ant-design/icons'
import dayjs from 'dayjs'
import { api, errMsg, fmt } from '../api'
import { AppCtx } from '../context'
import useSubmitLock from '../hooks/useSubmitLock'

const TYPE_OPTIONS = [
  { value: 'general', label: '一般纳税人（一般计税）' },
  { value: 'small_scale', label: '小规模纳税人（简易计税）' },
]

const typeTag = (type, label) => (
  type === 'small_scale'
    ? <Tag color="cyan">{label || '小规模纳税人'}</Tag>
    : <Tag color="blue">{label || '一般纳税人'}</Tag>
)

export default function TaxPolicyPanel({ onChanged }) {
  const { readOnly } = useContext(AppCtx)
  const { message } = AntApp.useApp()
  const [cfg, setCfg] = useState(null)
  const [cfgForm] = Form.useForm()
  const [rows, setRows] = useState([])
  const [loading, setLoading] = useState(false)
  const [savingCfg, setSavingCfg] = useState(false)
  const [modalOpen, setModalOpen] = useState(false)
  const [editing, setEditing] = useState(null)
  const [saving, setSaving] = useState(false)
  const [form] = Form.useForm()
  const actionLock = useSubmitLock(600)

  const load = async () => {
    setLoading(true)
    try {
      const [c, r] = await Promise.all([api.taxConfig(), api.taxpayerPeriods()])
      setCfg(c)
      cfgForm.setFieldsValue({ small_scale_monthly_threshold: c.small_scale_monthly_threshold })
      setRows(r.rows || [])
    } catch (e) {
      message.error(errMsg(e))
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => { load() }, [])

  useEffect(() => {
    if (!modalOpen) return
    form.resetFields()
    if (editing) {
      form.setFieldsValue({
        taxpayer_type: editing.taxpayer_type,
        effective_from: dayjs(editing.effective_from),
        effective_to: editing.effective_to ? dayjs(editing.effective_to) : undefined,
        note: editing.note || '',
      })
    } else {
      form.setFieldsValue({
        taxpayer_type: 'general',
        effective_from: undefined,
        effective_to: undefined,
        note: '',
      })
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [modalOpen, editing])

  const saveCfg = () => actionLock(async () => {
    let v
    try {
      v = await cfgForm.validateFields()
    } catch {
      return
    }
    setSavingCfg(true)
    try {
      const r = await api.saveTaxConfig({ small_scale_monthly_threshold: Number(v.small_scale_monthly_threshold) })
      setCfg(r)
      message.success('小规模纳税人月起征点已保存')
      onChanged?.()
    } catch (e) {
      message.error(errMsg(e))
    } finally {
      setSavingCfg(false)
    }
  })

  const openNew = () => {
    setEditing(null)
    setModalOpen(true)
  }

  const openEdit = (row) => {
    setEditing(row)
    setModalOpen(true)
  }

  const savePeriod = () => actionLock(async () => {
    let v
    try {
      v = await form.validateFields()
    } catch {
      return
    }
    const payload = {
      taxpayer_type: v.taxpayer_type,
      effective_from: v.effective_from.format('YYYY-MM-DD'),
      effective_to: v.effective_to ? v.effective_to.format('YYYY-MM-DD') : null,
      note: v.note || '',
    }
    if (payload.effective_to && payload.effective_to < payload.effective_from) {
      message.error('生效止日期不能早于生效起日期')
      return
    }
    setSaving(true)
    try {
      if (editing) {
        await api.updateTaxpayerPeriod(editing.id, payload)
        message.success('纳税人身份期间已更新')
      } else {
        await api.createTaxpayerPeriod(payload)
        message.success('纳税人身份期间已新增')
      }
      setModalOpen(false)
      await load()
      onChanged?.()
    } catch (e) {
      message.error(errMsg(e))
    } finally {
      setSaving(false)
    }
  })

  const doDelete = (row) => actionLock(async () => {
    try {
      await api.deleteTaxpayerPeriod(row.id)
      message.success('纳税人身份期间已删除')
      await load()
      onChanged?.()
    } catch (e) {
      message.error(errMsg(e))
    }
  })

  const columns = [
    {
      title: '纳税人身份', width: 180,
      render: (_, r) => typeTag(r.taxpayer_type, r.taxpayer_type_label),
    },
    { title: '生效起', dataIndex: 'effective_from', width: 118, render: (v) => <span className="mono-num">{v}</span> },
    {
      title: '生效止', dataIndex: 'effective_to', width: 118,
      render: (v) => (v ? <span className="mono-num">{v}</span> : <Tag color="green">长期有效</Tag>),
    },
    { title: '备注', dataIndex: 'note', ellipsis: true, render: (v) => v || '—' },
    { title: '创建人', dataIndex: 'created_by', width: 96, render: (v) => v || '—' },
    {
      title: '', width: 120, align: 'right', fixed: 'right',
      render: (_, r) => (
        <Space size={8}>
          {!readOnly ? <a onClick={() => openEdit(r)}>编辑</a> : null}
          {!readOnly ? (
            <Popconfirm title="删除该身份期间？" description="删除后该期间将回退到更早的身份期间或企业档案默认身份。" onConfirm={() => doDelete(r)}>
              <a style={{ color: 'var(--danger)' }}>删除</a>
            </Popconfirm>
          ) : null}
        </Space>
      ),
    },
  ]

  return (
    <div>
      <Alert
        type="info" showIcon style={{ marginBottom: 12 }}
        message="税务身份与征收口径说明"
        description="纳税人在不同期间可能由小规模转为一般纳税人（或反向）。系统按业务日期匹配「纳税人身份生效期间」确定每笔业务与每个税款所属期的计税身份；身份期间不得重叠，且同一时间只能有一个有效身份。切换身份时，请先将旧期间设置「生效止」，再新建新身份期间；未维护期间时使用企业档案的默认身份。"
      />

      <Card size="small" bordered={false} style={{ marginBottom: 12 }}>
        <div className="tax-cfg-row">
          <div>
            <div className="tax-cfg-title">小规模纳税人增值税月起征点（元）</div>
            <div className="tax-cfg-desc">
              小规模纳税人简易计税不含税月销售额未超过该标准时免征增值税（当前适用：<b className="mono-num">{cfg ? fmt(cfg.small_scale_monthly_threshold) : '—'}</b> 元；
              系统默认 <span className="mono-num">{fmt(cfg?.default_small_scale_monthly_threshold)}</span> 元）。
              免征税额在期末通过「结转免征增值税」凭证转入营业外收入。
            </div>
          </div>
          <Form form={cfgForm} layout="inline" size="small" disabled={readOnly}>
            <Form.Item
              name="small_scale_monthly_threshold"
              rules={[{ required: true, message: '请输入月起征点' }]}
            >
              <InputNumber min={0} step={10000} precision={2} style={{ width: 160 }} addonAfter="元" />
            </Form.Item>
            {!readOnly ? (
              <Form.Item>
                <Button type="primary" icon={<SaveOutlined />} loading={savingCfg} onClick={saveCfg}>保存标准</Button>
              </Form.Item>
            ) : null}
          </Form>
        </div>
      </Card>

      <div className="inv-toolbar">
        <Space wrap size={8}>
          <span style={{ fontSize: 13, fontWeight: 600, color: 'var(--ink-soft)' }}>纳税人身份生效期间</span>
          <span className="mfg-toolbar-hint">按生效起止日期自动匹配每个税款所属期</span>
        </Space>
        <Space>
          <Button size="small" icon={<ReloadOutlined />} aria-label="刷新纳税人身份期间" loading={loading} onClick={load} />
          {!readOnly ? (
            <Button size="small" type="primary" icon={<PlusOutlined />} onClick={openNew}>新增身份期间</Button>
          ) : null}
        </Space>
      </div>

      <Table
        rowKey="id" size="small" loading={loading} columns={columns} dataSource={rows}
        scroll={{ x: 820 }}
        pagination={{ pageSize: 10, size: 'small', showTotal: (t) => `共 ${t} 段身份期间` }}
        locale={{ emptyText: '尚未维护纳税人身份生效期间，将使用企业档案的默认纳税人身份' }}
      />

      <Modal
        open={modalOpen}
        title={editing ? '编辑纳税人身份期间' : '新增纳税人身份期间'}
        width={560}
        onCancel={() => setModalOpen(false)}
        maskClosable={false}
        footer={(
          <Space>
            <Button onClick={() => setModalOpen(false)} disabled={saving}>取消</Button>
            <Button type="primary" loading={saving} onClick={savePeriod}>保存</Button>
          </Space>
        )}
      >
        <Form form={form} layout="vertical" size="small">
          <Form.Item name="taxpayer_type" label="纳税人身份" rules={[{ required: true, message: '请选择身份' }]}>
            <Radio.Group optionType="button" buttonStyle="solid" options={TYPE_OPTIONS} />
          </Form.Item>
          <div className="mfg-form-row">
            <Form.Item name="effective_from" label="生效起（含当日）" rules={[{ required: true, message: '请选择生效起日期' }]} style={{ flex: 1 }}>
              <DatePicker style={{ width: '100%' }} format="YYYY-MM-DD" />
            </Form.Item>
            <Form.Item name="effective_to" label="生效止（含当日，留空=长期）" style={{ flex: 1 }}>
              <DatePicker style={{ width: '100%' }} format="YYYY-MM-DD" />
            </Form.Item>
          </div>
          <Form.Item name="note" label="备注" style={{ marginBottom: 0 }}>
            <Input.TextArea rows={2} maxLength={200} placeholder="如：2026 年 3 月 1 日起登记为一般纳税人" />
          </Form.Item>
          <div className="inv-lines-note" style={{ marginTop: 10 }}>
            提示：身份期间不得重叠；若需在某一时点切换身份，请先编辑上一段期间并填写「生效止」（例如 2 月最后一天），再新增新身份期间从次月 1 日开始。
            增值税台账按「期间」计算：期间内身份如有变更，以该期间月末日期所属身份整期适用（简化口径）。
          </div>
        </Form>
      </Modal>
    </div>
  )
}