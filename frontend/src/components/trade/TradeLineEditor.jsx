import React, { useMemo } from 'react'
import { Button, Form, Input, InputNumber, Select } from 'antd'
import { MinusCircleOutlined, PlusOutlined } from '@ant-design/icons'
import { calcLine, itemOptions, money, sumLines, taxRateLabel, taxRateOptions } from './shared'
import { ItemSelect } from '../MasterSelects'

export const emptyTradeLine = (defaults = {}) => ({
  item_id: undefined,
  qty: undefined,
  unit_price: undefined,
  tax_rate: defaults.tax_rate,
  lot_code: '',
  note: '',
})

/**
 * 购销单据通用明细行编辑器。
 * - lockedItem: 由入库/发货单下推的发票，存货不可改（但仍可改数量、单价、税率）
 * - showLot: 强制显示批次列；默认仅当有明细选择了「个别计价」存货时显示
 */
export default function TradeLineEditor({
  form, tm, name = 'lines', lockedItem = false, showLot = false, addLabel = '添加明细行', onRefresh,
}) {
  const watched = Form.useWatch(name, form) || []
  const itemsById = useMemo(
    () => Object.fromEntries((tm?.items || []).map((i) => [i.id, i])),
    [tm],
  )
  const anyLot = showLot || watched.some((l) => itemsById[l?.item_id]?.valuation_method === 'specific')
  const opts = useMemo(() => itemOptions(tm), [tm])
  const rates = useMemo(() => taxRateOptions(tm), [tm])
  const totals = useMemo(() => sumLines(watched), [watched])

  const cols = [
    'minmax(180px, 2.1fr)', '92px', '112px', '86px', '104px', '92px',
    ...(anyLot ? ['110px'] : []),
    'minmax(80px, 0.9fr)', '30px',
  ].join(' ')

  return (
    <>
      <Form.List
        name={name}
        rules={[{
          validator: async (_, v) => {
            if (!v || !v.length) throw new Error('至少需要一行明细')
          },
        }]}
      >
        {(fields, { add, remove }, { errors }) => (
          <>
            {fields.length ? (
              <div className="inv-line-head" style={{ gridTemplateColumns: cols }}>
                <span>存货</span>
                <span>数量</span>
                <span>不含税单价</span>
                <span>税率</span>
                <span style={{ textAlign: 'right' }}>金额（不含税）</span>
                <span style={{ textAlign: 'right' }}>税额</span>
                {anyLot ? <span>批次号</span> : null}
                <span>备注</span>
                <span />
              </div>
            ) : null}
            {fields.map((field) => {
              const line = watched[field.name] || {}
              const c = calcLine(line)
              const needLot = itemsById[line.item_id]?.valuation_method === 'specific'
              return (
                <div key={field.key} className="inv-line-row" style={{ gridTemplateColumns: cols }}>
                  <Form.Item
                    name={[field.name, 'item_id']}
                    rules={[{ required: true, message: '请选择存货' }]}
                  >
                    <ItemSelect
                      placeholder="选择存货（可下拉新增）"
                      disabled={lockedItem}
                      options={opts}
                      defaultCategory="raw"
                      defaultTaxRate={tm?.default_tax_rate}
                      onRefresh={onRefresh}
                      onSelect={(v) => {
                        const it = itemsById[v]
                        if (it) form.setFieldValue([name, field.name, 'tax_rate'], it.tax_rate)
                      }}
                      onCreated={(it) => {
                        form.setFieldValue([name, field.name, 'tax_rate'], it.tax_rate)
                      }}
                    />
                  </Form.Item>
                  <Form.Item
                    name={[field.name, 'qty']}
                    rules={[{ required: true, message: '填数量' }]}
                  >
                    <InputNumber precision={3} min={0} style={{ width: '100%' }} placeholder="数量" />
                  </Form.Item>
                  <Form.Item
                    name={[field.name, 'unit_price']}
                    rules={[{ required: true, message: '填单价' }]}
                  >
                    <InputNumber precision={4} min={0} style={{ width: '100%' }} placeholder="不含税单价" />
                  </Form.Item>
                  <Form.Item name={[field.name, 'tax_rate']} rules={[{ required: true, message: '选税率' }]}>
                    <Select options={rates} placeholder="税率" />
                  </Form.Item>
                  <div className="trade-calc-cell">
                    {money(c.net)}
                    <span className="trade-calc-sub">{taxRateLabel(tm, line.tax_rate)}</span>
                  </div>
                  <div className="trade-calc-cell">{money(c.tax)}</div>
                  {anyLot ? (
                    <Form.Item
                      name={[field.name, 'lot_code']}
                      rules={[{
                        validator: async (_, value) => {
                          if (needLot && !String(value || '').trim()) throw new Error('个别计价必填批次号')
                        },
                      }]}
                    >
                      <Input placeholder={needLot ? '批次号（必填）' : '批次号（选填）'} />
                    </Form.Item>
                  ) : null}
                  <Form.Item name={[field.name, 'note']}>
                    <Input placeholder="行备注" />
                  </Form.Item>
                  <Button type="text" danger size="small" icon={<MinusCircleOutlined />} onClick={() => remove(field.name)} />
                </div>
              )
            })}
            <Button
              type="dashed"
              size="small"
              icon={<PlusOutlined />}
              block
              onClick={() => add(emptyTradeLine({ tax_rate: tm?.default_tax_rate }))}
            >
              {addLabel}
            </Button>
            <Form.ErrorList errors={errors} />
          </>
        )}
      </Form.List>
      <div className="trade-total-bar">
        <span>不含税合计 <b className="mono-num">{money(totals.net)}</b></span>
        <span>税额合计 <b className="mono-num">{money(totals.tax)}</b></span>
        <span className="is-strong">价税合计 <b className="mono-num">¥ {money(totals.gross)}</b></span>
      </div>
    </>
  )
}