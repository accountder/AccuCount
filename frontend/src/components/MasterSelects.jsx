import React, { useMemo, useState } from 'react'
import {
  App as AntApp, Button, Divider, Form, Input, InputNumber, Modal, Select,
} from 'antd'
import { PlusOutlined } from '@ant-design/icons'
import { api, errMsg } from '../api'
import useSubmitLock from '../hooks/useSubmitLock'

const PARTNER_LABEL = { supplier: '供应商', customer: '客户' }

const TAX_RATES = [
  { value: 1300, label: '13%' },
  { value: 900, label: '9%' },
  { value: 600, label: '6%' },
  { value: 500, label: '5%' },
  { value: 300, label: '3%' },
  { value: 100, label: '1%' },
  { value: 0, label: '不涉税' },
]

const ITEM_CATEGORIES = [
  { value: 'raw', label: '原材料' },
  { value: 'goods', label: '库存商品' },
  { value: 'packaging', label: '包装物' },
  { value: 'consumable', label: '周转材料' },
  { value: 'other', label: '其他' },
]

const VALUATION_METHODS = [
  { value: 'moving_avg', label: '移动加权平均' },
  { value: 'fifo', label: '先进先出' },
  { value: 'monthly_avg', label: '月末一次加权平均' },
  { value: 'specific', label: '个别计价（按批次）' },
]

const WAREHOUSE_KINDS = [
  { value: 'normal', label: '普通仓' },
  { value: 'wip', label: '在制品仓' },
  { value: 'consignment', label: '委外仓' },
]

const autoCode = (prefix) => `${prefix}${Date.now().toString().slice(-6)}${Math.floor(Math.random() * 90 + 10)}`

function QuickCreateFooter({ label, onClick }) {
  return (
    <>
      <Divider style={{ margin: '6px 0' }} />
      <div style={{ padding: '2px 4px 4px' }}>
        <Button
          type="link" size="small" icon={<PlusOutlined />}
          style={{ paddingInline: 4 }}
          onMouseDown={(e) => e.preventDefault()}
          onClick={onClick}
        >
          {label}
        </Button>
      </div>
    </>
  )
}

/** 供应商 / 客户选择：下拉底部可直接新增，保存后自动选中并刷新档案 */
export function PartnerSelect({
  tm, kind, value, onChange, onCreated, disabled, placeholder, ...rest
}) {
  const { message } = AntApp.useApp()
  const actionLock = useSubmitLock(700)
  const [form] = Form.useForm()
  const [open, setOpen] = useState(false)
  const [modalOpen, setModalOpen] = useState(false)
  const [saving, setSaving] = useState(false)
  const [extra, setExtra] = useState([])
  const ptype = kind === 'sales' ? 'customer' : 'supplier'
  const label = PARTNER_LABEL[ptype]

  const options = useMemo(() => {
    const base = (tm?.partners || [])
      .filter((p) => p.ptype === ptype)
      .map((p) => ({ value: p.id, label: `${p.code || ''} ${p.name}`.trim() }))
    const ids = new Set(base.map((o) => o.value))
    const merged = [...base]
    for (const p of extra) {
      if (p.ptype === ptype && !ids.has(p.id)) {
        merged.push({ value: p.id, label: `${p.code || ''} ${p.name}`.trim() })
      }
    }
    return merged
  }, [tm, ptype, extra])

  const openModal = () => {
    setOpen(false)
    form.resetFields()
    form.setFieldsValue({
      name: '',
      code: '',
      tax_no: '',
      contact: '',
      phone: '',
      tax_rate: tm?.default_tax_rate ?? 1300,
      settle_days: 30,
    })
    setModalOpen(true)
  }

  const submit = () => actionLock(async () => {
    let v
    try {
      v = await form.validateFields()
    } catch {
      return
    }
    setSaving(true)
    try {
      const p = await api.createPartner({ ...v, ptype, enabled: true })
      setExtra((arr) => [...arr, p])
      message.success(`已新增${label}「${p.name}」，并自动选中`)
      await onCreated?.(p)
      onChange?.(p.id)
      setModalOpen(false)
    } catch (e) {
      message.error(errMsg(e))
    } finally {
      setSaving(false)
    }
  })

  return (
    <>
      <Select
        {...rest}
        showSearch
        optionFilterProp="label"
        disabled={disabled}
        placeholder={placeholder || `选择${label}（可下拉新增）`}
        options={options}
        value={value}
        onChange={onChange}
        open={open}
        onDropdownVisibleChange={setOpen}
        dropdownRender={(menu) => (
          <>
            {menu}
            {!disabled ? (
              <QuickCreateFooter label={`新增${label}（保存后自动选中）`} onClick={openModal} />
            ) : null}
          </>
        )}
      />
      <Modal
        open={modalOpen}
        title={`新增${label}`}
        width={520}
        okText="保存并选中"
        cancelText="取消"
        confirmLoading={saving}
        destroyOnClose
        onCancel={() => setModalOpen(false)}
        onOk={submit}
      >
        <div style={{ marginBottom: 10, fontSize: 12, color: 'var(--muted)' }}>
          保存后自动归入「{label}」档案并选中当前单据，不会丢失已填写内容。
        </div>
        <Form form={form} layout="vertical" size="small">
          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 12 }}>
            <Form.Item name="name" label={`${label}名称`} rules={[{ required: true, message: `请输入${label}名称` }]}>
              <Input autoFocus maxLength={120} />
            </Form.Item>
            <Form.Item name="code" label="编码">
              <Input placeholder="留空自动生成" maxLength={30} />
            </Form.Item>
            <Form.Item name="tax_no" label="纳税人识别号">
              <Input maxLength={40} />
            </Form.Item>
            <Form.Item name="tax_rate" label="默认税率">
              <Select options={TAX_RATES} />
            </Form.Item>
            <Form.Item name="contact" label="联系人">
              <Input maxLength={40} />
            </Form.Item>
            <Form.Item name="phone" label="电话">
              <Input maxLength={40} />
            </Form.Item>
            <Form.Item name="settle_days" label="账期（天）">
              <InputNumber min={0} max={3650} style={{ width: '100%' }} />
            </Form.Item>
          </div>
        </Form>
      </Modal>
    </>
  )
}

