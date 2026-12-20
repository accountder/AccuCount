import React, { useContext, useEffect, useMemo, useState } from 'react'
import {
  Alert, App as AntApp, Button, DatePicker, Descriptions, Drawer, Form, Input, InputNumber,
  Modal, Popconfirm, Progress, Select, Space, Table, Tag, Tooltip,
} from 'antd'
import {
  PlusOutlined, ReloadOutlined, SearchOutlined,
} from '@ant-design/icons'
import dayjs from 'dayjs'
import { api, errMsg } from '../../api'
import { AppCtx } from '../../context'
import useSubmitLock from '../../hooks/useSubmitLock'
import MfgIssueModal from './MfgIssueModal'
import MfgCostModal from './MfgCostModal'
import { WO_STATUS, itemSelectOptions, whSelectOptions, COST_TYPE } from './shared'
import { StatusTag, VoucherLink } from '../trade/TradeBits'
import { WarehouseSelect } from '../MasterSelects'
import { money, qtyText } from '../trade/shared'

const STATUS_FILTERS = [
  { value: 'all', label: '全部状态' },
  ...Object.entries(WO_STATUS).map(([value, x]) => ({ value, label: x.label })),
]

const round3 = (n) => Math.round((Number(n) || 0) * 1000) / 1000

export default function MfgOrders({ mm, businessDate, reloadKey, onChanged, onRefresh }) {
  const { readOnly } = useContext(AppCtx)
  const { message } = AntApp.useApp()
  const actionLock = useSubmitLock(600)
  const [rows, setRows] = useState([])
  const [loading, setLoading] = useState(false)
  const [statusFilter, setStatusFilter] = useState('all')
  const [qInput, setQInput] = useState('')
  const [q, setQ] = useState('')
  const [boms, setBoms] = useState([])
  const [formOpen, setFormOpen] = useState(false)
  const [editing, setEditing] = useState(null)
  const [savingOrder, setSavingOrder] = useState(false)
  const [detail, setDetail] = useState(null)
  const [detailOpen, setDetailOpen] = useState(false)
  const [issueState, setIssueState] = useState(null)
  const [costState, setCostState] = useState(null)
  const [finishState, setFinishState] = useState(null)
  const [finishForm] = Form.useForm()
  const [savingAction, setSavingAction] = useState(false)
  const [orderForm] = Form.useForm()
  const watchedBomId = Form.useWatch('bom_id', orderForm)
  const watchedQty = Form.useWatch('qty', orderForm)

  const normalWhOptions = useMemo(() => whSelectOptions(mm?.normal_warehouses), [mm])
  const wipWhOptions = useMemo(() => whSelectOptions(mm?.wip_warehouses), [mm])
  const itemOptions = useMemo(() => itemSelectOptions(mm?.items), [mm])

  const loadBoms = async () => {
    try {
      const r = await api.manufacturingBoms({})
      setBoms(r.rows || [])
    } catch (e) {
      message.error(errMsg(e, '加载 BOM 失败'))
    }
  }

  const load = async (nextQ = q, nextStatus = statusFilter) => {
    setLoading(true)
    try {
      const r = await api.manufacturingOrders({
        status: nextStatus && nextStatus !== 'all' ? nextStatus : undefined,
        q: nextQ || undefined,
      })
      setRows(r.rows || [])
    } catch (e) {
      message.error(errMsg(e))
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => { load(q, statusFilter) }, [statusFilter, reloadKey])
  useEffect(() => { loadBoms() }, [reloadKey])

  const refreshOrder = async (id) => {
    try {
      const r = await api.manufacturingOrder(id)
      setDetail(r)
    } catch { /* 忽略详情刷新失败 */ }
  }

  const afterChange = async (orderId) => {
    await load()
    if (detailOpen && detail?.id === orderId) await refreshOrder(orderId)
    onChanged?.()
  }

  // ---------------- 工单新建 / 编辑
  const openNewOrder = () => {
    onRefresh?.()
    setEditing(null)
    setFormOpen(true)
  }

  const openEditOrder = (wo) => {
    onRefresh?.()
    setEditing(wo)
    setFormOpen(true)
  }

  useEffect(() => {
    if (!formOpen) return
    if (editing) {
      orderForm.resetFields()
      orderForm.setFieldsValue({
        bom_id: editing.bom_id,
        qty: editing.qty,
        vdate: dayjs(editing.vdate),
        material_warehouse_id: editing.material_warehouse_id,
        wip_warehouse_id: editing.wip_warehouse_id,
        finished_warehouse_id: editing.finished_warehouse_id,
        note: editing.note || '',
      })
    } else {
      const firstBom = boms.find((b) => b.enabled)
      orderForm.resetFields()
      orderForm.setFieldsValue({
        bom_id: undefined,
        qty: undefined,
        vdate: businessDate,
        material_warehouse_id: mm?.normal_warehouses?.[0]?.id,
        wip_warehouse_id: mm?.wip_warehouses?.[0]?.id,
        finished_warehouse_id: mm?.normal_warehouses?.[Math.max((mm?.normal_warehouses?.length || 1) - 1, 0)]?.id,
        note: '',
      })
      if (firstBom) orderForm.setFieldsValue({ bom_id: firstBom.id, qty: 1 })
      orderForm.setFieldsValue({ vdate: businessDate })
    }
  }, [formOpen, editing])

  const bomOptions = useMemo(() => (
    boms
      .filter((b) => b.enabled || editing?.bom_id === b.id)
      .map((b) => ({
        value: b.id,
        label: `${b.doc_no} · ${b.item_code} ${b.item_name}（产出 ${qtyText(b.qty)}${b.uom}，${b.version}）${b.enabled ? '' : ' · 已停用'}`,
      }))
  ), [boms, editing])

  const selectedBom = useMemo(
    () => boms.find((b) => b.id === watchedBomId),
    [boms, watchedBomId],
  )
  const previewQty = Number(watchedQty) || 0
  const bomPreview = useMemo(() => {
    if (!selectedBom) return []
    return (selectedBom.lines || []).map((l) => {
      const loss = 1 + (Number(l.loss_rate) || 0) / 10000
      const required = round3((Number(l.qty) || 0) * (selectedBom.qty || 1) * loss * previewQty)
      return {
        ...l,
        standard_per_unit: round3((Number(l.qty) || 0) * (1 + (Number(l.loss_rate) || 0) / 10000)),
        required_qty: required,
      }
    })
  }, [selectedBom, previewQty])

  const saveOrder = () => actionLock(async () => {
    let v
    try {
      v = await orderForm.validateFields()
    } catch {
      return
    }
    const bom = boms.find((b) => b.id === v.bom_id)
    if (!bom) {
      message.error('请选择有效的 BOM')
      return
    }
    const payload = {
      item_id: bom.item_id,
      bom_id: v.bom_id,
      qty: Number(v.qty),
      vdate: v.vdate.format('YYYY-MM-DD'),
      material_warehouse_id: v.material_warehouse_id,
      wip_warehouse_id: v.wip_warehouse_id,
      finished_warehouse_id: v.finished_warehouse_id,
      note: v.note || '',
    }
    setSavingOrder(true)
    try {
      if (editing) {
        await api.updateManufacturingOrder(editing.id, payload)
        message.success('生产工单草稿已更新')
      } else {
        await api.createManufacturingOrder(payload)
        message.success('生产工单草稿已创建')
      }
      setFormOpen(false)
      await load()
      onChanged?.()
    } catch (e) {
      message.error(errMsg(e))
    } finally {
      setSavingOrder(false)
    }
  })

  // ---------------- 工单动作
  const doSubmitOrder = (wo) => actionLock(async () => {
    try {
      await api.submitManufacturingOrder(wo.id)
      message.success('工单已下达，进入「生产中」')
      await afterChange(wo.id)
    } catch (e) {
      message.error(errMsg(e))
    }
  })

  const doCancelOrder = (wo) => actionLock(async () => {
    try {
      await api.cancelManufacturingOrder(wo.id)
      message.success('工单已取消')
      await afterChange(wo.id)
    } catch (e) {
      message.error(errMsg(e))
    }
  })

  const doDeleteOrder = (wo) => actionLock(async () => {
    try {
      await api.deleteManufacturingOrder(wo.id)
      message.success('工单草稿已删除')
      if (detail?.id === wo.id) { setDetail(null); setDetailOpen(false) }
      await load()
      onChanged?.()
    } catch (e) {
      message.error(errMsg(e))
    }
  })

  // ---------------- 领料
  const openIssue = (wo) => {
    const mats = wo.materials || []
    const remaining = mats
      .map((m) => ({
        item_id: m.item_id,
        qty: round3((Number(m.required_qty) || 0) - (Number(m.issued_qty) || 0)),
        lot_code: '',
        note: '',
      }))
      .filter((m) => m.qty > 0)
    const defaultLines = remaining.length
      ? remaining
      : (mats.length === 1 ? [{ item_id: mats[0].item_id, qty: undefined, lot_code: '', note: '' }] : [{ item_id: undefined, qty: undefined, lot_code: '', note: '' }])
    setIssueState({ order: wo, defaultLines })
  }

  const saveIssue = (payload, submitNow) => actionLock(async () => {
    const wo = issueState?.order
    if (!wo) return
    setSavingAction(true)
    try {
      let r = await api.manufacturingMaterialIssue(wo.id, payload)
      if (submitNow) r = await api.submitManufacturingEntry(r.id)
      message.success(submitNow ? `领料单 ${r.doc_no} 已提交并入账` : `领料草稿 ${r.doc_no} 已保存`)
      setIssueState(null)
      await afterChange(wo.id)
    } catch (e) {
      message.error(errMsg(e))
    } finally {
      setSavingAction(false)
    }
  })

  // ---------------- 费用归集
  const saveCost = (payload, submitNow) => actionLock(async () => {
    const wo = costState?.order
    if (!wo) return
    setSavingAction(true)
    try {
      let r = await api.createManufacturingCost({ ...payload, work_order_id: wo.id })
      if (submitNow) r = await api.submitManufacturingCost(r.id)
      message.success(submitNow ? `费用归集单 ${r.doc_no} 已提交并入账` : `费用归集草稿 ${r.doc_no} 已保存`)
      setCostState(null)
      await afterChange(wo.id)
    } catch (e) {
      message.error(errMsg(e))
    } finally {
      setSavingAction(false)
    }
  })

  // ---------------- 完工入库
  const openFinish = (wo) => {
    setFinishState({ order: wo })
  }

  useEffect(() => {
    if (!finishState) return
    const s = finishState.order?.summary || {}
    finishForm.resetFields()
    finishForm.setFieldsValue({
      vdate: businessDate,
      qty: Number(s.remaining_qty) > 0 ? round3(s.remaining_qty) : undefined,
      lot_code: '',
      note: '',
    })
  }, [finishState])

  const submitFinish = () => actionLock(async () => {
    const wo = finishState?.order
    if (!wo) return
    let v
    try {
      v = await finishForm.validateFields()
    } catch {
      return
    }
    setSavingAction(true)
    try {
      const payload = {
        vdate: v.vdate.format('YYYY-MM-DD'),
        qty: Number(v.qty),
        note: v.note || '',
        ...(v.lot_code && String(v.lot_code).trim() ? { lot_code: String(v.lot_code).trim() } : {}),
      }
      const r = await api.manufacturingFinish(wo.id, payload)
      message.success(`完工入库单 ${r.doc_no} 已提交，结转成本 ${money(r.totals?.transfer_cost)} 元`)
      setFinishState(null)
      await afterChange(wo.id)
    } catch (e) {
      message.error(errMsg(e))
    } finally {
      setSavingAction(false)
    }
  })

  const columns = [
    {
      title: '工单号', dataIndex: 'doc_no', width: 138,
      render: (v, r) => <a className="mono-num" onClick={() => { setDetail(r); setDetailOpen(true); refreshOrder(r.id) }}>{v}</a>,
    },
    { title: '日期', dataIndex: 'vdate', width: 98, render: (v) => <span style={{ whiteSpace: 'nowrap' }}>{v}</span> },
    {
      title: '成品 / 计划数量', width: 190,
      render: (_, r) => (
        <div>
          <div><span className="mono-num">{r.item_code}</span> {r.item_name}</div>
          <div style={{ fontSize: 11, color: 'var(--muted-soft)' }}>
            计划 {qtyText(r.qty)} {r.uom} · {r.bom_doc_no || '—'}
          </div>
        </div>
      ),
    },
    {
      title: '完工进度', width: 128,
      render: (_, r) => {
        const s = r.summary || {}
        const pct = Number(r.qty) > 0 ? Math.min(100, Math.round((Number(s.completed_qty) || 0) * 100 / Number(r.qty))) : 0
        return (
          <div>
            <Progress percent={pct} size="small" strokeColor={pct >= 100 ? 'var(--success)' : 'var(--brand)'} showInfo={false} />
            <div style={{ fontSize: 11, color: 'var(--muted)' }}>
              已完工 <span className="mono-num">{qtyText(s.completed_qty)}</span> / {qtyText(r.qty)} {r.uom}
            </div>
          </div>
        )
      },
    },
    {
      title: '累计 / 在产成本', width: 132, align: 'right',
      render: (_, r) => {
        const s = r.summary || {}
        return (
          <div>
            <b className="mono-num">{money(s.accumulated_cost)}</b>
            <div style={{ fontSize: 11, color: 'var(--muted-soft)' }}>在产 {money(s.wip_cost)}</div>
          </div>
        )
      },
    },
    {
      title: '状态', dataIndex: 'status', width: 82,
      render: (v, r) => {
        const cfg = WO_STATUS[v] || { color: 'default', label: v }
        return <Tag color={cfg.color}>{r.status_label || cfg.label}</Tag>
      },
    },
    {
      title: '', width: 224, align: 'right', fixed: 'right',
      render: (_, r) => (
        <Space size={7} wrap={false}>
          <a onClick={() => { setDetail(r); setDetailOpen(true); refreshOrder(r.id) }}>查看</a>
          {!readOnly && r.status === 'draft' ? <a onClick={() => openEditOrder(r)}>编辑</a> : null}
          {!readOnly && r.status === 'draft' ? (
            <Popconfirm title="下达生产工单？" description="下达后工单进入「生产中」，可开始领料、归集费用与完工入库。" onConfirm={() => doSubmitOrder(r)}>
              <a>下达</a>
            </Popconfirm>
          ) : null}
          {!readOnly && r.status === 'draft' ? (
            <Popconfirm title="删除工单草稿？" onConfirm={() => doDeleteOrder(r)}>
              <a style={{ color: 'var(--danger)' }}>删除</a>
            </Popconfirm>
          ) : null}
          {!readOnly && r.status === 'in_progress' ? (
            <>
              <a onClick={() => openIssue(r)}>领料</a>
              <a onClick={() => setCostState({ order: r })}>费用</a>
              <a style={{ color: 'var(--success)' }} onClick={() => openFinish(r)}>完工入库</a>
            </>
          ) : null}
          {!readOnly && r.status === 'cancelled' ? (
            <Popconfirm title="删除已取消工单？" onConfirm={() => doDeleteOrder(r)}>
              <a style={{ color: 'var(--danger)' }}>删除</a>
            </Popconfirm>
          ) : null}
        </Space>
      ),
    },
  ]

  const detailSummary = detail?.summary || {}
  const detailMaterials = detail?.materials || []

  return (
    <div>
      <div className="inv-toolbar">
        <Space wrap size={8}>
          <Input
            size="small" allowClear prefix={<SearchOutlined style={{ color: 'var(--muted-soft)' }} />}
            placeholder="工单号 / 备注" style={{ width: 180 }}
            value={qInput} onChange={(e) => setQInput(e.target.value)}
            onPressEnter={() => { setQ(qInput); load(qInput, statusFilter) }}
          />
          <Button size="small" onClick={() => { setQ(qInput); load(qInput, statusFilter) }}>查询</Button>
          <Select
            size="small" style={{ width: 112 }} value={statusFilter}
            onChange={setStatusFilter} options={STATUS_FILTERS}
          />
          <Button size="small" icon={<ReloadOutlined />} aria-label="刷新生产工单" onClick={() => { load(); loadBoms() }} />
        </Space>
        <Space>
          {!readOnly ? (
            <Button
              size="small" type="primary" icon={<PlusOutlined />} onClick={openNewOrder}
              disabled={!boms.some((b) => b.enabled)}
              title={!boms.some((b) => b.enabled) ? '请先到「BOM 清单」页签新增并启用 BOM' : undefined}
            >
              新建生产工单
            </Button>
          ) : null}
        </Space>
      </div>

      {!boms.some((b) => b.enabled) ? (
        <Alert
          type="info" showIcon style={{ marginBottom: 12 }}
          message="尚无启用的 BOM 清单"
          description="请先到「BOM 清单」页签新增并启用 BOM（成品与原料存货可在 BOM 下拉底部直接新增），再回来新建生产工单。"
        />
      ) : null}
      {!mm?.wip_warehouses?.length ? (
        <Alert
          type="warning" showIcon style={{ marginBottom: 12 }}
          message="尚未建立「在制品仓」"
          description="生产领料需要将原料从原料仓调入在制品仓（WIP）。可直接在新建工单的「在制品仓」下拉底部点击新增（类型固定为在制品仓），也可到「库存管理 → 仓库」维护。"
        />
      ) : null}
      {!mm?.normal_warehouses?.length ? (
        <Alert
          type="warning" showIcon style={{ marginBottom: 12 }}
          message="尚未建立普通仓库"
          description="可直接在新建工单的「原料仓 / 成品仓」下拉底部新增普通仓（如原料仓、成品仓），也可到「库存管理 → 仓库」维护。"
        />
      ) : null}

      <Table
        rowKey="id" size="small" loading={loading} columns={columns} dataSource={rows}
        scroll={{ x: 1180 }}
        pagination={{ pageSize: 12, size: 'small', showTotal: (t) => `共 ${t} 张生产工单` }}
        locale={{ emptyText: '暂无生产工单，点击右上角「新建生产工单」选择 BOM 与数量下达生产' }}
      />

      {/* 新建 / 编辑工单 */}
      <Modal
        open={formOpen}
        title={editing ? `编辑生产工单草稿 · ${editing.doc_no}` : '新建生产工单'}
        width={860}
        onCancel={() => setFormOpen(false)}
        maskClosable={false}
        footer={(
          <Space>
            <Button onClick={() => setFormOpen(false)} disabled={savingOrder}>取消</Button>
            <Button type="primary" loading={savingOrder} onClick={saveOrder}>保存草稿</Button>
          </Space>
        )}
      >
        <Form form={orderForm} layout="vertical" size="small">
          <div className="mfg-form-row">
            <Form.Item
              name="bom_id" label="选择 BOM（成品与配方）" style={{ flex: 1 }}
              rules={[{ required: true, message: '请选择 BOM' }]}
            >
              <Select
                showSearch optionFilterProp="label" placeholder="选择已启用的 BOM"
                options={bomOptions}
              />
            </Form.Item>
            <Form.Item
              name="qty" label="计划生产数量" style={{ width: 170 }}
              rules={[{ required: true, message: '请输入数量' }]}
            >
              <InputNumber min={0.0001} step={1} style={{ width: '100%' }} placeholder="数量" />
            </Form.Item>
            <Form.Item name="vdate" label="工单日期" rules={[{ required: true, message: '请选择日期' }]} style={{ width: 170 }}>
              <DatePicker style={{ width: '100%' }} format="YYYY-MM-DD" />
            </Form.Item>
          </div>
          {selectedBom ? (
            <div style={{ marginBottom: 8, fontSize: 12, color: 'var(--muted)' }}>
              成品：<b><span className="mono-num">{selectedBom.item_code}</span> {selectedBom.item_name}</b>
              {' '}· 单次产出 {qtyText(selectedBom.qty)} {selectedBom.uom}
              {' '}· 计划产出 {qtyText(round3((selectedBom.qty || 1) * previewQty))} {selectedBom.uom}
            </div>
          ) : null}
          <div className="mfg-form-row mfg-form-row-3">
            <Form.Item
              name="material_warehouse_id" label="原料仓（领料调出）"
              rules={[{ required: true, message: '请选择原料仓' }]}
            >
              <WarehouseSelect
                options={normalWhOptions} defaultKind="normal" fixedKind
                onRefresh={onRefresh} placeholder="选择原料仓"
              />
            </Form.Item>
            <Form.Item
              name="wip_warehouse_id" label="在制品仓（WIP 中间归集）"
              rules={[{ required: true, message: '请选择在制品仓' }]}
            >
              <WarehouseSelect
                options={wipWhOptions} defaultKind="wip" fixedKind
                onRefresh={onRefresh} placeholder="选择在制品仓"
              />
            </Form.Item>
            <Form.Item
              name="finished_warehouse_id" label="成品仓（完工转入）"
              rules={[{ required: true, message: '请选择成品仓' }]}
            >
              <WarehouseSelect
                options={normalWhOptions} defaultKind="normal" fixedKind
                onRefresh={onRefresh} placeholder="选择成品仓"
              />
            </Form.Item>
          </div>
          {selectedBom ? (
            <>
              <div className="inv-section-title">按 BOM 展开的标准用料（含损耗，随计划数量联动）</div>
              <Table
                rowKey="id" size="small" pagination={false} dataSource={bomPreview}
                columns={[
                  { title: '原料', render: (_, l) => <span><span className="mono-num">{l.item_code}</span> {l.item_name}</span> },
                  { title: '单位标准用量', width: 130, align: 'right', render: (_, l) => <span className="mono-num">{qtyText(l.standard_per_unit)} {l.uom}</span> },
                  { title: '损耗率', width: 84, align: 'right', render: (_, l) => (Number(l.loss_rate) ? `${round3(l.loss_rate / 100)}%` : '—') },
                  { title: '应领数量', width: 130, align: 'right', render: (_, l) => <b className="mono-num">{qtyText(l.required_qty)} {l.uom}</b> },
                ]}
              />
            </>
          ) : null}
          <Form.Item name="note" label="备注" style={{ marginTop: 12, marginBottom: 0 }}>
            <Input.TextArea rows={2} maxLength={200} placeholder="选填，如销售订单号 / 生产批次" />
          </Form.Item>
          <div className="inv-lines-note" style={{ marginTop: 8 }}>
            工单保存为草稿，点击「下达」后进入「生产中」；生产中的工单可办理领料、归集人工/制造费用与完工入库。
          </div>
        </Form>
      </Modal>

      {/* 工单详情 */}
      <Drawer
        title={detail ? `生产工单 · ${detail.doc_no}` : '生产工单'}
        open={detailOpen} onClose={() => setDetailOpen(false)} width={980}
        extra={detail ? (
          <Space>
            {!readOnly && detail.status === 'draft' ? (
              <Button size="small" onClick={() => openEditOrder(detail)}>编辑</Button>
            ) : null}
            {!readOnly && detail.status === 'draft' ? (
              <Popconfirm title="下达生产工单？" onConfirm={() => doSubmitOrder(detail)}>
                <Button size="small" type="primary">下达</Button>
              </Popconfirm>
            ) : null}
            {!readOnly && detail.status === 'in_progress' ? (
              <>
                <Button size="small" onClick={() => openIssue(detail)}>领料</Button>
                <Button size="small" onClick={() => setCostState({ order: detail })}>费用归集</Button>
                <Button size="small" type="primary" onClick={() => openFinish(detail)}>完工入库</Button>
              </>
            ) : null}
          </Space>
        ) : null}
      >
        {detail ? (
          <>
            <Descriptions size="small" column={2} bordered items={[
              { key: 'no', label: '工单号', children: <span className="mono-num">{detail.doc_no}</span> },
              {
                key: 'status', label: '状态',
                children: <Tag color={(WO_STATUS[detail.status] || {}).color}>{detail.status_label}</Tag>,
              },
              { key: 'date', label: '日期', children: detail.vdate },
              { key: 'bom', label: 'BOM', children: <span className="mono-num">{detail.bom_doc_no || '—'}</span> },
              { key: 'item', label: '成品', children: <span><span className="mono-num">{detail.item_code}</span> {detail.item_name}</span> },
              { key: 'qty', label: '计划数量', children: <span><span className="mono-num">{qtyText(detail.qty)}</span> {detail.uom}</span> },
              { key: 'mwh', label: '原料仓', children: detail.material_warehouse_name || '—' },
              { key: 'wwh', label: '在制品仓', children: detail.wip_warehouse_name || '—' },
              { key: 'fwh', label: '成品仓', children: detail.finished_warehouse_name || '—' },
              { key: 'maker', label: '制单人', children: detail.maker || '—' },
              { key: 'note', label: '备注', span: 2, children: detail.note || '—' },
            ]} />

            <div className="mfg-cost-grid">
              <div className="mfg-cost-card mfg-cost-card-main">
                <span>累计生产成本</span>
                <b className="mono-num">¥ {money(detailSummary.accumulated_cost)}</b>
                <em>材料 + 人工 + 制造费用</em>
              </div>
              <div className="mfg-cost-card">
                <span>已转出成本</span>
                <b className="mono-num">¥ {money(detailSummary.transferred_cost)}</b>
                <em>已完工入库结转</em>
              </div>
              <div className="mfg-cost-card mfg-cost-card-wip">
                <span>在产余额（WIP）</span>
                <b className="mono-num">¥ {money(detailSummary.wip_cost)}</b>
                <em>尚未完工的部分</em>
              </div>
            </div>
            <div className="mfg-breakdown">
              <div>
                <span>直接材料</span>
                <b className="mono-num">{money(detailSummary.material_cost)}</b>
              </div>
              <div>
                <span>直接人工</span>
                <b className="mono-num">{money(detailSummary.labor_cost)}</b>
              </div>
              <div>
                <span>制造费用</span>
                <b className="mono-num">{money(detailSummary.overhead_cost)}</b>
              </div>
              <div>
                <span>完工进度</span>
                <b className="mono-num">{qtyText(detailSummary.completed_qty)} / {qtyText(detail.qty)} {detail.uom}</b>
              </div>
            </div>

            <div className="inv-section-title" style={{ marginTop: 16 }}>用料对比（应领 vs 实领）</div>
            <Table
              rowKey="item_id" size="small" pagination={false} dataSource={detailMaterials}
              scroll={{ x: 760 }}
              columns={[
                { title: '原料', render: (_, m) => <span><span className="mono-num">{m.item_code}</span> {m.item_name}</span> },
                { title: '应领数量', dataIndex: 'required_qty', width: 110, align: 'right', render: (v, m) => <span className="mono-num">{qtyText(v)} {m.uom}</span> },
                { title: '已领数量', dataIndex: 'issued_qty', width: 110, align: 'right', render: (v, m) => <span className="mono-num">{qtyText(v)} {m.uom}</span> },
                {
                  title: '差异（超领 / 少领）', dataIndex: 'variance_qty', width: 130, align: 'right',
                  render: (v) => {
                    const n = Number(v) || 0
                    return <span className="mono-num" style={{ color: n > 0.0005 ? 'var(--warning)' : (n < -0.0005 ? 'var(--success)' : 'var(--muted-soft)') }}>{n > 0 ? '+' : ''}{qtyText(n)}</span>
                  },
                },
                { title: '领料成本', dataIndex: 'issued_cost', width: 110, align: 'right', render: (v) => <span className="mono-num">{money(v)}</span> },
              ]}
            />
            <div className="inv-lines-note" style={{ marginTop: 10 }}>
              成本流转：领料（借 4001.01 基本生产成本 / 贷 原材料）→ 人工与制造费用（借 4001.01 / 贷 应付职工薪酬等）→ 完工入库（借 1405.01 库存商品 / 贷 4001.01）。
              在产余额保留在 4001.01，全部完工并移转后应为 0；取消完工入库将恢复在产余额。
            </div>
          </>
        ) : null}
      </Drawer>

      {/* 领料 */}
      <MfgIssueModal
        open={!!issueState}
        title={issueState ? `生产领料 · ${issueState.order.doc_no}` : '生产领料'}
        items={mm?.items}
        defaultVdate={businessDate}
        defaultLines={issueState?.defaultLines || []}
        saving={savingAction}
        onCancel={() => setIssueState(null)}
        onSave={saveIssue}
        onRefresh={onRefresh}
      />

      {/* 费用归集 */}
      <MfgCostModal
        open={!!costState}
        title={costState ? `归集人工 / 制造费用 · ${costState.order.doc_no}` : '费用归集'}
        fixedOrder={costState?.order}
        defaultVdate={businessDate}
        accounts={mm?.accounts}
        defaultLaborId={mm?.default_labor_credit_id}
        defaultOverheadId={mm?.default_overhead_credit_id}
        saving={savingAction}
        onCancel={() => setCostState(null)}
        onSave={saveCost}
      />

      {/* 完工入库 */}
      <Modal
        open={!!finishState}
        title={finishState ? `完工入库 · ${finishState.order.doc_no}` : '完工入库'}
        width={560}
        onCancel={() => setFinishState(null)}
        maskClosable={false}
        footer={(
          <Space>
            <Button onClick={() => setFinishState(null)} disabled={savingAction}>取消</Button>
            <Button type="primary" loading={savingAction} onClick={submitFinish}>确认完工入库</Button>
          </Space>
        )}
      >
        {finishState ? (
          <>
            <Alert
              type="info" showIcon style={{ marginBottom: 12 }}
              message={`成品：${finishState.order.item_code} ${finishState.order.item_name} · 剩余未完工 ${qtyText(finishState.order.summary?.remaining_qty)} ${finishState.order.uom}`}
              description="完工入库创建即提交：按本次完工数量占全部计划数量的比例，将累计生产成本（材料 + 人工 + 制造费用）从在制品结转至成品仓；最后一次完工时结转全部剩余在产成本。"
            />
            <Form form={finishForm} layout="vertical" size="small">
              <div className="mfg-form-row">
                <Form.Item name="vdate" label="入库日期" rules={[{ required: true, message: '请选择日期' }]} style={{ width: 190 }}>
                  <DatePicker style={{ width: '100%' }} format="YYYY-MM-DD" />
                </Form.Item>
                <Form.Item
                  name="qty" label="本次完工数量" style={{ flex: 1 }}
                  rules={[
                    { required: true, message: '请输入完工数量' },
                    {
                      validator: async (_, value) => {
                        const max = Number(finishState.order.summary?.remaining_qty) || 0
                        if (Number(value) > max + 0.0005) throw new Error(`本次完工数量不能超过剩余未完工数量 ${qtyText(max)}`)
                      },
                    },
                  ]}
                >
                  <InputNumber min={0.0001} step={1} style={{ width: '100%' }} />
                </Form.Item>
              </div>
              <Form.Item name="lot_code" label="成品批次号（个别计价必填）">
                <Input placeholder="如 202603-FP-01" maxLength={40} />
              </Form.Item>
              <Form.Item name="note" label="备注" style={{ marginBottom: 0 }}>
                <Input.TextArea rows={2} maxLength={200} placeholder="选填" />
              </Form.Item>
            </Form>
          </>
        ) : null}
      </Modal>
    </div>
  )
}