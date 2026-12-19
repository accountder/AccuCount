import React, { useEffect, useMemo } from 'react'
import { Button, DatePicker, Form, Input, InputNumber, Modal, Select, Space } from 'antd'
import { DeleteOutlined, PlusOutlined } from '@ant-design/icons'
import dayjs from 'dayjs'
import { itemSelectOptions } from './shared'
import { ItemSelect } from '../MasterSelects'

/**
 * 生产领料单编辑模态框（新建 / 编辑草稿共用）。
 * props:
 *  - open / title / items / defaultVdate (dayjs) / defaultLines / saving
 *  - onCancel / onSave(payload, submitNow)
 */
export default function MfgIssueModal({
  open, title, items, defaultVdate, defaultLines, saving, onCancel, onSave, onRefresh,
}) {
  const [form] = Form.useForm()
  const options = useMemo(() => itemSelectOptions(items), [items])
  const itemById = useMemo(() => {
    const m = {}
    ;(items || []).forEach((i) => { m[i.id] = i })
    return m
  }, [items])

  useEffect(() => {
    if (!open) return
    form.resetFields()
    const lines = (defaultLines && defaultLines.length
      ? defaultLines
      : [{ item_id: undefined, qty: undefined, lot_code: '', note: '' }]
    ).map((l) => ({
      item_id: l.item_id,
      qty: l.qty,
      lot_code: l.lot_code || '',
      note: l.note || '',
    }))
    form.setFieldsValue({
      vdate: defaultVdate ? dayjs(defaultVdate) : dayjs(),
      note: '',
      lines,
    })
    // 仅在弹窗打开时初始化一次，避免父组件重渲染重置已填写的明细
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open])

  const submit = async (submitNow) => {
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
        note: l.note || '',
        ...(l.lot_code && String(l.lot_code).trim() ? { lot_code: String(l.lot_code).trim() } : {}),
      }))
    await onSave({
      vdate: v.vdate.format('YYYY-MM-DD'),
      note: v.note || '',
      lines,
    }, submitNow)
  }

  return (
    <Modal
      open={open}
      title={title}
      width={900}
      onCancel={onCancel}
      maskClosable={false}
      footer={(
        <Space>
          <Button onClick={onCancel} disabled={saving}>取消</Button>
          <Button loading={saving} onClick={() => submit(false)}>保存草稿</Button>
          <Button type="primary" loading={saving} onClick={() => submit(true)}>保存并提交</Button>
        </Space>
      )}
    >
      <Form form={form} layout="vertical" size="small">
        <div className="mfg-form-row">
          <Form.Item name="vdate" label="领料日期" rules={[{ required: true, message: '请选择日期' }]} style={{ width: 190 }}>
            <DatePicker style={{ width: '100%' }} format="YYYY-MM-DD" />
          </Form.Item>
          <Form.Item name="note" label="备注" style={{ flex: 1 }}>
            <Input placeholder="选填" maxLength={200} />
          </Form.Item>
        </div>
        <div className="inv-section-title">领料明细（从原料仓转入在制品仓）</div>
        <Form.List
          name="lines"
          rules={[{
            validator: async (_, value) => {
              if (!value || !value.filter((l) => l && l.item_id && Number(l.qty) > 0).length) {
                throw new Error('请至少填写一行有效领料明细')
              }
            },
          }]}
        >
          {(fields, { add, remove }, { errors }) => (
            <>
              <div className="mfg-line-head">
                <span>存货</span>
                <span>数量</span>
                <span>批次号</span>
                <span>备注</span>
                <span />
              </div>
              {fields.map((field) => (
                <div key={field.key} className="mfg-line-row">
                  <Form.Item
                    {...field} name={[field.name, 'item_id']}
                    rules={[{ required: true, message: '请选择存货' }]} style={{ marginBottom: 6 }}
                  >
                    <ItemSelect
                      placeholder="选择原料（可下拉新增）"
                      options={options}
                      defaultCategory="raw"
                      onRefresh={onRefresh}
                      onSelect={(id) => {
                        const it = itemById[id]
                        if (it && !it.is_lot) {
                          const lines = form.getFieldValue('lines') || []
                          lines[field.name] = { ...lines[field.name], lot_code: '' }
                          form.setFieldsValue({ lines })
                        }
                      }}
                    />
                  </Form.Item>
                  <Form.Item
                    {...field} name={[field.name, 'qty']}
                    rules={[{ required: true, message: '请输入数量' }]} style={{ marginBottom: 6 }}
                  >
                    <InputNumber min={0} step={1} style={{ width: '100%' }} placeholder="数量" />
                  </Form.Item>
                  <Form.Item {...field} name={[field.name, 'lot_code']} style={{ marginBottom: 6 }}>
                    <Input placeholder="个别计价填" maxLength={40} />
                  </Form.Item>
                  <Form.Item {...field} name={[field.name, 'note']} style={{ marginBottom: 6 }}>
                    <Input placeholder="选填" maxLength={100} />
                  </Form.Item>
                  <Button
                    type="text" danger size="small" icon={<DeleteOutlined />}
                    disabled={fields.length <= 1}
                    onClick={() => remove(field.name)}
                  />
                </div>
              ))}
              <Form.ErrorList errors={errors} />
              <Button
                size="small" type="dashed" icon={<PlusOutlined />} style={{ marginTop: 8 }}
                onClick={() => add({ item_id: undefined, qty: undefined, lot_code: '', note: '' })}
              >
                添加领料行
              </Button>
            </>
          )}
        </Form.List>
        <div className="inv-lines-note" style={{ marginTop: 12 }}>
          按所选仓库存货计价方法（FIFO / 移动加权 / 月末一次加权 / 个别计价）自动结转领料成本；个别计价存货必须填写对应批次号。
          草稿保存后可在「生产领料」页签继续编辑或提交。
        </div>
      </Form>
    </Modal>
  )
}