/** 存货选择：下拉底部可直接新增存货，保存后自动选中并刷新档案 */
export function ItemSelect({
  options = [], value, onChange, onSelect, onCreated, onRefresh, disabled,
  defaultCategory = 'raw', defaultTaxRate = 1300, placeholder = '选择存货', ...rest
}) {
  const { message } = AntApp.useApp()
  const actionLock = useSubmitLock(700)
  const [form] = Form.useForm()
  const [open, setOpen] = useState(false)
  const [modalOpen, setModalOpen] = useState(false)
  const [saving, setSaving] = useState(false)
  const [extra, setExtra] = useState([])

  const mergedOptions = useMemo(() => {
    const base = options || []
    const ids = new Set(base.map((o) => o.value))
    const add = extra.filter((o) => !ids.has(o.value))
    return [...base, ...add]
  }, [options, extra])

  const openModal = () => {
    setOpen(false)
    const category = defaultCategory || 'raw'
    form.resetFields()
    form.setFieldsValue({
      code: autoCode(category === 'goods' ? 'FG' : category === 'raw' ? 'RM' : 'IT'),
      name: '',
      category,
      spec: '',
      uom: '个',
      valuation_method: 'moving_avg',
      tax_rate: defaultTaxRate ?? 1300,
    })
    setModalOpen(true)
  }

  const submit = () => actionLock(async () => {
    let v
    try {
      v = await form.validateFields()
    } catch {
      return
    }
    setSaving(true)
    try {
      const it = await api.createInventoryItem({
        ...v,
        code: (v.code || '').trim() || autoCode('IT'),
        enabled: true,
      })
      const opt = {
        value: it.id,
        label: `${it.code} ${it.name}${it.spec ? `（${it.spec}）` : ''}`,
      }
      setExtra((arr) => [...arr, opt])
      message.success(`已新增存货「${it.code} ${it.name}」，并自动选中`)
      await onCreated?.(it)
      await onRefresh?.()
      onChange?.(it.id)
      onSelect?.(it.id, null)
      setModalOpen(false)
    } catch (e) {
      message.error(errMsg(e))
    } finally {
      setSaving(false)
    }
  })

  return (
    <>
      <Select
        {...rest}
        showSearch
        optionFilterProp="label"
        disabled={disabled}
        placeholder={placeholder}
        options={mergedOptions}
        value={value}
        onChange={(v, opt) => { onChange?.(v); onSelect?.(v, opt) }}
        open={open}
        onDropdownVisibleChange={setOpen}
        dropdownRender={(menu) => (
          <>
            {menu}
            {!disabled ? (
              <QuickCreateFooter label="新增存货（保存后自动选中）" onClick={openModal} />
            ) : null}
          </>
        )}
      />
      <Modal
        open={modalOpen}
        title="新增存货"
        width={560}
        okText="保存并选中"
        cancelText="取消"
        confirmLoading={saving}
        destroyOnClose
        onCancel={() => setModalOpen(false)}
        onOk={submit}
      >
        <div style={{ marginBottom: 10, fontSize: 12, color: 'var(--muted)' }}>
          存货科目由系统按类别自动匹配（原材料→1403.01、库存商品→1405.01 等），保存后可在「库存管理 → 存货档案」继续完善。
        </div>
        <Form form={form} layout="vertical" size="small">
          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 12 }}>
            <Form.Item name="name" label="存货名称" rules={[{ required: true, message: '请输入存货名称' }]}>
              <Input autoFocus maxLength={120} />
            </Form.Item>
            <Form.Item name="code" label="存货编码">
              <Input maxLength={30} />
            </Form.Item>
            <Form.Item name="category" label="存货类别" rules={[{ required: true }]}>
              <Select options={ITEM_CATEGORIES} />
            </Form.Item>
            <Form.Item name="uom" label="计量单位" rules={[{ required: true, message: '请输入单位' }]}>
              <Input maxLength={20} />
            </Form.Item>
            <Form.Item name="spec" label="规格型号">
              <Input maxLength={100} />
            </Form.Item>
            <Form.Item name="tax_rate" label="默认税率">
              <Select options={TAX_RATES} />
            </Form.Item>
            <Form.Item name="valuation_method" label="计价方法" rules={[{ required: true }]}>
              <Select options={VALUATION_METHODS} />
            </Form.Item>
          </div>
        </Form>
      </Modal>
    </>
  )
}

