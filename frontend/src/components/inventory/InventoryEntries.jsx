import React, { useEffect, useMemo, useState } from 'react'
import {
  Alert, App as AntApp, AutoComplete, Button, DatePicker, Descriptions, Drawer, Form, Input, InputNumber,
  Popconfirm, Select, Space, Table, Tag,
} from 'antd'
import { MinusCircleOutlined, PlusOutlined, ReloadOutlined } from '@ant-design/icons'
import dayjs from 'dayjs'
import { useNavigate } from 'react-router-dom'
import { api, errMsg, fmt } from '../../api'
import {
  DIRECT_PURPOSES, ENTRY_STATUS, PURPOSE_COLOR, VOUCHER_STATUS_LABEL, accountOptionLabel, entryWarehouseText,
  itemOptionLabel, lineSummary, qtyText,
} from './shared'
import { ItemSelect, WarehouseSelect } from '../MasterSelects'
import useSubmitLock from '../../hooks/useSubmitLock'

const PURPOSE_HINT = {
  other_in: '按录入成本增加库存：金额或单价二选一；提交后生成「借 存货科目 / 贷 对方科目」的草稿凭证，会计审核后入账。',
  other_out: '出库成本由计价引擎按存货的计价方法（移动加权 / FIFO / 月末一次加权 / 个别计价）自动计算；提交后生成「借 对方科目 / 贷 存货科目」的草稿凭证。',
  stocktake: '盘点差异：正数为盘盈（金额可空，默认按当前结存均价），负数为盘亏（成本自动计算）。',
  transfer: '仓库间移动：按调出仓成本转入调入仓，不生成凭证。',
}

const emptyLine = () => ({
  item_id: undefined, qty: undefined, amount: undefined, unit_cost: undefined, lot_code: '', note: '',
})

function LotInput({ itemId, warehouseId, enabled, ...rest }) {
  const [options, setOptions] = useState([])
  const load = async () => {
    if (!enabled || !itemId) return
    try {
      const r = await api.inventoryLots({ item_id: itemId, warehouse_id: warehouseId || undefined })
      setOptions((r.rows || []).map((x) => ({
        value: x.lot_code,
        label: `${x.lot_code}（结存 ${qtyText(x.qty)}）`,
      })))
    } catch {
      setOptions([])
    }
  }
  useEffect(() => { load() }, [enabled, itemId, warehouseId])
  return (
    <AutoComplete
      {...rest}
      disabled={!enabled}
      options={enabled ? options : []}
      onFocus={load}
      filterOption={(input, opt) => String(opt.value).toLowerCase().includes(String(input).toLowerCase())}
      placeholder={enabled ? '批次号（可输入/选择）' : '—'}
    />
  )
}

