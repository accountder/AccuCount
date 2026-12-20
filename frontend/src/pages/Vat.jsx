import React, { useContext, useEffect, useState } from 'react'
import {
  Alert, Button, Card, Col, Form, Input, InputNumber, Row, Space, Statistic,
  Switch, Table, Tabs, Tag, App as AntApp,
} from 'antd'
import { CalculatorOutlined, ReloadOutlined, SaveOutlined } from '@ant-design/icons'
import { api, errMsg, fmt } from '../api'
import { AppCtx } from '../context'
import PeriodSelect from '../components/PeriodSelect'
import TaxPolicyPanel from '../components/TaxPolicyPanel'
import { useNavigate } from 'react-router-dom'
import useSubmitLock from '../hooks/useSubmitLock'

export default function Vat() {
  const { meta, readOnly } = useContext(AppCtx)
  const [period, setPeriod] = useState(meta.open_period || meta.periods[0]?.code)
  const [tab, setTab] = useState('book')
  const [book, setBook] = useState(null)
  const [decl, setDecl] = useState(null)
  const [year, setYear] = useState(null)
  const [chk, setChk] = useState(null)
  const [loading, setLoading] = useState(false)
  const [saving, setSaving] = useState(false)
  const [form] = Form.useForm()
  const saveLock = useSubmitLock(600)
  const { message } = AntApp.useApp()
  const navigate = useNavigate()

  const isSmall = book?.taxpayer_type === 'small_scale'

  const load = async () => {
    setLoading(true)
    try {
      const [b, c] = await Promise.all([api.vatBook({ period }), api.vatCheck({ period })])
      setBook(b)
      setChk(c)
      form.setFieldsValue(b.saved)
    } catch (e) {
      message.error(errMsg(e))
    } finally {
      setLoading(false)
    }
  }

  const loadSub = async () => {
    if (tab === 'decl') {
      try {
        setDecl(await api.vatDeclaration({ period }))
      } catch (e) {
        message.error(errMsg(e))
      }
    }
    if (tab === 'year') {
      try {
        setYear(await api.vatTable({ year: Number(period.slice(0, 4)) }))
      } catch (e) {
        message.error(errMsg(e))
      }
    }
  }

  useEffect(() => {
    load()
  }, [period])

  useEffect(() => {
    loadSub()
  }, [tab, period])

  const save = () => saveLock(async () => {
    let v
    try {
      v = await form.validateFields()
    } catch {
      return
    }
    setSaving(true)
    try {
      await api.saveVatBook({ period }, v)
      message.success('已保存调整项')
      load()
    } catch (e) {
      message.error(errMsg(e))
    } finally {
      setSaving(false)
    }
  })

  const onPolicyChanged = async () => {
    await load()
    await loadSub()
  }

  const statCards = isSmall
    ? [
      { title: '销售额（不含税）', value: book?.total_sales, color: 'var(--brand)' },
      { title: '简易计税应纳税额', value: book?.output_tax, color: 'var(--brand)' },
      { title: '免征增值税', value: book?.exempt_amount, color: book?.exempt_amount ? 'var(--success)' : 'var(--muted)' },
      { title: '本期应纳税额', value: book?.payable, color: 'var(--danger)' },
      { title: '本期已缴', value: book?.paid, color: 'var(--muted)' },
    ]
    : [
      { title: '销项税额', value: book?.output_tax, color: 'var(--brand)' },
      { title: '进项税额', value: book?.input_tax, color: 'var(--success)' },
      { title: '本期应纳税额', value: book?.payable, color: 'var(--danger)' },
      { title: '期末留抵', value: book?.closing_credit, color: book?.closing_credit ? 'var(--warning)' : 'var(--muted)' },
      { title: '本期已缴', value: book?.paid, color: 'var(--muted)' },
    ]

  const pageDesc = isSmall
    ? `${period} · 小规模纳税人简易计税口径 · 征收率分档汇总 · 月销售额未超过起征点免征增值税`
    : `${period} · 一般纳税人一般计税口径 · 销项/进项按凭证行税率分档 · 留抵按 2221.01 累计余额判定`

  return (
    <div>
      <div className="page-head">
        <div>
          <h1 className="page-title">增值税</h1>
          <div className="page-desc">{pageDesc}</div>
        </div>
        <Space>
          {book ? (
            <Tag color={isSmall ? 'cyan' : 'blue'}>
              {isSmall ? '小规模纳税人 · 简易计税' : '一般纳税人 · 一般计税'}
            </Tag>
          ) : null}
          <PeriodSelect meta={meta} value={period} onChange={setPeriod} />
          <Button size="small" icon={<ReloadOutlined />} aria-label="刷新增值税数据" onClick={() => { load(); loadSub() }} />
          {!readOnly ? (
            <Button size="small" icon={<CalculatorOutlined />} onClick={() => navigate('/periods?card=surtax')}>
              附加税测算
            </Button>
          ) : null}
        </Space>
      </div>

      {chk?.issues?.length ? (
        <div style={{ marginBottom: 12 }}>
          {chk.issues.map((it, i) => (
            <Alert
              key={i}
              type={it.level === 'error' ? 'error' : it.level === 'warn' ? 'warning' : 'info'}
              showIcon
              style={{ marginBottom: 6 }}
              message={it.msg}
            />
          ))}
        </div>
      ) : null}

      <div style={{ display: 'flex', gap: 12, marginBottom: 12 }}>
        {statCards.map((c) => (
          <Card key={c.title} size="small" bordered={false} style={{ flex: 1 }}>
            <Statistic
              title={c.title} value={c.value || 0} precision={2}
              valueStyle={{ fontSize: 21, color: c.color }}
            />
          </Card>
        ))}
      </div>

      <Card size="small" bordered={false}>
        <Tabs
          size="small"
          activeKey={tab}
          onChange={setTab}
          items={[
            {
              key: 'book',
              label: '台账',
              children: (
                <Row gutter={16}>
                  <Col span={isSmall ? 15 : 14}>
                    <div style={{ fontSize: 12, color: 'var(--muted)', marginBottom: 6 }}>
                      {isSmall
                        ? '简易计税按征收率分档（不含税销售额 × 征收率，附列资料一取数）'
                        : '销项按税率分档（附列资料一取数）'}
                    </div>
                    <Table
                      rowKey="rate"
                      size="small"
                      pagination={false}
                      loading={loading}
                      dataSource={book?.output_by_rate || []}
                      locale={{ emptyText: isSmall ? '本期无简易计税销售额' : '本期无销项税额' }}
                      columns={[
                        { title: isSmall ? '征收率' : '税率', dataIndex: 'label', width: 100 },
                        { title: '销售额', dataIndex: 'sales', className: 'num', render: (v) => fmt(v) },
                        { title: isSmall ? '应纳税额' : '销项税额', dataIndex: 'tax', className: 'num', render: (v) => fmt(v) },
                      ]}
                      summary={(rows) => (
                        <Table.Summary.Row style={{ fontWeight: 600, background: 'var(--surface-soft)' }}>
                          <Table.Summary.Cell index={0}>合计</Table.Summary.Cell>
                          <Table.Summary.Cell index={1} className="num">
                            {fmt(rows.reduce((s, r) => s + r.sales, 0))}
                          </Table.Summary.Cell>
                          <Table.Summary.Cell index={2} className="num">
                            {fmt(rows.reduce((s, r) => s + r.tax, 0))}
                          </Table.Summary.Cell>
                        </Table.Summary.Row>
                      )}
                    />
                    {isSmall ? (
                      <div className="vat-small-note">
                        <div><span>月销售额（不含税）</span><b className="mono-num">{fmt(book?.total_sales)}</b></div>
                        <div><span>月起征点</span><b className="mono-num">{fmt(book?.threshold)}</b></div>
                        <div><span>简易计税应纳税额</span><b className="mono-num">{fmt(book?.output_tax)}</b></div>
                        <div>
                          <span>免征增值税</span>
                          <b className="mono-num" style={{ color: book?.exempt_amount ? 'var(--success)' : 'var(--muted)' }}>
                            {fmt(book?.exempt_amount)}
                          </b>
                        </div>
                      </div>
                    ) : (
                      <>
                        <div style={{ fontSize: 12, color: 'var(--muted)', margin: '18px 0 6px' }}>
                          进项按税率分档（附列资料二取数）
                        </div>
                        <Table
                          rowKey="rate"
                          size="small"
                          pagination={false}
                          loading={loading}
                          dataSource={book?.input_by_rate || []}
                          locale={{ emptyText: '本期无进项税额' }}
                          columns={[
                            { title: '税率', dataIndex: 'label', width: 100 },
                            { title: '进项税额', dataIndex: 'amount', className: 'num', render: (v) => fmt(v) },
                          ]}
                          summary={(rows) => (
                            <Table.Summary.Row style={{ fontWeight: 600, background: 'var(--surface-soft)' }}>
                              <Table.Summary.Cell index={0}>合计</Table.Summary.Cell>
                              <Table.Summary.Cell index={1} className="num">
                                {fmt(rows.reduce((s, r) => s + r.amount, 0))}
                              </Table.Summary.Cell>
                            </Table.Summary.Row>
                          )}
                        />
                        {book?.transfer_out ? (
                          <div style={{ marginTop: 10, fontSize: 12 }}>
                            <Tag color="orange">进项税额转出 {fmt(book.transfer_out)}</Tag>
                            已从可抵扣进项中扣除
                          </div>
                        ) : null}
                      </>
                    )}
                  </Col>
                  <Col span={isSmall ? 9 : 10}>
                    <div style={{ fontSize: 12, color: 'var(--muted)', marginBottom: 8 }}>
                      手工调整项（账面无法自动区分的情况）
                    </div>
                    <Form form={form} layout="vertical" size="small" disabled={readOnly}>
                      <Form.Item
                        name="adjust_output_tax"
                        label="调整销项税额"
                        tooltip={isSmall ? '未开票销售额按征收率计算的应纳税额（计入 2221.18 简易计税）' : '未开票收入、视同销售等补记的销项'}
                      >
                        <InputNumber precision={2} style={{ width: '100%' }} />
                      </Form.Item>
                      {!isSmall ? (
                        <Form.Item name="adjust_input_tax" label="调整进项税额" tooltip="计算抵扣（如农产品收购发票）、补认证进项">
                          <InputNumber precision={2} style={{ width: '100%' }} />
                        </Form.Item>
                      ) : null}
                      <Form.Item name="paid_tax" label="本期实际缴纳">
                        <InputNumber precision={2} style={{ width: '100%' }} />
                      </Form.Item>
                      <Form.Item name="adjust_note" label="调整说明">
                        <Input.TextArea rows={2} placeholder="如：10 月未开票收入 5 万，补计税额" />
                      </Form.Item>
                      <Form.Item name="confirmed" label="已确认申报" valuePropName="checked">
                        <Switch />
                      </Form.Item>
                      {!readOnly ? (
                        <Space>
                          <Button type="primary" size="small" icon={<SaveOutlined />} loading={saving} disabled={readOnly} onClick={save}>
                            保存
                          </Button>
                        </Space>
                      ) : null}
                    </Form>
                    {isSmall ? (
                      <div className="vat-recap">
                        <div>月销售额（不含税）：<b className="mono-num">{fmt(book?.total_sales)}</b></div>
                        <div>月起征点：<b className="mono-num">{fmt(book?.threshold)}</b></div>
                        <div>简易计税应纳税额：<b className="mono-num">{fmt(book?.output_tax)}</b></div>
                        <div style={{ color: book?.exempt_amount ? 'var(--success)' : 'var(--muted)' }}>
                          免征增值税：<b className="mono-num">{fmt(book?.exempt_amount)}</b>
                          {book?.is_exempt ? '（未超过起征点，全额免征）' : ''}
                        </div>
                        <div>本期应纳税额：<b className="mono-num">{fmt(book?.payable)}</b></div>
                        <div>本期已缴：<b className="mono-num">{fmt(book?.paid)}</b></div>
                        <div style={{ color: book?.unpaid ? 'var(--danger)' : 'var(--success)' }}>
                          欠缴（未缴）：<b className="mono-num">{fmt(book?.unpaid)}</b>
                        </div>
                        <div style={{ marginTop: 6, color: 'var(--muted)', lineHeight: 1.7 }}>
                          小规模纳税人适用简易计税，不抵扣进项税、不设留抵；通过 2221.18「简易计税」科目归集。
                          {book?.is_exempt ? '本期符合免征条件，请于期末处理生成「结转免征增值税」凭证。' : ''}
                        </div>
                      </div>
                    ) : (
                      <div className="vat-recap">
                        <div>期初留抵：<b className="mono-num">{fmt(book?.opening_credit)}</b></div>
                        <div>可抵扣进项：<b className="mono-num">{fmt(book?.deductible)}</b></div>
                        <div>账面应交（2221.01）：<b className="mono-num">{fmt(book?.book_payable)}</b></div>
                        <div>账面留抵（2221.01）：<b className="mono-num">{fmt(book?.book_credit)}</b></div>
                        <div style={{ color: book?.diff ? 'var(--danger)' : 'var(--success)' }}>
                          账实差异：<b className="mono-num">{fmt(book?.diff)}</b>
                          {book?.diff ? '（检查涉税科目或转出凭证）' : '（一致）'}
                        </div>
                      </div>
                    )}
                  </Col>
                </Row>
              ),
            },
            {
              key: 'decl',
              label: '申报底稿',
              children: decl ? (
                <>
                  {decl.small_scale ? (
                    <div className="vat-small-decl">
                      <div className="vat-small-decl-title">
                        小规模纳税人简易计税申报摘要
                        {decl.small_scale.is_exempt
                          ? <Tag color="green" style={{ marginLeft: 8 }}>未超起征点 · 免征增值税</Tag>
                          : <Tag color="orange" style={{ marginLeft: 8 }}>超过起征点 · 应纳税</Tag>}
                      </div>
                      <div className="vat-small-decl-grid">
                        <div><span>销售额（不含税）</span><b className="mono-num">{fmt(decl.small_scale.sales)}</b></div>
                        <div><span>月起征点</span><b className="mono-num">{fmt(decl.small_scale.threshold)}</b></div>
                        <div><span>简易计税应纳税额</span><b className="mono-num">{fmt(decl.small_scale.output_tax)}</b></div>
                        <div><span>免征增值税</span><b className="mono-num" style={{ color: decl.small_scale.exempt_amount ? 'var(--success)' : 'var(--muted)' }}>{fmt(decl.small_scale.exempt_amount)}</b></div>
                        <div><span>本期应纳税额</span><b className="mono-num" style={{ color: 'var(--danger)' }}>{fmt(decl.small_scale.payable)}</b></div>
                        <div><span>已缴 / 未缴</span><b className="mono-num">{fmt(decl.small_scale.paid)} / {fmt(decl.small_scale.unpaid)}</b></div>
                      </div>
                    </div>
                  ) : null}
                  <Row gutter={20}>
                    <Col span={12}>
                      <div className="sheet" style={{ padding: 0 }}>
                        <h1 style={{ fontSize: 15 }}>增值税及附加税费申报表（主表）</h1>
                        <div className="sub">税款所属期 {decl.period} · 单位：元</div>
                        <table className="fin" style={{ marginTop: 10 }}>
                          <thead>
                            <tr>
                              <th style={{ width: 56 }}>行次</th>
                              <th>项目</th>
                              <th style={{ width: 140 }}>金额</th>
                            </tr>
                          </thead>
                          <tbody>
                            {decl.main.map((m) => (
                              <tr key={m.no} className={['19', '24', '34'].includes(m.no) ? 'bold' : ''}>
                                <td style={{ textAlign: 'center' }}>{m.no}</td>
                                <td>{m.label}</td>
                                <td className="amt">{fmt(m.value)}</td>
                              </tr>
                            ))}
                          </tbody>
                        </table>
                        <div style={{ marginTop: 12, fontSize: 12, color: 'var(--muted)' }}>
                          第 34 行大于 0 表示本期需补缴，小于 0 表示可退或结转下期。
                        </div>
                      </div>
                    </Col>
                    <Col span={12}>
                      <div style={{ fontSize: 12, color: 'var(--muted)', marginBottom: 6 }}>
                        {decl.small_scale ? '附列资料一（简易计税征收率明细）' : '附列资料一（销项明细）'}
                      </div>
                      <table className="fin">
                        <thead>
                          <tr>
                            <th>{decl.small_scale ? '征收率' : '税率'}</th>
                            <th>销售额</th>
                            <th>{decl.small_scale ? '应纳税额' : '销项税额'}</th>
                          </tr>
                        </thead>
                        <tbody>
                          {decl.sheet1.length ? (
                            decl.sheet1.map((r) => (
                              <tr key={r.rate}>
                                <td style={{ textAlign: 'center' }}>{r.label}</td>
                                <td className="amt">{fmt(r.sales)}</td>
                                <td className="amt">{fmt(r.tax)}</td>
                              </tr>
                            ))
                          ) : (
                            <tr><td colSpan={3} style={{ textAlign: 'center', color: 'var(--muted-soft)' }}>本期无销售额</td></tr>
                          )}
                          <tr className="bold">
                            <td style={{ textAlign: 'center' }}>合计</td>
                            <td className="amt">{fmt(decl.summary.output_tax ? decl.sheet1.reduce((s, r) => s + r.sales, 0) : 0)}</td>
                            <td className="amt">{fmt(decl.summary.output_tax)}</td>
                          </tr>
                        </tbody>
                      </table>

                      {decl.small_scale ? (
                        <>
                          <div style={{ fontSize: 12, color: 'var(--muted)', margin: '16px 0 6px' }}>附列资料二（进项明细）</div>
                          <Alert
                            type="info" showIcon
                            message="小规模纳税人适用简易计税，不抵扣进项税额，无需填报进项明细。"
                            description="取得的进项发票税额应计入相关成本费用；如发生销售折让等情形，请通过红字发票按金额红冲。"
                          />
                        </>
                      ) : (
                        <>
                          <div style={{ fontSize: 12, color: 'var(--muted)', margin: '16px 0 6px' }}>附列资料二（进项明细）</div>
                          <table className="fin">
                            <thead>
                              <tr>
                                <th>税率</th>
                                <th>进项税额</th>
                              </tr>
                            </thead>
                            <tbody>
                              {decl.sheet2.detail.length ? (
                                decl.sheet2.detail.map((r) => (
                                  <tr key={r.rate}>
                                    <td style={{ textAlign: 'center' }}>{r.label}</td>
                                    <td className="amt">{fmt(r.amount)}</td>
                                  </tr>
                                ))
                              ) : (
                                <tr><td colSpan={2} style={{ textAlign: 'center', color: 'var(--muted-soft)' }}>本期无进项</td></tr>
                              )}
                              {decl.sheet2.transfer_out ? (
                                <tr>
                                  <td style={{ textAlign: 'center' }}>进项税额转出</td>
                                  <td className="amt">-{fmt(decl.sheet2.transfer_out)}</td>
                                </tr>
                              ) : null}
                              <tr className="bold">
                                <td style={{ textAlign: 'center' }}>合计</td>
                                <td className="amt">{fmt(decl.sheet2.total)}</td>
                              </tr>
                            </tbody>
                          </table>
                        </>
                      )}

                      <div style={{ fontSize: 12, color: 'var(--muted)', margin: '16px 0 6px' }}>附加税费（以应纳增值税为基数）</div>
                      <table className="fin">
                        <thead>
                          <tr>
                            <th>税种</th>
                            <th style={{ width: 90 }}>费率</th>
                            <th style={{ width: 120 }}>金额</th>
                          </tr>
                        </thead>
                        <tbody>
                          {decl.surtax.map((s) => (
                            <tr key={s.code}>
                              <td>{s.name}</td>
                              <td style={{ textAlign: 'center' }}>{(s.rate / 100).toFixed(0)}%</td>
                              <td className="amt">{fmt(s.amount)}</td>
                            </tr>
                          ))}
                          <tr className="bold">
                            <td colSpan={2} style={{ textAlign: 'right' }}>合计</td>
                            <td className="amt">{fmt(decl.surtax.reduce((a, b) => a + b.amount, 0))}</td>
                          </tr>
                        </tbody>
                      </table>
                    </Col>
                  </Row>
                </>
              ) : null,
            },
            {
              key: 'year',
              label: `${period.slice(0, 4)} 年度`,
              children: year ? (
                <Table
                  rowKey="period"
                  size="small"
                  pagination={false}
                  dataSource={year.rows}
                  columns={[
                    { title: '期间', dataIndex: 'period', width: 88 },
                    {
                      title: '纳税人身份', dataIndex: 'taxpayer_type', width: 104,
                      render: (v) => (
                        v === 'small_scale'
                          ? <Tag color="cyan">小规模</Tag>
                          : <Tag color="blue">一般</Tag>
                      ),
                    },
                    { title: '销售额', dataIndex: 'sales', className: 'num', render: (v) => (v ? fmt(v) : '') },
                    { title: '销项 / 简易计税', dataIndex: 'output', className: 'num', render: (v) => (v ? fmt(v) : '') },
                    {
                      title: '免征增值税', dataIndex: 'exempt', className: 'num',
                      render: (v) => (v ? <span style={{ color: 'var(--success)' }}>{fmt(v)}</span> : ''),
                    },
                    { title: '进项税额', dataIndex: 'input', className: 'num', render: (v) => (v ? fmt(v) : '') },
                    { title: '进项转出', dataIndex: 'transfer_out', className: 'num', render: (v) => (v ? fmt(v) : '') },
                    {
                      title: '应纳税额', dataIndex: 'payable', className: 'num',
                      render: (v) => (v ? <b style={{ color: 'var(--danger)' }}>{fmt(v)}</b> : ''),
                    },
                    {
                      title: '期末留抵', dataIndex: 'closing_credit', className: 'num',
                      render: (v) => (v ? <span style={{ color: 'var(--warning)' }}>{fmt(v)}</span> : ''),
                    },
                    { title: '已缴', dataIndex: 'paid', className: 'num', render: (v) => (v ? fmt(v) : '') },
                    {
                      title: '欠缴', dataIndex: 'unpaid', className: 'num',
                      render: (v) => (v ? <span style={{ color: 'var(--danger)' }}>{fmt(v)}</span> : ''),
                    },
                  ]}
                  summary={() => (
                    <Table.Summary.Row style={{ fontWeight: 600, background: 'var(--surface-soft)' }}>
                      <Table.Summary.Cell index={0}>全年</Table.Summary.Cell>
                      <Table.Summary.Cell index={1} />
                      <Table.Summary.Cell index={2} className="num">{fmt(year.total.sales)}</Table.Summary.Cell>
                      <Table.Summary.Cell index={3} className="num">{fmt(year.total.output)}</Table.Summary.Cell>
                      <Table.Summary.Cell index={4} className="num" style={{ color: 'var(--success)' }}>{fmt(year.total.exempt)}</Table.Summary.Cell>
                      <Table.Summary.Cell index={5} className="num">{fmt(year.total.input)}</Table.Summary.Cell>
                      <Table.Summary.Cell index={6} />
                      <Table.Summary.Cell index={7} className="num">{fmt(year.total.payable)}</Table.Summary.Cell>
                      <Table.Summary.Cell index={8} />
                      <Table.Summary.Cell index={9} className="num">{fmt(year.total.paid)}</Table.Summary.Cell>
                      <Table.Summary.Cell index={10} />
                    </Table.Summary.Row>
                  )}
                />
              ) : null,
            },
            {
              key: 'policy',
              label: '纳税人设置',
              children: <TaxPolicyPanel onChanged={onPolicyChanged} />,
            },
          ]}
        />
      </Card>
    </div>
  )
}