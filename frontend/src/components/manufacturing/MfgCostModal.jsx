import React, { useEffect, useMemo } from 'react'
import { Button, DatePicker, Form, Input, InputNumber, Modal, Radio, Select, Space } from 'antd'
import dayjs from 'dayjs'
import { COST_TYPE, accountSelectOptions } from './shared'

/**
 * 制造费用归集模态框（新建 / 编辑草稿共用）。
 * props:
 *  - open / title / fixedOrder ({id, doc_no, product_name}) | orderOptions [{value,label}]
 *  - defaultVdate (dayjs) / initial ({cost_type, amount, credit_account_id, note, vdate})
 *  - accounts / defaultLaborId / defaultOverheadId / saving / onCancel / onSave(payload, submitNow)
 */
export default function MfgCostModal({
  open, title, fixedOrder, orderOptions, defaultVdate, initial,
  accounts, defaultLaborId, defaultOverheadId, saving, onCancel, onSave,
}) {
  const [form] = Form.useForm()
  const accOptions = useMemo(() => accountSelectOptions(accounts), [accounts])

  useEffect(() => {
    if (!open) return
    form.resetFields()
    const costType = initial?.cost_type || 'labor'
    form.setFieldsValue({
      work_order_id: initial?.work_order_id || fixedOrder?.id || undefined,
      vdate: initial?.vdate ? dayjs(initial.vdate) : (defaultVdate ? dayjs(defaultVdate) : dayjs()),
      cost_type: costType,
      amount: initial?.amount ?? undefined,
      credit_account_id: initial?.credit_account_id
        || (costType === 'labor' ? defaultLaborId : defaultOverheadId) || undefined,
      note: initial?.note || '',
    })
    // 仅在弹窗打开时初始化一次
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open])

  const submit = async (submitNow) => {
    let v
    try {
      v = await form.validateFields()
    } catch {
      return
    }
    await onSave({
      work_order_id: fixedOrder?.id || v.work_order_id,
      vdate: v.vdate.format('YYYY-MM-DD'),
      cost_type: v.cost_type,
      amount: Number(v.amount),
      credit_account_id: v.credit_account_id,
      note: v.note || '',
    }, submitNow)
  }

  return (
    <Modal
      open={open}
      title={title}
      width={640}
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
        {fixedOrder ? (
          <Form.Item label="生产工单">
            <Input
              disabled
              value={`${fixedOrder.doc_no || ''}${fixedOrder.product_name ? ` · ${fixedOrder.product_name}` : ''}`}
            />
          </Form.Item>
        ) : (
          <Form.Item name="work_order_id" label="生产工单" rules={[{ required: true, message: '请选择生产工单' }]}>
            <Select
              showSearch optionFilterProp="label" placeholder="选择「生产中」的工单"
              options={orderOptions || []}
            />
          </Form.Item>
        )}
        <div className="mfg-form-row">
          <Form.Item name="vdate" label="费用日期" rules={[{ required: true, message: '请选择日期' }]} style={{ width: 190 }}>
            <DatePicker style={{ width: '100%' }} format="YYYY-MM-DD" />
          </Form.Item>
          <Form.Item name="cost_type" label="费用类型" rules={[{ required: true, message: '请选择类型' }]} style={{ flex: 1 }}>
            <Radio.Group
              optionType="button"
              buttonStyle="solid"
              options={Object.entries(COST_TYPE).map(([value, x]) => ({ value, label: x.label }))}
              onChange={(e) => {
                const ct = e.target.value
                const acc = ct === 'labor' ? defaultLaborId : defaultOverheadId
                if (acc) form.setFieldsValue({ credit_account_id: acc })
              }}
            />
          </Form.Item>
        </div>
        <div className="mfg-form-row">
          <Form.Item
            name="amount" label="归集金额（元）"
            rules={[{ required: true, message: '请输入金额' }]} style={{ width: 190 }}
          >
            <InputNumber min={0.01} step={100} precision={2} style={{ width: '100%' }} placeholder="0.00" />
          </Form.Item>
          <Form.Item
            name="credit_account_id" label="贷方科目（来源）"
            rules={[{ required: true, message: '请选择贷方科目' }]} style={{ flex: 1 }}
          >
            <Select showSearch optionFilterProp="label" placeholder="选择贷方科目" options={accOptions} />
          </Form.Item>
        </div>
        <Form.Item name="note" label="备注" style={{ marginBottom: 0 }}>
          <Input.TextArea rows={2} maxLength={200} placeholder="如：3 月直接人工 / 车间水电折旧分摊" />
        </Form.Item>
        <div className="inv-lines-note" style={{ marginTop: 10 }}>
          提交后生成凭证：<b>借 4001.01 基本生产成本（按工单）</b> / <b>贷 所选科目</b>；草稿可先保存，在「费用归集」页签提交或编辑。
        </div>
      </Form>
    </Modal>
  )
}