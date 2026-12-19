import axios from 'axios'

export const TOKEN_KEY = 'accucount_token'
export const USER_KEY = 'accucount_user'

// 兼容 0.1 版本留下的登录态，避免升级后无谓地掉线。
for (const [newKey, oldKey] of [[TOKEN_KEY, 'cnerp_token'], [USER_KEY, 'cnerp_user']]) {
  if (!localStorage.getItem(newKey) && localStorage.getItem(oldKey)) {
    localStorage.setItem(newKey, localStorage.getItem(oldKey))
    localStorage.removeItem(oldKey)
  }
}

const http = axios.create({ baseURL: '/api' })

http.interceptors.request.use((cfg) => {
  const t = localStorage.getItem(TOKEN_KEY)
  if (t) cfg.headers.Authorization = `Bearer ${t}`
  return cfg
})

http.interceptors.response.use(
  (r) => r,
  (e) => {
    if (e.response?.status === 401) {
      localStorage.removeItem(TOKEN_KEY)
      localStorage.removeItem(USER_KEY)
      localStorage.removeItem('cnerp_token')
      localStorage.removeItem('cnerp_user')
      if (!location.pathname.startsWith('/login')) location.reload()
    }
    return Promise.reject(e)
  },
)

export function errMsg(e, fallback = '操作失败') {
  const d = e?.response?.data?.detail
  if (typeof d === 'string') return d
  if (Array.isArray(d) && d.length) return d[0]?.msg || fallback
  return e?.message || fallback
}

