import React, { useContext, useEffect, useMemo, useState } from 'react'
import {
  Alert, App as AntApp, Button, Card, Space, Statistic, Table, Tag, Upload,
} from 'antd'
import { CloudUploadOutlined, FileExcelOutlined, ReloadOutlined, CheckCircleOutlined } from '@ant-design/icons'
import { api, errMsg, fmt } from '../../api'
import { AppCtx } from '../../context'
import useSubmitLock from '../../hooks/useSubmitLock'
import { DIRECTION_COLOR, shortTime } from './shared'

const { Dragger } = Upload

export default function BatchImport({ aiMeta }) {
  const { readOnly } = useContext(AppCtx)
  const { message } = AntApp.useApp()
  const [file, setFile] = useState(null)
  const [fileList, setFileList] = useState([])
  const [preview, setPreview] = useState(null)
  const [previewing, setPreviewing] = useState(false)
  const [committing, setCommitting] = useState(false)
  const [batches, setBatches] = useState([])
  const [loadingBatches, setLoadingBatches] = useState(false)
  const [lastResult, setLastResult] = useState(null)
  const previewLock = useSubmitLock(600)
  const commitLock = useSubmitLock(900)

  const loadBatches = async () => {
    setLoadingBatches(true)
    try {
      const r = await api.aiImportBatches()
      setBatches(r.rows || [])
    } catch (e) {
      message.error(errMsg(e, '加载导入批次失败'))
    } finally {
      setLoadingBatches(false)
    }
  }

  useEffect(() => { loadBatches() }, [])

  const onFileChange = ({ fileList: fl }) => {
    const list = fl.slice(-1)
    setFileList(list)
    const f = list[0]?.originFileObj || null
    setFile(f)
    setPreview(null)
    setLastResult(null)
  }

  const doPreview = () => previewLock(async () => {
    if (!file) {
      message.warning('请先选择 Excel 或 CSV 文件')
      return
    }
    const fd = new FormData()
    fd.append('file', file)
    setPreviewing(true)
    try {
      const r = await api.aiImportPreview(fd)
      setPreview(r)
      message.success(`解析完成：识别 ${r.valid_count} 行有效发票，${r.error_count} 行错误`)
    } catch (e) {
      setPreview(null)
      message.error(errMsg(e, '解析文件失败'))
    } finally {
      setPreviewing(false)
    }
  })

  const doCommit = () => commitLock(async () => {
    if (!file) return
    const fd = new FormData()
    fd.append('file', file)
    setCommitting(true)
    try {
      const r = await api.aiImportCommit(fd)
      setLastResult(r)
      message.success(`导入完成：新增 ${r.inserted_count} 张，重复跳过 ${r.duplicate_count} 张，错误 ${r.error_count} 行`)
      await loadBatches()
    } catch (e) {
      message.error(errMsg(e, '提交导入失败'))
    } finally {
      setCommitting(false)
    }
  })

  const previewColumns = useMemo(() => [
    { title: '行', dataIndex: 'row', width: 56 },
    {
      title: '发票号码 / 种类',
      key: 'num',
      width: 190,
      render: (_, r) => (
        <div>
          <b>{r.invoice_number}</b>
          <div className="ai-sub">{r.invoice_type_label}{r.invoice_code ? ` · ${r.invoice_code}` : ' · 无代码'}</div>
        </div>
      ),
    },
    { title: '开票日期', dataIndex: 'invoice_date', width: 104 },
    {
      title: '销售方',
      dataIndex: 'seller_name',
      ellipsis: true,
      render: (v) => v || '—',
    },
    {
      title: '方向 / 分类',
      key: 'dc',
      width: 150,
      render: (_, r) => (
        <Space size={4} wrap>
          <Tag color={DIRECTION_COLOR[r.direction]}>{r.direction_label}</Tag>
          <Tag>{r.category_label}</Tag>
        </Space>
      ),
    },
    {
      title: '价税合计',
      dataIndex: 'total_amount',
      width: 110,
      align: 'right',
      render: (v) => <span className="ai-num">{fmt(v)}</span>,
    },
    {
      title: '校验',
      key: 'dup',
      width: 120,
      render: (_, r) => {
        if (r.db_duplicate) return <Tag color="blue">库内已存在</Tag>
        if (r.file_duplicate) return <Tag color="orange">文件内重复</Tag>
        return <Tag color="green">可导入</Tag>
      },
    },
  ], [])

  const batchColumns = [
    { title: '批次', dataIndex: 'id', width: 64 },
    {
      title: '文件',
      dataIndex: 'filename',
      ellipsis: true,
      render: (v, r) => (
        <span><FileExcelOutlined style={{ color: 'var(--success)', marginRight: 6 }} />{v}<span className="ai-sub"> · {String(r.format || '').toUpperCase()}</span></span>
      ),
    },
    {
      title: '结果',
      key: 'result',
      width: 240,
      render: (_, r) => (
        <Space size={4} wrap>
          <Tag color="green">新增 {r.inserted_count}</Tag>
          <Tag color="blue">重复 {r.duplicate_count}</Tag>
          <Tag color={r.error_count ? 'red' : 'default'}>错误 {r.error_count}</Tag>
        </Space>
      ),
    },
    { title: '总行数', dataIndex: 'total_rows', width: 76 },
    { title: '状态', dataIndex: 'status', width: 86, render: (v) => <Tag color={v === 'imported' ? 'green' : 'red'}>{v === 'imported' ? '已导入' : '失败'}</Tag> },
    { title: '时间', dataIndex: 'created_at', width: 146, render: shortTime },
  ]

  return (
    <div>
      {!readOnly ? (
        <Card size="small" title="上传电子税务局导出文件" className="ai-import-card">
          <div className="ai-import-grid">
            <Dragger
              accept=".xlsx,.xlsm,.csv"
              maxCount={1}
              fileList={fileList}
              beforeUpload={() => false}
              onChange={onFileChange}
              className="ai-import-dragger"
            >
              <p className="ant-upload-drag-icon"><CloudUploadOutlined /></p>
              <p className="ant-upload-text">选择或拖入 Excel / CSV 发票导出文件</p>
              <p className="ant-upload-hint">自动识别电子税务局常见表头；先预览再提交，重复发票不会二次入账</p>
            </Dragger>
            <div className="ai-import-side">
              <Alert
                type="info"
                showIcon
                message="批量导入规则"
                description={(
                  <ul className="ai-tight-list">
                    <li>唯一键：发票种类 + 发票代码 + 发票号码；数电票无代码统一按空串处理。</li>
                    <li>金额勾稽：不含税金额 + 税额 = 价税合计，差 1 分以内视为相等。</li>
                    <li>错误行会单独列出，不影响其他正确行入库；再次上传同一文件 0 新增。</li>
                    <li>销售发票 / 存货采购发票进入台账后，请走销售或采购模块生成凭证。</li>
                  </ul>
                )}
              />
              <Space wrap style={{ marginTop: 12 }}>
                <Button icon={<FileExcelOutlined />} loading={previewing} disabled={!file} onClick={doPreview}>
                  预览解析
                </Button>
                <Button
                  type="primary"
                  icon={<CheckCircleOutlined />}
                  loading={committing}
                  disabled={!file || !preview}
                  onClick={doCommit}
                >
                  确认导入{preview ? `（预计新增 ${preview.will_import_count}）` : ''}
                </Button>
              </Space>
            </div>
          </div>
        </Card>
      ) : (
        <Alert type="info" showIcon message="当前为只读账号，可查看导入批次与预览说明，不能提交导入。" style={{ marginBottom: 14 }} />
      )}

      {lastResult ? (
        <Alert
          style={{ marginTop: 14 }}
          type={lastResult.error_count ? 'warning' : 'success'}
          showIcon
          closable
          onClose={() => setLastResult(null)}
          message={`最近一次导入：${lastResult.filename}`}
          description={`新增 ${lastResult.inserted_count} 张，重复跳过 ${lastResult.duplicate_count} 张，错误 ${lastResult.error_count} 行，总行数 ${lastResult.total_rows}。`}
        />
      ) : null}

      {preview ? (
        <Card
          size="small"
          style={{ marginTop: 14 }}
          title={`解析预览 · ${preview.filename}`}
          extra={<span className="ai-muted">表头位于第 {preview.header_row} 行 · 置信度 {preview.confidence}%</span>}
        >
          <div className="ai-stat-grid ai-stat-grid-5">
            <div className="ai-stat-card">
              <Statistic title="数据行数" value={preview.total_rows} />
            </div>
            <div className="ai-stat-card is-green">
              <Statistic title="有效发票" value={preview.valid_count} />
            </div>
            <div className="ai-stat-card is-blue">
              <Statistic title="本次将导入" value={preview.will_import_count} />
            </div>
            <div className="ai-stat-card is-gold">
              <Statistic title="重复（库内 / 文件内）" value={`${preview.existing_duplicate_count} / ${preview.file_duplicate_count}`} />
            </div>
            <div className="ai-stat-card is-red">
              <Statistic title="错误行" value={preview.error_count} />
            </div>
          </div>

          <div className="ai-mapping-row">
            <span className="ai-muted">列映射：</span>
            {(preview.mapping || []).map((m) => (
              <Tag key={m.field}>{m.label} ← {m.column}</Tag>
            ))}
          </div>

          {preview.errors?.length ? (
            <Alert
              type="warning"
              showIcon
              style={{ marginBottom: 10 }}
              message={`有 ${preview.error_count} 行未通过校验（不会入库）`}
              description={(
                <div className="ai-error-lines">
                  {preview.errors.slice(0, 10).map((e, i) => <div key={i}>第 {e.row} 行：{e.message}</div>)}
                  {preview.errors.length > 10 ? <div>… 其余 {preview.errors.length - 10} 行略</div> : null}
                </div>
              )}
            />
          ) : null}

          <Table
            rowKey={(r, i) => `${r.row}-${r.invoice_number}-${i}`}
            size="small"
            columns={previewColumns}
            dataSource={preview.preview || []}
            pagination={{ pageSize: 10, showSizeChanger: false }}
            scroll={{ x: 880 }}
          />
        </Card>
      ) : null}

      <Card
        size="small"
        style={{ marginTop: 14 }}
        title="导入批次"
        extra={<Button size="small" icon={<ReloadOutlined />} onClick={loadBatches}>刷新</Button>}
      >
        <Table
          rowKey="id"
          size="small"
          loading={loadingBatches}
          columns={batchColumns}
          dataSource={batches}
          pagination={{ pageSize: 8, showSizeChanger: false }}
          scroll={{ x: 760 }}
          expandable={{
            expandedRowRender: (r) => (r.errors?.length ? (
              <div className="ai-error-lines">
                {r.errors.slice(0, 20).map((e, i) => <div key={i}>第 {e.row} 行：{e.message}</div>)}
              </div>
            ) : <span className="ai-muted">无错误行</span>),
          }}
        />
      </Card>
    </div>
  )
}