export default function InventoryEntries({ invMeta, reload, readOnly, period, meta }) {
  const { message } = AntApp.useApp()
  const nav = useNavigate()
  const [rows, setRows] = useState([])
  const [total, setTotal] = useState(0)
  const [loading, setLoading] = useState(false)
  const [page, setPage] = useState(1)
  const [size, setSize] = useState(20)
  const [filters, setFilters] = useState({ purpose: undefined, status: undefined, period: period || undefined })
  const [formOpen, setFormOpen] = useState(false)
  const [editing, setEditing] = useState(null)
  const [detail, setDetail] = useState(null)
  const [saving, setSaving] = useState(false)
  const [form] = Form.useForm()
  const saveLock = useSubmitLock()
  const purpose = Form.useWatch('purpose', form) || 'other_in'
  const watchedLines = Form.useWatch('lines', form) || []
  const watchedWh = Form.useWatch('warehouse_id', form)
  const watchedFromWh = Form.useWatch('from_warehouse_id', form)

  const warehousesById = useMemo(
    () => Object.fromEntries((invMeta?.warehouses || []).map((w) => [w.id, w])),
    [invMeta],
  )
  const itemsById = useMemo(
    () => Object.fromEntries((invMeta?.items || []).map((i) => [i.id, i])),
    [invMeta],
  )
  const anySpecific = useMemo(
    () => watchedLines.some((l) => itemsById[l?.item_id]?.valuation_method === 'specific'),
    [watchedLines, itemsById],
  )
  const lineWarehouseId = purpose === 'transfer' ? watchedFromWh : watchedWh
  const itemOptions = useMemo(
    () => (invMeta?.items || []).map((i) => ({ value: i.id, label: itemOptionLabel(i), disabled: !i.enabled })),
    [invMeta],
  )
  const warehouseOptions = (invMeta?.warehouses || []).map((w) => ({
    value: w.id, label: `${w.code} ${w.name}`, disabled: !w.enabled,
  }))
  const accountOptions = (invMeta?.accounts || []).map((a) => ({ value: a.id, label: accountOptionLabel(a) }))
  const defaultTaxRate = invMeta?.company?.taxpayer_type === 'small_scale' ? 300 : 1300
  const purposeOptions = (invMeta?.purposes || []).map((p) => ({
    value: p.value, label: p.label,
    disabled: !p.supported || !DIRECT_PURPOSES.includes(p.value),
  }))
  const periodOptions = (meta?.periods || []).map((p) => ({ value: p.code, label: p.code }))

  const load = async (nextPage = page, nextSize = size) => {
    setLoading(true)
    try {
      const r = await api.stockEntries({
        purpose: filters.purpose || undefined,
        status: filters.status || undefined,
        period: filters.period || undefined,
        page: nextPage,
        size: nextSize,
      })
      setRows(r.rows || [])
      setTotal(r.total || 0)
    } catch (e) {
      message.error(errMsg(e))
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    load(1, size)
    setPage(1)
  }, [filters])

  const defaultVdate = () => {
    const today = dayjs()
    const target = period || today.format('YYYY-MM')
    return today.format('YYYY-MM') === target ? today : dayjs(`${target}-01`)
  }

  const openNew = () => {
    Promise.resolve(reload?.()).catch(() => {})
    setEditing(null)
    form.resetFields()
    form.setFieldsValue({
      purpose: 'other_in',
      vdate: defaultVdate(),
      warehouse_id: (invMeta?.warehouses || []).find((w) => w.enabled)?.id,
      note: '',
      lines: [emptyLine()],
    })
    setFormOpen(true)
  }

  const openEdit = (entry) => {
    setDetail(null)
    setEditing(entry)
    form.resetFields()
    form.setFieldsValue({
      purpose: entry.purpose,
      vdate: dayjs(entry.vdate),
      warehouse_id: entry.warehouse_id || undefined,
      from_warehouse_id: entry.from_warehouse_id || undefined,
      to_warehouse_id: entry.to_warehouse_id || undefined,
      offset_account_id: entry.offset_account_id || undefined,
      note: entry.note || '',
      lines: (entry.lines || []).map((l) => ({
        item_id: l.item_id,
        qty: l.qty,
        amount: l.amount ?? undefined,
        unit_cost: undefined,
        lot_code: l.lot_code || '',
        note: l.note || '',
      })),
    })
    setFormOpen(true)
  }

  const submit = () => saveLock(async () => {
    let v
    try {
      v = await form.validateFields()
    } catch {
      return
    }
    const p = v.purpose
    const payload = {
      purpose: p,
      vdate: v.vdate.format('YYYY-MM-DD'),
      note: v.note || '',
      lines: (v.lines || []).map((l) => {
        const line = { item_id: l.item_id, qty: l.qty, note: l.note || '' }
        if (l.lot_code && String(l.lot_code).trim()) line.lot_code = String(l.lot_code).trim()
        const hasAmount = l.amount !== undefined && l.amount !== null && l.amount !== ''
        const hasUnitCost = l.unit_cost !== undefined && l.unit_cost !== null && l.unit_cost !== ''
        if (p === 'other_in') {
          if (hasAmount) line.amount = l.amount
          if (hasUnitCost) line.unit_cost = l.unit_cost
        } else if (p === 'stocktake' && Number(l.qty) > 0 && hasAmount) {
          line.amount = l.amount
        }
        return line
      }),
    }
    if (p === 'transfer') {
      payload.from_warehouse_id = v.from_warehouse_id
      payload.to_warehouse_id = v.to_warehouse_id
    } else {
      payload.warehouse_id = v.warehouse_id
      payload.offset_account_id = v.offset_account_id
    }
    setSaving(true)
    try {
      if (editing) await api.updateStockEntry(editing.id, payload)
      else await api.createStockEntry(payload)
      message.success(editing ? '草稿已保存' : '库存单已创建（草稿）')
      setFormOpen(false)
      await load(editing ? page : 1, size)
      await reload()
    } catch (e) {
      message.error(errMsg(e))
    } finally {
      setSaving(false)
    }
  })

  const doSubmit = async (entry) => {
    try {
      const r = await api.submitStockEntry(entry.id)
      message.success(r.voucher_no ? `已提交，生成凭证 ${r.voucher_no}（待审核入账）` : '已提交（调拨不生成凭证）')
      setDetail(r)
      await load(page, size)
      await reload()
    } catch (e) {
      message.error(errMsg(e))
    }
  }

  const doCancel = async (entry) => {
    try {
      const r = await api.cancelStockEntry(entry.id)
      message.success(r.voucher_status === 'void' ? '已取消，反向流水已追加，关联草稿凭证已作废' : '已取消，反向流水已追加')
      setDetail(r)
      await load(page, size)
      await reload()
    } catch (e) {
      message.error(errMsg(e))
    }
  }

  const doDelete = async (entry) => {
    try {
      await api.deleteStockEntry(entry.id)
      message.success('草稿已删除')
      setDetail(null)
      await load(page, size)
    } catch (e) {
      message.error(errMsg(e))
    }
  }

  const openDetail = async (entry) => {
    try {
      setDetail(await api.stockEntry(entry.id))
    } catch (e) {
      message.error(errMsg(e))
    }
  }

  const showAmount = purpose === 'other_in' || purpose === 'stocktake'
  const showUnitCost = purpose === 'other_in'
  const simpleLine = purpose === 'other_out' || purpose === 'transfer'
  const lineClass = simpleLine ? 'is-simple' : (purpose === 'stocktake' ? 'is-gain' : '')
  const gridCols = useMemo(() => {
    const cols = ['minmax(170px, 2.2fr)', '96px']
    if (showAmount) cols.push(purpose === 'stocktake' ? '150px' : '112px')
    if (showUnitCost) cols.push('112px')
    if (anySpecific) cols.push('124px')
    cols.push(showAmount || showUnitCost ? 'minmax(90px, 1.2fr)' : 'minmax(100px, 1fr)')
    cols.push('32px')
    return cols.join(' ')
  }, [purpose, showAmount, showUnitCost, anySpecific])

  const columns = [
    {
      title: '单号', dataIndex: 'doc_no', width: 148,
      render: (v, r) => <a className="mono-num" onClick={() => openDetail(r)}>{v}</a>,
    },
    { title: '日期', dataIndex: 'vdate', width: 98 },
    {
      title: '类型', dataIndex: 'purpose_label', width: 92,
      render: (v, r) => <Tag color={PURPOSE_COLOR[r.purpose] || 'default'}>{v}</Tag>,
    },
    {
      title: '仓库', width: 132, ellipsis: true,
      render: (_, r) => <span style={{ fontSize: 12 }}>{entryWarehouseText(r, warehousesById)}</span>,
    },
    {
      title: '明细', ellipsis: true,
      render: (_, r) => <span style={{ color: 'var(--ink-soft)', fontSize: 12 }}>{lineSummary(r.lines)}</span>,
    },
    {
      title: '状态', dataIndex: 'status', width: 78,
      render: (v) => <Tag color={ENTRY_STATUS[v]?.color}>{ENTRY_STATUS[v]?.label || v}</Tag>,
    },
    {
      title: '凭证', width: 118,
      render: (_, r) => {
        if (!r.voucher_no) return <span style={{ color: 'var(--muted-soft)' }}>—</span>
        return (
          <div>
            <a className="mono-num" onClick={() => nav(`/vouchers/${r.voucher_id}`)}>{r.voucher_no}</a>
            <div style={{ fontSize: 11, color: 'var(--muted-soft)' }}>{VOUCHER_STATUS_LABEL[r.voucher_status] || r.voucher_status}</div>
          </div>
        )
      },
    },
    { title: '制单人', dataIndex: 'maker', width: 76, render: (v) => v || '—' },
    {
      title: '', width: 164, align: 'right', fixed: 'right',
      render: (_, r) => (
        <Space size={6} wrap={false}>
          <a onClick={() => openDetail(r)}>查看</a>
          {!readOnly && r.status === 'draft' ? <a onClick={() => openEdit(r)}>编辑</a> : null}
          {!readOnly && r.status === 'draft' ? (
            <Popconfirm title="提交库存单？" description="提交后写入库存流水并生成草稿凭证，不能直接修改。" onConfirm={() => doSubmit(r)}>
              <a>提交</a>
            </Popconfirm>
          ) : null}
          {!readOnly && r.status === 'submitted' ? (
            <Popconfirm
              title="取消这张库存单？"
              description="将追加反向流水；若关联凭证已审核需先反审核凭证。"
              onConfirm={() => doCancel(r)}
            >
              <a style={{ color: 'var(--warning)' }}>取消</a>
            </Popconfirm>
          ) : null}
          {!readOnly && r.status === 'draft' ? (
            <Popconfirm title="删除草稿？" onConfirm={() => doDelete(r)}>
              <a style={{ color: 'var(--danger)' }}>删除</a>
            </Popconfirm>
          ) : null}
        </Space>
      ),
    },
  ]

  return (
    <div>
      <div className="inv-toolbar">
        <Space wrap size={8}>
          <Select
            size="small"
            allowClear
            placeholder="全部类型"
            style={{ width: 148 }}
            value={filters.purpose}
            onChange={(v) => setFilters((f) => ({ ...f, purpose: v }))}
            options={(invMeta?.purposes || []).filter((p) => p.supported && DIRECT_PURPOSES.includes(p.value)).map((p) => ({ value: p.value, label: p.label }))}
          />
          <Select
            size="small"
            allowClear
            placeholder="全部状态"
            style={{ width: 112 }}
            value={filters.status}
            onChange={(v) => setFilters((f) => ({ ...f, status: v }))}
            options={Object.entries(ENTRY_STATUS).map(([value, x]) => ({ value, label: x.label }))}
          />
          <Select
            size="small"
            allowClear
            placeholder="全部期间"
            style={{ width: 118 }}
            value={filters.period}
            onChange={(v) => setFilters((f) => ({ ...f, period: v }))}
            options={periodOptions}
          />
          <Button size="small" icon={<ReloadOutlined />} aria-label="刷新库存单据" onClick={() => load(page, size)} />
        </Space>
        <Space>
          {(!invMeta?.items?.length || !invMeta?.warehouses?.length) ? (
            <span style={{ fontSize: 12, color: 'var(--warning)' }}>存货/仓库可在单据下拉底部直接新增</span>
          ) : null}
          {!readOnly ? (
            <Button
              size="small" type="primary" icon={<PlusOutlined />} onClick={openNew}
            >
              新增库存单
            </Button>
          ) : null}
        </Space>
      </div>

      <Table
        rowKey="id"
        size="small"
        loading={loading}
        columns={columns}
        dataSource={rows}
        scroll={{ x: 1080, y: 'calc(100vh - 390px)' }}
        pagination={{
          current: page, pageSize: size, size: 'small', total,
          showSizeChanger: true,
          showTotal: (t) => `共 ${t} 张库存单`,
          onChange: (p, s) => { setPage(p); setSize(s); load(p, s) },
        }}
      />

      {/* 新建 / 编辑 */}
      <Drawer
        title={editing ? `编辑草稿 · ${editing.doc_no}` : '新增库存单'}
        open={formOpen}
        onClose={() => setFormOpen(false)}
        width={860}
        extra={<Button type="primary" size="small" loading={saving} onClick={submit}>保存草稿</Button>}
      >
        <Alert type="info" showIcon style={{ marginBottom: 12 }} message={PURPOSE_HINT[purpose] || ''} />
        <Form form={form} layout="vertical" size="small" onValuesChange={(changed) => {
          if ('purpose' in changed) {
            form.setFieldsValue({
              warehouse_id: undefined, from_warehouse_id: undefined, to_warehouse_id: undefined, offset_account_id: undefined,
            })
          }
        }}>
          <Space.Compact style={{ width: '100%' }}>
            <Form.Item name="purpose" label="单据类型" rules={[{ required: true }]} style={{ width: '26%' }}>
              <Select options={purposeOptions} />
            </Form.Item>
            <Form.Item name="vdate" label="业务日期" rules={[{ required: true, message: '请选择日期' }]} style={{ width: '22%' }}>
              <DatePicker style={{ width: '100%' }} format="YYYY-MM-DD" />
            </Form.Item>
            {purpose === 'transfer' ? (
              <>
                <Form.Item name="from_warehouse_id" label="调出仓库" rules={[{ required: true, message: '必选' }]} style={{ width: '26%' }}>
                  <WarehouseSelect
                    options={warehouseOptions} defaultKind="normal"
                    onRefresh={reload} placeholder="选择仓库"
                  />
                </Form.Item>
                <Form.Item name="to_warehouse_id" label="调入仓库" rules={[{ required: true, message: '必选' }]} style={{ width: '26%' }}>
                  <WarehouseSelect
                    options={warehouseOptions} defaultKind="normal"
                    onRefresh={reload} placeholder="选择仓库"
                  />
                </Form.Item>
              </>
            ) : (
              <>
                <Form.Item name="warehouse_id" label="仓库" rules={[{ required: true, message: '必选' }]} style={{ width: '26%' }}>
                  <WarehouseSelect
                    options={warehouseOptions} defaultKind="normal"
                    onRefresh={reload} placeholder="选择仓库"
                  />
                </Form.Item>
                <Form.Item name="offset_account_id" label="对方科目" rules={[{ required: true, message: '必选' }]} style={{ width: '26%' }}>
                  <Select showSearch optionFilterProp="label" options={accountOptions} placeholder="选择科目" />
                </Form.Item>
              </>
            )}
          </Space.Compact>

          <div className="inv-section-title"><span style={{ fontSize: 12 }}>明细行</span></div>
          <Form.List
            name="lines"
            rules={[{
              validator: async (_, v) => {
                if (!v || !v.length) throw new Error('至少需要一行明细')
              },
            }]}
          >
            {(fields, { add, remove }, { errors }) => (
              <>
                {fields.length ? (
                  <div className={`inv-line-head ${lineClass}`} style={{ gridTemplateColumns: gridCols }}>
                    <span>存货</span>
                    <span>{purpose === 'stocktake' ? '盘点差异（正盈负亏）' : '数量'}</span>
                    {showAmount ? <span>{purpose === 'stocktake' ? '盘盈金额（可空）' : '金额（元）'}</span> : null}
                    {showUnitCost ? <span>单价（元，二选一）</span> : null}
                    {anySpecific ? <span>批次号</span> : null}
                    <span>备注</span>
                    <span />
                  </div>
                ) : null}
                {fields.map((field) => (
                  <div key={field.key} className={`inv-line-row ${lineClass}`} style={{ gridTemplateColumns: gridCols }}>
                    <Form.Item name={[field.name, 'item_id']} rules={[{ required: true, message: '请选择存货' }]}>
                      <ItemSelect
                        placeholder="选择存货（可下拉新增）"
                        options={itemOptions}
                        defaultCategory="raw"
                        defaultTaxRate={defaultTaxRate}
                        onRefresh={reload}
                      />
                    </Form.Item>
                    <Form.Item name={[field.name, 'qty']} rules={[{ required: true, message: '填数量' }]}>
                      <InputNumber precision={3} style={{ width: '100%' }} placeholder={purpose === 'stocktake' ? '正盈负亏' : '数量'} />
                    </Form.Item>
                    {showAmount ? (
                      <Form.Item name={[field.name, 'amount']}>
                        <InputNumber precision={2} style={{ width: '100%' }} placeholder={purpose === 'stocktake' ? '可空，默认均价' : '金额'} />
                      </Form.Item>
                    ) : null}
                    {showUnitCost ? (
                      <Form.Item name={[field.name, 'unit_cost']}>
                        <InputNumber precision={4} style={{ width: '100%' }} placeholder="与金额二选一" />
                      </Form.Item>
                    ) : null}
                    {anySpecific ? (
                      <Form.Item
                        name={[field.name, 'lot_code']}
                        rules={[{
                          validator: async (_, value) => {
                            const itemId = form.getFieldValue(['lines', field.name, 'item_id'])
                            if (itemsById[itemId]?.valuation_method === 'specific' && !String(value || '').trim()) {
                              throw new Error('个别计价必填批次号')
                            }
                          },
                        }]}
                      >
                        <LotInput
                          itemId={watchedLines[field.name]?.item_id}
                          warehouseId={lineWarehouseId}
                          enabled={itemsById[watchedLines[field.name]?.item_id]?.valuation_method === 'specific'}
                        />
                      </Form.Item>
                    ) : null}
                    <Form.Item name={[field.name, 'note']}>
                      <Input placeholder="行备注" />
                    </Form.Item>
                    <Button type="text" danger size="small" icon={<MinusCircleOutlined />} onClick={() => remove(field.name)} />
                  </div>
                ))}
                <Button type="dashed" size="small" icon={<PlusOutlined />} onClick={() => add(emptyLine())} block>
                  添加明细行
                </Button>
                <Form.ErrorList errors={errors} />
              </>
            )}
          </Form.List>

          <Form.Item name="note" label="单据备注" style={{ marginTop: 14 }}>
            <Input.TextArea rows={2} placeholder="选填" />
          </Form.Item>
          <div className="inv-lines-note">
            提示：出库类（其他出库、调拨、盘亏）成本由系统按存货计价方法（移动加权 / FIFO / 月末一次加权 / 个别计价）自动计算，无需填写金额；个别计价存货必须填写批次号；草稿保存后不影响台账与总账。
          </div>
        </Form>
      </Drawer>

      {/* 详情 */}
      <Drawer
        title={detail ? `库存单 · ${detail.doc_no}` : '库存单'}
        open={!!detail}
        onClose={() => setDetail(null)}
        width={760}
        extra={detail ? (
          <Space>
            {!readOnly && detail.status === 'draft' ? (
              <Button size="small" onClick={() => openEdit(detail)}>编辑</Button>
            ) : null}
            {!readOnly && detail.status === 'draft' ? (
              <Popconfirm title="提交库存单？" description="提交后写入库存流水并生成草稿凭证。" onConfirm={() => doSubmit(detail)}>
                <Button size="small" type="primary">提交</Button>
              </Popconfirm>
            ) : null}
            {!readOnly && detail.status === 'submitted' ? (
              <Popconfirm title="取消这张库存单？" description="将追加反向流水；关联凭证已审核时需先反审核。" onConfirm={() => doCancel(detail)}>
                <Button size="small" danger>取消</Button>
              </Popconfirm>
            ) : null}
          </Space>
        ) : null}
      >
        {detail ? (
          <>
            <Descriptions size="small" column={2} bordered items={[
              { key: 'no', label: '单号', children: <span className="mono-num">{detail.doc_no}</span> },
              { key: 'date', label: '业务日期', children: detail.vdate },
              {
                key: 'purpose', label: '类型',
                children: <Tag color={PURPOSE_COLOR[detail.purpose]}>{detail.purpose_label}</Tag>,
              },
              {
                key: 'status', label: '状态',
                children: <Tag color={ENTRY_STATUS[detail.status]?.color}>{detail.status_label}</Tag>,
              },
              { key: 'wh', label: '仓库', children: entryWarehouseText(detail, warehousesById) },
              {
                key: 'offset', label: '对方科目',
                children: detail.offset_account ? accountOptionLabel(detail.offset_account) : '—',
              },
              {
                key: 'voucher', label: '关联凭证',
                children: detail.voucher_no ? (
                  <a className="mono-num" onClick={() => nav(`/vouchers/${detail.voucher_id}`)}>{detail.voucher_no}</a>
                ) : '—',
              },
              {
                key: 'voucher_status', label: '凭证状态',
                children: detail.voucher_no ? (VOUCHER_STATUS_LABEL[detail.voucher_status] || detail.voucher_status) : '—',
              },
              { key: 'maker', label: '制单人', children: detail.maker || '—' },
              { key: 'note', label: '单据备注', children: detail.note || '—' },
            ]} />
            <div className="inv-section-title" style={{ marginTop: 16 }}>明细行</div>
            <Table
              rowKey="id"
              size="small"
              pagination={false}
              dataSource={detail.lines || []}
              columns={[
                { title: '行', dataIndex: 'line_no', width: 44 },
                {
                  title: '存货', render: (_, l) => (
                    <span><span className="mono-num">{l.item_code}</span> {l.item_name}</span>
                  ),
                },
                ...((detail.lines || []).some((l) => l.lot_code)
                  ? [{ title: '批次号', dataIndex: 'lot_code', width: 100, render: (v) => <span className="mono-num">{v || '—'}</span> }]
                  : []),
                {
                  title: '数量', dataIndex: 'qty', width: 110, align: 'right', className: 'num',
                  render: (v, l) => <span className="mono-num">{qtyText(v)} {l.uom}</span>,
                },
                {
                  title: '录入金额（元）', dataIndex: 'amount', width: 128, align: 'right', className: 'num',
                  render: (v) => (v === null || v === undefined ? '系统计算' : <span className="mono-num">{fmt(v)}</span>),
                },
                { title: '备注', dataIndex: 'note', ellipsis: true, render: (v) => v || '—' },
              ]}
            />
            {detail.status === 'submitted' && detail.voucher_id ? (
              <div className="inv-lines-note" style={{ marginTop: 10 }}>
                库存流水已写入；请到凭证页审核 {detail.voucher_no} 使其入账，审核后库存台账与总账勾稽才会一致。
              </div>
            ) : null}
          </>
        ) : null}
      </Drawer>
    </div>
  )
}