export const api = {
  login: (username, password) => http.post('/login', { username, password }).then((r) => r.data),
  changePassword: (p) => http.post('/me/password', p).then((r) => r.data),
  users: () => http.get('/users').then((r) => r.data),
  createUser: (p) => http.post('/users', p).then((r) => r.data),
  updateUser: (id, p) => http.put(`/users/${id}`, p).then((r) => r.data),
  resetUserPassword: (id, p) => http.post(`/users/${id}/reset-password`, p).then((r) => r.data),
  auditLogs: (p) => http.get('/audit-logs', { params: p }).then((r) => r.data),
  downloadBackup: () => http.get('/admin/backup', { responseType: 'blob' }).then((r) => r.data),
  meta: () => http.get('/meta').then((r) => r.data),
  modules: () => http.get('/modules').then((r) => r.data),
  setModule: (code, enabled) => http.put(`/modules/${encodeURIComponent(code)}`, { enabled }).then((r) => r.data),
  updateCompany: (p) => http.put('/company', p).then((r) => r.data),

  accounts: (p) => http.get('/accounts', { params: p }).then((r) => r.data),
  accountBalance: (id, period) =>
    http.get(`/accounts/${id}/balance`, { params: { period } }).then((r) => r.data),
  createAccount: (p) => http.post('/accounts', p).then((r) => r.data),
  createQuickChildAccount: (p) => http.post('/accounts/quick-child', p).then((r) => r.data),
  updateAccount: (id, p) => http.put(`/accounts/${id}`, p).then((r) => r.data),
  deleteAccount: (id) => http.delete(`/accounts/${id}`).then((r) => r.data),

  vouchers: (p) => http.get('/vouchers', { params: p }).then((r) => r.data),
  voucher: (id) => http.get(`/vouchers/${id}`).then((r) => r.data),
  createVoucher: (p, q) => http.post('/vouchers', p, { params: q }).then((r) => r.data),
  updateVoucher: (id, p) => http.put(`/vouchers/${id}`, p).then((r) => r.data),
  deleteVoucher: (id) => http.delete(`/vouchers/${id}`).then((r) => r.data),
  batchVouchers: (p) => http.post('/vouchers/batch', p).then((r) => r.data),
  renumberVouchers: (p) => http.post('/vouchers/renumber', null, { params: p }).then((r) => r.data),
  copyVoucher: (id, p) => http.post(`/vouchers/${id}/copy`, p || {}).then((r) => r.data),
  voucherAction: (id, act) => http.post(`/vouchers/${id}/${act}`).then((r) => r.data),

  trialBalance: (p) => http.get('/reports/trial-balance', { params: p }).then((r) => r.data),
  ledger: (p) => http.get('/reports/ledger', { params: p }).then((r) => r.data),
  balanceSheet: (p) => http.get('/reports/balance-sheet', { params: p }).then((r) => r.data),
  profit: (p) => http.get('/reports/profit', { params: p }).then((r) => r.data),
  check: (p) => http.get('/reports/check', { params: p }).then((r) => r.data),
  stats: (p) => http.get('/stats', { params: p }).then((r) => r.data),

  periods: () => http.get('/periods').then((r) => r.data),
  carryover: (code) => http.post(`/periods/${code}/carryover`).then((r) => r.data),
  closePeriod: (code) => http.post(`/periods/${code}/close`).then((r) => r.data),
  reopenPeriod: (code) => http.post(`/periods/${code}/reopen`).then((r) => r.data),
  closingSummary: (code) => http.get(`/periods/${code}/closing-summary`).then((r) => r.data),
  transferVat: (code) => http.post(`/periods/${code}/transfer-vat`).then((r) => r.data),
  exemptVat: (code) => http.post(`/periods/${code}/exempt-vat`).then((r) => r.data),
  incomeTaxPreview: (code, params) => http.get(`/periods/${code}/income-tax/preview`, { params }).then((r) => r.data),
  confirmIncomeTax: (code, body) => http.post(`/periods/${code}/income-tax/confirm`, body).then((r) => r.data),
  createIncomeTaxVoucher: (code) => http.post(`/periods/${code}/income-tax/voucher`).then((r) => r.data),

  // ---- 往来
  partners: (p) => http.get('/partners', { params: p }).then((r) => r.data),
  partnerOptions: () => http.get('/partners/options').then((r) => r.data),
  createPartner: (p) => http.post('/partners', p).then((r) => r.data),
  updatePartner: (id, p) => http.put(`/partners/${id}`, p).then((r) => r.data),
  deletePartner: (id) => http.delete(`/partners/${id}`).then((r) => r.data),
  partnerLedger: (p) => http.get('/partners/ledger', { params: p }).then((r) => r.data),
  partnerAging: (p) => http.get('/partners/aging', { params: p }).then((r) => r.data),
  runSettle: (p) => http.post('/partners/settle', null, { params: p }).then((r) => r.data),
  clearSettle: (p) => http.delete('/partners/settle', { params: p }).then((r) => r.data),
  statement: (p) => http.get('/partners/statement', { params: p }).then((r) => r.data),
  agingBands: () => http.get('/aging-bands').then((r) => r.data),
  updateAgingBands: (p) => http.put('/aging-bands', p).then((r) => r.data),

  // ---- 期初余额
  opening: (start_period) => http.get('/opening', { params: { start_period } }).then((r) => r.data),
  saveOpening: (body) => http.post('/opening', body).then((r) => r.data),
  confirmOpening: (id) => http.post(`/opening/${id}/confirm`).then((r) => r.data),
  unconfirmOpening: (id) => http.post(`/opening/${id}/unconfirm`).then((r) => r.data),

  // ---- 固定资产
  assets: (p) => http.get('/assets', { params: p }).then((r) => r.data),
  assetMeta: () => http.get('/assets/meta').then((r) => r.data),
  createAsset: (p) => http.post('/assets', p).then((r) => r.data),
  updateAsset: (id, p) => http.put(`/assets/${id}`, p).then((r) => r.data),
  deleteAsset: (id) => http.delete(`/assets/${id}`).then((r) => r.data),
  assetSummary: (p) => http.get('/assets/summary', { params: p }).then((r) => r.data),
  depreciation: (p) => http.get('/assets/depreciation', { params: p }).then((r) => r.data),
  postDepreciation: (p) => http.post('/assets/depreciation', null, { params: p }).then((r) => r.data),
  unpostDepreciation: (p) => http.delete('/assets/depreciation', { params: p }).then((r) => r.data),
  assetSchedule: (id) => http.get(`/assets/${id}/schedule`).then((r) => r.data),
  depreciationCalculate: (params) => http.get('/assets/depreciation/calculate', { params }).then((r) => r.data),
  capitalizeAsset: (id, p) => http.post(`/assets/${id}/capitalize`, p).then((r) => r.data),
  disposeAsset: (id, p) => http.post(`/assets/${id}/dispose`, p).then((r) => r.data),

  // ---- 增值税
  vatBook: (p) => http.get('/vat/book', { params: p }).then((r) => r.data),
  saveVatBook: (p, body) => http.put('/vat/book', body, { params: p }).then((r) => r.data),
  vatTable: (p) => http.get('/vat/table', { params: p }).then((r) => r.data),
  vatDeclaration: (p) => http.get('/vat/declaration', { params: p }).then((r) => r.data),
  vatCheck: (p) => http.get('/vat/check', { params: p }).then((r) => r.data),
  postSurtax: (p) => http.post('/vat/surtax', null, { params: p }).then((r) => r.data),
  surtaxPreview: (params) => http.get('/vat/surtax/preview', { params }).then((r) => r.data),
  confirmSurtax: (body) => http.post('/vat/surtax/confirm', body).then((r) => r.data),
  createSurtaxVoucher: (period) => http.post('/vat/surtax/voucher', null, { params: { period } }).then((r) => r.data),

  // ---- 库存
  inventoryMeta: () => http.get('/inventory/meta').then((r) => r.data),
  inventoryItems: () => http.get('/inventory/items').then((r) => r.data),
  createInventoryItem: (p) => http.post('/inventory/items', p).then((r) => r.data),
  updateInventoryItem: (id, p) => http.put(`/inventory/items/${id}`, p).then((r) => r.data),
  warehouses: () => http.get('/inventory/warehouses').then((r) => r.data),
  createWarehouse: (p) => http.post('/inventory/warehouses', p).then((r) => r.data),
  updateWarehouse: (id, p) => http.put(`/inventory/warehouses/${id}`, p).then((r) => r.data),
  stockEntries: (p) => http.get('/inventory/entries', { params: p }).then((r) => r.data),
  stockEntry: (id) => http.get(`/inventory/entries/${id}`).then((r) => r.data),
  createStockEntry: (p) => http.post('/inventory/entries', p).then((r) => r.data),
  updateStockEntry: (id, p) => http.put(`/inventory/entries/${id}`, p).then((r) => r.data),
  deleteStockEntry: (id) => http.delete(`/inventory/entries/${id}`).then((r) => r.data),
  submitStockEntry: (id) => http.post(`/inventory/entries/${id}/submit`).then((r) => r.data),
  cancelStockEntry: (id) => http.post(`/inventory/entries/${id}/cancel`).then((r) => r.data),
  stockLedger: (p) => http.get('/inventory/ledger', { params: p }).then((r) => r.data),
  stockBalances: (p) => http.get('/inventory/balances', { params: p }).then((r) => r.data),
  inventoryLots: (p) => http.get('/inventory/lots', { params: p }).then((r) => r.data),
  stockReconcile: (p) => http.get('/inventory/reconcile', { params: p }).then((r) => r.data),

  // ---- 购销（P3）
  tradeMeta: () => http.get('/trade/meta').then((r) => r.data),
  tradeOrders: (p) => http.get('/trade/orders', { params: p }).then((r) => r.data),
  tradeOrder: (id) => http.get(`/trade/orders/${id}`).then((r) => r.data),
  createTradeOrder: (kind, p) => http.post('/trade/orders', p, { params: { kind } }).then((r) => r.data),
  updateTradeOrder: (id, p) => http.put(`/trade/orders/${id}`, p).then((r) => r.data),
  deleteTradeOrder: (id) => http.delete(`/trade/orders/${id}`).then((r) => r.data),
  submitTradeOrder: (id) => http.post(`/trade/orders/${id}/submit`).then((r) => r.data),
  cancelTradeOrder: (id) => http.post(`/trade/orders/${id}/cancel`).then((r) => r.data),
  pushTradeOrder: (id, p) => http.post(`/trade/orders/${id}/push`, p || {}).then((r) => r.data),
  tradeEntries: (p) => http.get('/trade/entries', { params: p }).then((r) => r.data),
  tradeEntry: (id) => http.get(`/trade/entries/${id}`).then((r) => r.data),
  createTradeEntry: (p) => http.post('/trade/entries', p).then((r) => r.data),
  updateTradeEntry: (id, p) => http.put(`/trade/entries/${id}`, p).then((r) => r.data),
  deleteTradeEntry: (id) => http.delete(`/trade/entries/${id}`).then((r) => r.data),
  submitTradeEntry: (id) => http.post(`/trade/entries/${id}/submit`).then((r) => r.data),
  cancelTradeEntry: (id) => http.post(`/trade/entries/${id}/cancel`).then((r) => r.data),
  tradeEntryInvoice: (id, p) => http.post(`/trade/entries/${id}/invoice`, p || {}).then((r) => r.data),
  tradeEntryReturn: (id, p) => http.post(`/trade/entries/${id}/return`, p || {}).then((r) => r.data),
  tradeInvoices: (p) => http.get('/trade/invoices', { params: p }).then((r) => r.data),
  tradeInvoice: (id) => http.get(`/trade/invoices/${id}`).then((r) => r.data),
  createTradeInvoice: (p) => http.post('/trade/invoices', p).then((r) => r.data),
  updateTradeInvoice: (id, p) => http.put(`/trade/invoices/${id}`, p).then((r) => r.data),
  deleteTradeInvoice: (id) => http.delete(`/trade/invoices/${id}`).then((r) => r.data),
  submitTradeInvoice: (id) => http.post(`/trade/invoices/${id}/submit`).then((r) => r.data),
  cancelTradeInvoice: (id) => http.post(`/trade/invoices/${id}/cancel`).then((r) => r.data),
  tradePayments: (p) => http.get('/trade/payments', { params: p }).then((r) => r.data),
  tradePayment: (id) => http.get(`/trade/payments/${id}`).then((r) => r.data),
  createTradePayment: (p) => http.post('/trade/payments', p).then((r) => r.data),
  updateTradePayment: (id, p) => http.put(`/trade/payments/${id}`, p).then((r) => r.data),
  deleteTradePayment: (id) => http.delete(`/trade/payments/${id}`).then((r) => r.data),
  submitTradePayment: (id) => http.post(`/trade/payments/${id}/submit`).then((r) => r.data),
  cancelTradePayment: (id) => http.post(`/trade/payments/${id}/cancel`).then((r) => r.data),
  tradeReturns: (p) => http.get('/trade/returns', { params: p }).then((r) => r.data),
  tradeReturn: (id) => http.get(`/trade/returns/${id}`).then((r) => r.data),
  createTradeReturn: (p) => http.post('/trade/returns', p).then((r) => r.data),
  updateTradeReturn: (id, p) => http.put(`/trade/returns/${id}`, p).then((r) => r.data),
  deleteTradeReturn: (id) => http.delete(`/trade/returns/${id}`).then((r) => r.data),
  submitTradeReturn: (id) => http.post(`/trade/returns/${id}/submit`).then((r) => r.data),
  cancelTradeReturn: (id) => http.post(`/trade/returns/${id}/cancel`).then((r) => r.data),

  // ---- 红字发票（P5）
  tradeRedInvoices: (p) => http.get('/trade/red-invoices', { params: p }).then((r) => r.data),
  tradeRedInvoice: (id) => http.get(`/trade/red-invoices/${id}`).then((r) => r.data),
  createTradeRedInvoice: (p) => http.post('/trade/red-invoices', p).then((r) => r.data),
  updateTradeRedInvoice: (id, p) => http.put(`/trade/red-invoices/${id}`, p).then((r) => r.data),
  deleteTradeRedInvoice: (id) => http.delete(`/trade/red-invoices/${id}`).then((r) => r.data),
  submitTradeRedInvoice: (id) => http.post(`/trade/red-invoices/${id}/submit`).then((r) => r.data),
  cancelTradeRedInvoice: (id) => http.post(`/trade/red-invoices/${id}/cancel`).then((r) => r.data),
  tradeInvoiceToRed: (id, p) => http.post(`/trade/invoices/${id}/red-invoice`, p || {}).then((r) => r.data),

  // ---- 税务设置（P5）
  taxConfig: () => http.get('/tax/config').then((r) => r.data),
  saveTaxConfig: (p) => http.put('/tax/config', p).then((r) => r.data),
  taxpayerPeriods: () => http.get('/tax/taxpayer-periods').then((r) => r.data),
  createTaxpayerPeriod: (p) => http.post('/tax/taxpayer-periods', p).then((r) => r.data),
  updateTaxpayerPeriod: (id, p) => http.put(`/tax/taxpayer-periods/${id}`, p).then((r) => r.data),
  deleteTaxpayerPeriod: (id) => http.delete(`/tax/taxpayer-periods/${id}`).then((r) => r.data),

  // ---- 生产制造（P4）
  manufacturingMeta: () => http.get('/manufacturing/meta').then((r) => r.data),
  manufacturingBoms: (p) => http.get('/manufacturing/boms', { params: p }).then((r) => r.data),
  manufacturingBom: (id) => http.get(`/manufacturing/boms/${id}`).then((r) => r.data),
  createManufacturingBom: (p) => http.post('/manufacturing/boms', p).then((r) => r.data),
  updateManufacturingBom: (id, p) => http.put(`/manufacturing/boms/${id}`, p).then((r) => r.data),
  deleteManufacturingBom: (id) => http.delete(`/manufacturing/boms/${id}`).then((r) => r.data),
  manufacturingOrders: (p) => http.get('/manufacturing/orders', { params: p }).then((r) => r.data),
  manufacturingOrder: (id) => http.get(`/manufacturing/orders/${id}`).then((r) => r.data),
  createManufacturingOrder: (p) => http.post('/manufacturing/orders', p).then((r) => r.data),
  updateManufacturingOrder: (id, p) => http.put(`/manufacturing/orders/${id}`, p).then((r) => r.data),
  deleteManufacturingOrder: (id) => http.delete(`/manufacturing/orders/${id}`).then((r) => r.data),
  submitManufacturingOrder: (id) => http.post(`/manufacturing/orders/${id}/submit`).then((r) => r.data),
  cancelManufacturingOrder: (id) => http.post(`/manufacturing/orders/${id}/cancel`).then((r) => r.data),
  manufacturingMaterialIssue: (oid, p) => http.post(`/manufacturing/orders/${oid}/material-issue`, p).then((r) => r.data),
  manufacturingFinish: (oid, p) => http.post(`/manufacturing/orders/${oid}/finish`, p).then((r) => r.data),
  manufacturingEntries: (p) => http.get('/manufacturing/entries', { params: p }).then((r) => r.data),
  manufacturingEntry: (id) => http.get(`/manufacturing/entries/${id}`).then((r) => r.data),
  updateManufacturingEntry: (id, p) => http.put(`/manufacturing/entries/${id}`, p).then((r) => r.data),
  deleteManufacturingEntry: (id) => http.delete(`/manufacturing/entries/${id}`).then((r) => r.data),
  submitManufacturingEntry: (id) => http.post(`/manufacturing/entries/${id}/submit`).then((r) => r.data),
  cancelManufacturingEntry: (id) => http.post(`/manufacturing/entries/${id}/cancel`).then((r) => r.data),
  manufacturingCosts: (p) => http.get('/manufacturing/costs', { params: p }).then((r) => r.data),
  createManufacturingCost: (p) => http.post('/manufacturing/costs', p).then((r) => r.data),
  updateManufacturingCost: (id, p) => http.put(`/manufacturing/costs/${id}`, p).then((r) => r.data),
  deleteManufacturingCost: (id) => http.delete(`/manufacturing/costs/${id}`).then((r) => r.data),
  submitManufacturingCost: (id) => http.post(`/manufacturing/costs/${id}/submit`).then((r) => r.data),
  cancelManufacturingCost: (id) => http.post(`/manufacturing/costs/${id}/cancel`).then((r) => r.data),

  // ---- AI 财税
  aiMeta: () => http.get('/ai/meta').then((r) => r.data),
  aiIntakeList: (p) => http.get('/ai/intake', { params: p }).then((r) => r.data),
  aiCreateIntake: (fd) => http.post('/ai/intake', fd).then((r) => r.data),
  aiCreateIntakeText: (p) => http.post('/ai/intake/text', p).then((r) => r.data),
  aiIntakeDetail: (id) => http.get(`/ai/intake/${id}`).then((r) => r.data),
  aiReprocessIntake: (id) => http.post(`/ai/intake/${id}/reprocess`).then((r) => r.data),
  aiImportPreview: (fd) => http.post('/ai/import/preview', fd).then((r) => r.data),
  aiImportCommit: (fd) => http.post('/ai/import/commit', fd).then((r) => r.data),
  aiImportBatches: () => http.get('/ai/import/batches').then((r) => r.data),
  aiInvoices: (p) => http.get('/ai/invoices', { params: p }).then((r) => r.data),
  aiInvoice: (id) => http.get(`/ai/invoices/${id}`).then((r) => r.data),
  aiCreateInvoice: (p) => http.post('/ai/invoices', p).then((r) => r.data),
  aiUpdateInvoice: (id, p) => http.put(`/ai/invoices/${id}`, p).then((r) => r.data),
  aiDeleteInvoice: (id) => http.delete(`/ai/invoices/${id}`).then((r) => r.data),
  aiGenerateInvoiceDraft: (id) => http.post(`/ai/invoices/${id}/generate-draft`).then((r) => r.data),
  aiDrafts: (p) => http.get('/ai/drafts', { params: p }).then((r) => r.data),
  aiDraft: (id) => http.get(`/ai/drafts/${id}`).then((r) => r.data),
  aiGenerateDrafts: (invoiceIds) => http.post('/ai/drafts/generate', { invoice_ids: invoiceIds }).then((r) => r.data),
  aiConfirmDraft: (id, p) => http.post(`/ai/drafts/${id}/confirm`, p || {}).then((r) => r.data),
  aiReconcile: (period) => http.get('/ai/reconcile', { params: { period } }).then((r) => r.data),
  aiRules: () => http.get('/ai/rules').then((r) => r.data),
  aiCreateRule: (p) => http.post('/ai/rules', p).then((r) => r.data),
  aiUpdateRule: (id, p) => http.put(`/ai/rules/${id}`, p).then((r) => r.data),
  aiDeleteRule: (id) => http.delete(`/ai/rules/${id}`).then((r) => r.data),
  aiFeishuStatus: () => http.get('/ai/feishu/status').then((r) => r.data),
  aiFeishuTest: (p) => http.post('/ai/feishu/test', p).then((r) => r.data),
  aiFeishuSave: (p) => http.put('/ai/feishu/config', p).then((r) => r.data),

  // ---- 导出（返回二进制，由页面触发下载）
  exportBalanceSheet: (p) =>
    http.get('/reports/balance-sheet/export', { params: p, responseType: 'blob' }).then((r) => r.data),
  exportProfit: (p) =>
    http.get('/reports/profit/export', { params: p, responseType: 'blob' }).then((r) => r.data),
  exportTrialBalance: (p) =>
    http.get('/reports/trial-balance/export', { params: p, responseType: 'blob' }).then((r) => r.data),
}

/** 触发浏览器下载一个 Blob，文件名由调用方给（后端用 ASCII 名，这里用中文名） */
export function downloadBlob(blob, filename) {
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = filename
  document.body.appendChild(a)
  a.click()
  document.body.removeChild(a)
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

export const fmt = (v) =>
  (Number(v) || 0).toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })

export const fmt0 = (v) => (Number(v) || 0).toLocaleString('zh-CN', { maximumFractionDigits: 0 })

export default http