/** 仓库选择：下拉底部可直接新增仓库，保存后自动选中并刷新档案 */
export function WarehouseSelect({
  options = [], value, onChange, onCreated, onRefresh, disabled,
  defaultKind = 'normal', fixedKind = false, placeholder = '选择仓库', ...rest
}) {
  const { message } = AntApp.useApp()
  const actionLock = useSubmitLock(700)
  const [form] = Form.useForm()
  const [open, setOpen] = useState(false)
  const [modalOpen, setModalOpen] = useState(false)
  const [saving, setSaving] = useState(false)
  const [extra, setExtra] = useState([])

  const mergedOptions = useMemo(() => {
    const base = options || []
    const ids = new Set(base.map((o) => o.value))
    const add = extra.filter((o) => !ids.has(o.value) && (!fixedKind || o.kind === defaultKind))
    return [...base, ...add]
  }, [options, extra, fixedKind, defaultKind])

  const openModal = () => {
    setOpen(false)
    form.resetFields()
    form.setFieldsValue({
      code: autoCode('WH'),
      name: '',
      kind: defaultKind || 'normal',
      remark: '',
    })
    setModalOpen(true)
  }

  const kindLabel = WAREHOUSE_KINDS.find((x) => x.value === defaultKind)?.label || '仓库'

  const submit = () => actionLock(async () => {
    let v
    try {
      v = await form.validateFields()
    } catch {
      return
    }
    setSaving(true)
    try {
      const kind = fixedKind ? defaultKind : v.kind
      const w = await api.createWarehouse({
        code: (v.code || '').trim() || autoCode('WH'),
        name: v.name,
        kind,
        remark: v.remark || '',
        enabled: true,
      })
      message.success(`已新增${kindLabel}「${w.code} ${w.name}」，并自动选中`)
      setExtra((arr) => [...arr, { value: w.id, label: `${w.code} ${w.name}`, kind: w.kind }])
      await onCreated?.(w)
      await onRefresh?.()
      onChange?.(w.id)
      setModalOpen(false)
    } catch (e) {
      message.error(errMsg(e))
    } finally {
      setSaving(false)
    }
  })

  return (
    <>
      <Select
        {...rest}
        disabled={disabled}
        placeholder={placeholder}
        options={mergedOptions}
        value={value}
        onChange={onChange}
        open={open}
        onDropdownVisibleChange={setOpen}
        dropdownRender={(menu) => (
          <>
            {menu}
            {!disabled ? (
              <QuickCreateFooter label={`新增${kindLabel}（保存后自动选中）`} onClick={openModal} />
            ) : null}
          </>
        )}
      />
      <Modal
        open={modalOpen}
        title={`新增${kindLabel}`}
        width={460}
        okText="保存并选中"
        cancelText="取消"
        confirmLoading={saving}
        destroyOnClose
        onCancel={() => setModalOpen(false)}
        onOk={submit}
      >
        <div style={{ marginBottom: 10, fontSize: 12, color: 'var(--muted)' }}>
          {fixedKind
            ? `将创建类型为「${kindLabel}」的仓库并自动选中当前单据。`
            : '保存后自动选中当前单据；如原料仓 / 成品仓请选普通仓，生产领料转入的在制品仓请选在制品仓。'}
        </div>
        <Form form={form} layout="vertical" size="small">
          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 12 }}>
            <Form.Item name="name" label="仓库名称" rules={[{ required: true, message: '请输入仓库名称' }]}>
              <Input autoFocus maxLength={60} />
            </Form.Item>
            <Form.Item name="code" label="仓库编码">
              <Input maxLength={30} />
            </Form.Item>
            <Form.Item name="kind" label="仓库类型" rules={[{ required: true }]}>
              <Select options={WAREHOUSE_KINDS} disabled={fixedKind} />
            </Form.Item>
            <Form.Item name="remark" label="备注">
              <Input maxLength={200} />
            </Form.Item>
          </div>
        </Form>
      </Modal>
    </>
  )
}