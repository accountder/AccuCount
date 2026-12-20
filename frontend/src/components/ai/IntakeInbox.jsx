import React, { useContext, useEffect, useState } from 'react'
import {
  Alert, App as AntApp, Button, Card, Descriptions, Drawer, Input, Select, Space, Table, Tag, Typography, Upload,
} from 'antd'
import { InboxOutlined, ReloadOutlined, SendOutlined } from '@ant-design/icons'
import { useNavigate } from 'react-router-dom'
import { api, errMsg } from '../../api'
import { AppCtx } from '../../context'
import useSubmitLock from '../../hooks/useSubmitLock'
import FeishuChannelCard from './FeishuChannelCard'
import FeishuConfigModal from './FeishuConfigModal'
import {
  INTAKE_COLOR, ITEM_COLOR, fileSizeText, humanSummary, shortTime,
} from './shared'

const { Dragger } = Upload

export default function IntakeInbox() {
  const { readOnly, enabledModules } = useContext(AppCtx)
  const feishuEnabled = !!enabledModules?.has('ai_tax.feishu')
  const { message } = AntApp.useApp()
  const navigate = useNavigate()
  const [rows, setRows] = useState([])
  const [loading, setLoading] = useState(false)
  const [status, setStatus] = useState()
  const [fileList, setFileList] = useState([])
  const [text, setText] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [detail, setDetail] = useState(null)
  const [detailLoading, setDetailLoading] = useState(false)
  const [feishu, setFeishu] = useState(null)
  const [feishuLoading, setFeishuLoading] = useState(false)
  const [feishuOpen, setFeishuOpen] = useState(false)
  const submitLock = useSubmitLock(700)
  const reprocessLock = useSubmitLock(700)

  const loadFeishu = async (silent = false) => {
    if (!feishuEnabled) {
      setFeishu(null)
      return
    }
    if (!silent) setFeishuLoading(true)
    try {
      setFeishu(await api.aiFeishuStatus())
    } catch (e) {
      if (!silent) message.error(errMsg(e, '加载飞书渠道状态失败'))
    } finally {
      if (!silent) setFeishuLoading(false)
    }
  }

  useEffect(() => {
    if (!feishuEnabled) {
      setFeishu(null)
      setFeishuOpen(false)
      return undefined
    }
    loadFeishu()
    const timer = setInterval(() => { loadFeishu(true) }, 5000)
    return () => clearInterval(timer)
  }, [feishuEnabled])

  const load = async (silent = false) => {
    if (!silent) setLoading(true)
    try {
      const r = await api.aiIntakeList({ status: status || undefined, size: 50 })
      setRows(r.rows || [])
    } catch (e) {
      if (!silent) message.error(errMsg(e, '加载收件箱失败'))
    } finally {
      if (!silent) setLoading(false)
    }
  }

  useEffect(() => { load() }, [status])

  useEffect(() => {
    const pending = rows.some((r) => ['queued', 'processing'].includes(r.status))
    const detailPending = detail && ['queued', 'processing'].includes(detail.status)
    if (!pending && !detailPending) return undefined
    const timer = setInterval(async () => {
      await load(true)
      if (detailPending) {
        try {
          const d = await api.aiIntakeDetail(detail.id)
          setDetail(d)
          if (!['queued', 'processing'].includes(d.status)) await load(true)
        } catch { /* silent */ }
      }
    }, 1400)
    return () => clearInterval(timer)
  }, [rows, detail, status])

  const refreshDetail = async (id) => {
    try {
      const d = await api.aiIntakeDetail(id)
      setDetail((cur) => (cur && cur.id === id ? d : cur))
    } catch { /* silent */ }
  }

  const submit = () => submitLock(async () => {
    const files = fileList.map((f) => f.originFileObj).filter(Boolean)
    if (!files.length && !text.trim()) {
      message.warning('请上传文件或填写文字内容')
      return
    }
    const fd = new FormData()
    files.forEach((f) => fd.append('files', f))
    fd.append('text', text.trim())
    fd.append('channel', 'web')
    setSubmitting(true)
    try {
      const r = await api.aiCreateIntake(fd)
      message.success('已提交到收件箱，后台开始识别')
      setFileList([])
      setText('')
      setDetail(r)
      await load()
      setTimeout(() => { load(true); refreshDetail(r.id) }, 700)
      setTimeout(() => { load(true); refreshDetail(r.id) }, 1800)
    } catch (e) {
      message.error(errMsg(e, '提交识别失败'))
    } finally {
      setSubmitting(false)
    }
  })

  const openDetail = async (row) => {
    setDetail(row)
    setDetailLoading(true)
    try {
      setDetail(await api.aiIntakeDetail(row.id))
    } catch (e) {
      message.error(errMsg(e))
    } finally {
      setDetailLoading(false)
    }
  }

  const reprocess = (id) => reprocessLock(async () => {
    try {
      const r = await api.aiReprocessIntake(id)
      setDetail(r)
      message.success('已重新加入识别队列')
      await load()
    } catch (e) {
      message.error(errMsg(e))
    }
  })

  const columns = [
    { title: '编号', dataIndex: 'id', width: 64 },
    {
      title: '来源',
      dataIndex: 'channel_label',
      width: 96,
      render: (v, r) => <Tag color={r.channel === 'feishu' ? 'blue' : 'default'}>{v}</Tag>,
    },
    {
      title: '内容',
      key: 'summary',
      ellipsis: true,
      render: (_, r) => <span title={humanSummary(r)}>{humanSummary(r)}</span>,
    },
    { title: '明细', dataIndex: 'item_count', width: 64, render: (v) => `${v} 项` },
    {
      title: '状态',
      dataIndex: 'status',
      width: 108,
      render: (v, r) => <Tag color={INTAKE_COLOR[v]}>{r.status_label || v}</Tag>,
    },
    { title: '时间', dataIndex: 'created_at', width: 146, render: shortTime },
    {
      title: '操作',
      key: 'actions',
      width: 150,
      render: (_, r) => (
        <Space size={4}>
          <Button type="link" size="small" onClick={() => openDetail(r)}>查看</Button>
          {!readOnly && ['partial', 'failed'].includes(r.status) ? (
            <Button type="link" size="small" onClick={() => reprocess(r.id)}>重新识别</Button>
          ) : null}
        </Space>
      ),
    },
  ]

  const detailCanRetry = detail && !readOnly && (
    ['partial', 'failed'].includes(detail.status)
    || (detail.items || []).some((x) => ['failed', 'needs_review', 'pending'].includes(x.status))
  )

  return (
    <div>
      {feishuEnabled ? (
        <FeishuChannelCard
          status={feishu}
          loading={feishuLoading}
          readOnly={readOnly}
          onConfigure={() => setFeishuOpen(true)}
          onRefresh={() => loadFeishu()}
        />
      ) : null}

      {!readOnly ? (
        <Card size="small" className="ai-inbox-compose" title="投递票据" style={{ marginBottom: 12 }}>
          <div className="ai-inbox-grid">
            <Dragger
              multiple
              fileList={fileList}
              beforeUpload={() => false}
              onChange={({ fileList: fl }) => setFileList(fl.slice(0, 20))}
              accept=".pdf,.xml,.xlsx,.xlsm,.csv,.txt,.ofd,.jpg,.jpeg,.png"
              className="ai-inbox-dragger"
            >
              <p className="ant-upload-drag-icon"><InboxOutlined /></p>
              <p className="ant-upload-text">点击或拖拽票据文件到这里</p>
              <p className="ant-upload-hint">
                支持 PDF / XML / Excel / CSV / TXT / OFD / 图片，单文件不超过 20MB；扫描件和图片会先归档待 OCR
              </p>
            </Dragger>
            <div className="ai-inbox-text">
              <Input.TextArea
                rows={5}
                value={text}
                onChange={(e) => setText(e.target.value)}
                placeholder="也可以直接粘贴文字或输入票据要素，例如：发票号码：2612… 开票日期：2026-12-10 销售方：… 价税合计：339.00"
                maxLength={10000}
                showCount
              />
              <div className="ai-inbox-actions">
                <span className="ai-muted">文件与文字可同时提交，统一进入收件箱排队识别</span>
                <Button type="primary" icon={<SendOutlined />} loading={submitting} onClick={submit}>
                  提交识别
                </Button>
              </div>
            </div>
          </div>
        </Card>
      ) : null}

      <div className="filter-bar">
        <span className="lb">状态</span>
        <Select
          allowClear
          placeholder="全部状态"
          style={{ width: 140 }}
          value={status}
          onChange={setStatus}
          options={[
            { value: 'queued', label: '排队中' },
            { value: 'processing', label: '处理中' },
            { value: 'done', label: '已完成' },
            { value: 'partial', label: '部分异常' },
            { value: 'failed', label: '失败' },
          ]}
        />
        <div style={{ flex: 1 }} />
        <Button icon={<ReloadOutlined />} onClick={() => load()}>刷新</Button>
      </div>

      <Card size="small" bordered={false}>
        <Table
          rowKey="id"
          size="small"
          loading={loading}
          columns={columns}
          dataSource={rows}
          pagination={{ pageSize: 15, showSizeChanger: false }}
          scroll={{ x: 760 }}
        />
      </Card>

      <Drawer
        title={detail ? `收件箱 #${detail.id} · ${detail.status_label || detail.status}` : '收件箱详情'}
        width={680}
        open={!!detail}
        onClose={() => setDetail(null)}
        loading={detailLoading}
        extra={detailCanRetry ? (
          <Button size="small" onClick={() => reprocess(detail.id)}>重新识别</Button>
        ) : null}
      >
        {detail ? (
          <>
            <Descriptions size="small" column={2} bordered>
              <Descriptions.Item label="来源">{detail.channel_label || detail.channel}</Descriptions.Item>
              <Descriptions.Item label="状态">
                <Tag color={INTAKE_COLOR[detail.status]}>{detail.status_label || detail.status}</Tag>
              </Descriptions.Item>
              <Descriptions.Item label="提交人">{detail.created_by || '—'}</Descriptions.Item>
              <Descriptions.Item label="时间">{shortTime(detail.created_at)}</Descriptions.Item>
              {detail.sender ? (
                <Descriptions.Item label="发送人 open_id" span={detail.external_id ? 1 : 2}>
                  <Typography.Text code copyable={{ text: detail.sender, tooltips: ['复制 open_id', '已复制'] }}>{detail.sender}</Typography.Text>
                </Descriptions.Item>
              ) : null}
              {detail.external_id ? (
                <Descriptions.Item label="外部消息 ID" span={detail.sender ? 1 : 2}>
                  <Typography.Text code copyable={{ text: detail.external_id, tooltips: ['复制消息 ID', '已复制'] }}>{detail.external_id}</Typography.Text>
                </Descriptions.Item>
              ) : null}
              <Descriptions.Item label="内容" span={2}>
                {detail.subject || detail.text || '（文件消息）'}
              </Descriptions.Item>
              {detail.error ? (
                <Descriptions.Item label="异常信息" span={2}>
                  <span style={{ color: 'var(--danger)' }}>{detail.error}</span>
                </Descriptions.Item>
              ) : null}
            </Descriptions>

            <div className="ai-drawer-section-title">明细（{detail.item_count}）</div>
            <Space direction="vertical" size={10} style={{ width: '100%' }}>
              {(detail.items || []).map((it) => {
                const pd = it.parsed_data || {}
                return (
                  <Card key={it.id} size="small" className="ai-intake-item">
                    <div className="ai-intake-item-head">
                      <div>
                        <b>{it.kind === 'text' ? '文字内容' : (it.filename || '附件')}</b>
                        {it.kind === 'file' ? (
                          <span className="ai-muted"> · {fileSizeText(it.size_bytes)} · {it.mime || '未知类型'}</span>
                        ) : null}
                      </div>
                      <Tag color={ITEM_COLOR[it.status]}>{it.status_label || it.status}</Tag>
                    </div>
                    {it.text ? <div className="ai-text-preview">{it.text}</div> : null}
                    <div className="ai-meta-line">
                      {it.parser ? <span>解析器：{it.parser}</span> : null}
                      {it.confidence ? <span>置信度：{it.confidence}%</span> : null}
                      {pd.inserted != null ? <span>新增：{pd.inserted}</span> : null}
                      {pd.duplicates != null ? <span>重复跳过：{pd.duplicates}</span> : null}
                      {pd.candidate_count != null ? <span>候选：{pd.candidate_count}</span> : null}
                    </div>
                    {it.error ? <Alert type="warning" showIcon message={it.error} style={{ marginTop: 8 }} /> : null}
                    {pd.hints && Object.keys(pd.hints).length ? (
                      <div className="ai-hints">
                        识别线索：{Object.entries(pd.hints).filter(([k]) => k !== 'text').map(([k, v]) => `${k}=${v}`).join('；')}
                      </div>
                    ) : null}
                    {(pd.errors || []).length ? (
                      <div className="ai-error-lines">
                        {(pd.errors || []).slice(0, 5).map((x, i) => (
                          <div key={i}>第 {x.row} 行：{x.message}</div>
                        ))}
                      </div>
                    ) : null}
                    {it.invoice_id ? (
                      <div style={{ marginTop: 8 }}>
                        <Button
                          type="link"
                          size="small"
                          style={{ paddingLeft: 0 }}
                          onClick={() => { setDetail(null); navigate(`/ai/invoices?focus=${it.invoice_id}`) }}
                        >
                          查看发票台账 #{it.invoice_id} →
                        </Button>
                      </div>
                    ) : null}
                  </Card>
                )
              })}
            </Space>
          </>
        ) : null}
      </Drawer>

      {feishuEnabled ? (
        <FeishuConfigModal
          open={feishuOpen}
          status={feishu}
          onClose={() => setFeishuOpen(false)}
          onSaved={(s) => { setFeishu(s); loadFeishu(true) }}
        />
      ) : null}
    </div>
  )
}