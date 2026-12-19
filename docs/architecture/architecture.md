# AccuCount 业财一体化架构设计

> 状态：已确认 · 版本 1.1 · 2026-12-19
> 范围：在现有 AccuCount（FastAPI + SQLAlchemy + SQLite + React/AntD）之上，参考 ERPNext 的业务逻辑范式，分期构建「销售 / 采购 / 库存 / 生产」业务模块，并保留现有中国准则账务与税务引擎。**P1–P5 已实现（截至 v0.6.0）**，P6 为规划项。

## 1. 背景与目标

AccuCount 已完整实现《小企业会计准则》下的凭证、期初余额、账簿报表、往来核销、固定资产、增值税台账、附加税、季度所得税预提与期末结账。本次架构扩展的目标：

1. 业务覆盖**商贸企业 + 制造企业**；
2. 税务覆盖**一般纳税人 + 小规模纳税人**（可按生效期间切换）；
3. 存货计价覆盖**先进先出、移动加权平均、月末一次加权平均、个别计价**（不提供 LIFO，中国准则禁用）；
4. 保留既有的记账方式：审核即入账、整数「分」、期间锁定、期末必做卡片校验、公式驱动报表模板；
5. 不引入 Frappe / ERPNext 运行时，不复制其 GPL 代码，只借鉴其单据链与台账设计思想。

## 2. 需求摘要

### 功能需求

| 域 | 能力 |
|---|---|
| 基础档案 | 存货、仓库（普通仓 / 在制品仓 / 委外仓）、计量单位（首期随存货文本字段）、往来单位（沿用 Partner） |
| 库存 | 期初库存（数量 + 金额）、其他出入库、盘点调整、仓库调拨、库存流水（数量金额式明细账）、结存表、与总账勾稽 |
| 采购 | 采购订单（选填）→ 采购入库（货到票未到挂暂估）→ 采购发票（冲暂估、进项税、应付）→ 付款核销；退货红冲 |
| 销售 | 销售订单（选填）→ 销售发货（动库存）→ 销售发票（收入 + 销项税 + 应收）→ 收款核销；支持「开票即出库」合并模式；退货红冲 |
| 生产 | BOM → 生产工单 → 领料（原料仓→WIP 仓）→ 费用归集（人工/制造费用）→ 完工入库；工单成本卡（直接材料 + 直接人工 + 制造费用）、按计划数量比例结转、在产余额 |
| 税务 | 业务凭证携带 `tax_rate` 与增值税专栏科目，自动进入增值税台账 / 附加税 / 所得税 / 期末卡片；P5 支持纳税人身份生效期间、小规模简易计税与月起征点免征、红字发票自动核销往来 |
| 期末 | 必做卡片：结转未交增值税、计提税金、折旧、往来冲销、结转损益；P1 起增加存货台账与 1403/1405 总账勾稽，P5 增加小规模「结转免征增值税」卡片 |

### 非功能需求

- 单公司、单账套、人民币；一套部署可对应一个账套（多租户靠一租户一实例）。
- 默认 SQLite（WAL），数据库访问通过 SQLAlchemy 保持可迁移 PostgreSQL。
- 所有金额整数「分」；数量以千分位整数（`qty × 1000`）存储；单位成本内部以万分之一元整数存储，避免浮点误差。
- 写操作可审计（AuditLog），权限沿用 `api_access_guard`（viewer 只读）。
- 已结账期间只读；业务单据的取消、红冲必须遵守期间边界。

## 3. 总体架构

```mermaid
graph TD
    UI["React + AntD 前端<br/>（记账 + 库存/购销/生产/税务页面）"] --> API["FastAPI 应用层<br/>routers/"]
    API --> GUARD["api_access_guard<br/>登录 + 角色守卫"]
    GUARD --> CORE["核心域<br/>vouchers · opening · reports · periods<br/>partners · assets · vat · income_tax"]
    GUARD --> INV["库存域 inventory（P1/P2 已实现）<br/>存货 · 仓库 · 库存单据 · 计价引擎"]
    GUARD --> TRADE["商贸域 trade（P3/P5 已实现）<br/>采购链 · 销售链 · 收付款 · 红字发票"]
    GUARD --> MFG["制造域 manufacturing（P4 已实现）<br/>BOM · 工单 · 领料 · 费用归集 · 完工"]
    GUARD --> TAX["税务域 tax（P5 已实现）<br/>纳税人身份期间 · 起征点配置"]
    INV --> SLE[("stock_ledger_entry<br/>只追加库存流水")]
    INV --> GL["凭证引擎<br/>Voucher / VoucherLine"]
    TRADE --> INV
    TRADE --> GL
    MFG --> INV
    MFG --> GL
    TAX --> CORE
    TAX --> GL
    GL --> LEDGER[("总账<br/>科目余额 / 报表 / 增值税台账")]
    CORE --> LEDGER
    API --> DB[("SQLite / 可切 PostgreSQL")]
```

### 分层与模块划分

```
backend/app/
├── api.py                 # 核心接口（凭证、期初、报表、固定资产、增值税、期末）
├── routers/               # 按领域拆分的 APIRouter
│   ├── inventory.py       # 库存域 HTTP 接口（P1/P2）
│   ├── trade.py           # 采购/销售/收付款/红字发票 HTTP 接口（P3/P5）
│   ├── manufacturing.py   # 生产（BOM/工单/领料/费用/完工）HTTP 接口（P4）
│   └── tax.py             # 税务配置与纳税人身份期间 HTTP 接口（P5）
├── models.py              # 核心模型
├── models_inventory.py    # 存货 / 仓库 / 库存单据 / 库存流水（P1/P2）
├── models_trade.py        # 订单 / 发票 / 收付款 / 退货 / 红字发票（P3/P5）
├── models_manufacturing.py# BOM / 工单 / 用料快照 / 费用归集单（P4）
├── models_tax.py          # 纳税人身份期间 / 税务政策配置（P5）
├── inventory.py           # 库存计价引擎（纯业务逻辑，供路由与测试调用）
├── trade.py               # 购销引擎：暂估、发票、核销、退货、单据下推、红字发票
├── manufacturing.py       # 制造引擎：BOM、工单、领料、费用归集、完工结转
├── tax_policy.py          # 纳税人身份期间匹配 / 起征点读取
├── costing.py             # 月末一次加权等期间成本计算（已并入 inventory.py 重放引擎）
├── calc.py / vat.py / asset.py / income_tax.py / partner.py   # 核心引擎
├── export.py / backup.py / auth.py / db.py / migrate.py / seed.py / util.py
frontend/src/
└── pages/                 # 记账核心页 + 库存管理 / 采购管理 / 销售管理 / 生产管理；增值税与期末页支持小规模口径
```

设计原则：**模块化单体**。业务域之间通过函数调用与同一数据库事务协作，不拆微服务；每个域内部保持「路由薄、引擎厚」——HTTP 校验在 router，业务规则与持久化在 `inventory.py` 等引擎模块中。

## 4. 核心领域模型

### 4.1 单据状态机（借鉴 ERPNext docstatus）

```mermaid
stateDiagram-v2
    [*] --> draft: 新建/下推生成
    draft --> submitted: 提交（写库存流水 + 生成凭证草稿）
    draft --> [*]: 删除
    submitted --> cancelled: 取消（追加反向流水 + 作废/删除关联草稿凭证）
    cancelled --> [*]
```

- `draft` 可自由编辑、删除，不影响任何台账。
- `submitted` 触发 `on_submit` 等价逻辑：库存流水只追加、生成关联凭证。若关联凭证已审核/已记账，必须先反审核凭证才允许取消单据。
- `cancelled` 保留痕迹；红字通过追加反向流水实现，不改历史行。
- 「修订」= 复制原单生成新草稿（后续与现有 `copy` 凭证一致）。

### 4.2 三本账的分工

| 台账 | 归属 | 作用 |
|---|---|---|
| 总账 GL（`voucher` / `voucher_line`） | 现有 | 复式记账、报表、增值税台账、期末 |
| 库存流水 SLE（`stock_ledger_entry`） | 新增 | 数量与估值的唯一事实来源，只追加 |
| 往来核销（`settle`） | 现有 | 应收应付 FIFO 核销与账龄；P3 收付款/退货与 P5 红字发票自动生成业务核销单，P5 期末「往来冲销」统一调用 `partner.auto_settle` |

**一切业务最终只通过凭证进入总账**：业务单据 → 库存流水 / 往来 → 系统凭证（`source='stock'` 等 + `source_doc_type/source_doc_id` 回溯）→ 审核入账。

### 4.3 单据链（ERPNext mapper 思想的轻量复刻）

```
采购：采购订单 → 采购入库单 → 采购发票 → 付款单　（P5：采购发票 → 采购红字发票）
销售：销售订单 → 销售发货单 → 销售发票 → 收款单　（P5：销售发票 → 销售红字发票）
制造：BOM → 生产工单 → 领料单（原料仓→WIP仓）→ 费用归集单（人工/制造费用）→ 完工入库单（WIP仓→成品仓）
```

- 下推函数 `make_xxx_from_xxx()` 生成目标草稿并回写源单数量（`qty_received / qty_invoiced / qty_delivered`）。
- 红字发票按原发票明细行下推/新增，只红冲金额不移动库存（此前的阶段只交付到购销主链）。

## 5. 库存计价引擎

### 5.1 库存流水 `stock_ledger_entry`

| 字段 | 类型 | 说明 |
|---|---|---|
| `item_id`, `warehouse_id` | FK | 存货 × 仓库 |
| `vdate`, `period` | Date / YYYY-MM | 业务日期与会计期间 |
| `direction` | in / out | 方向 |
| `purpose` | 字符串 | other_in / other_out / stocktake / transfer / purchase_in / sales_out … |
| `qty` | int（×1000） | 带符号数量（入库为正、出库为负） |
| `unit_cost` | int（×10000 元） | 单位成本（万分之一元） |
| `amount` | int（分） | 带符号金额（入库为正、出库为负） |
| `qty_after`, `amount_after` | int | 该笔之后的结存数量 / 金额 |
| `stock_entry_id`, `line_no` | FK | 来源单据 |
| `is_reversal`, `reverses_id` | bool / FK | 红冲行与其冲销的原行 |
| `created_by`, `created_at` | | 审计 |

### 5.2 四种计价策略

统一接口：对某 `(item, warehouse)` 的流水按 `(vdate, id)` 顺序重放，出库成本由策略计算。

| 方法 | code | 出库成本 | 凭证时点 |
|---|---|---|---|
| 移动加权平均 | `moving_avg` | 结存金额 ÷ 结存数量（结清时吸收尾差） | 实时 |
| 先进先出 | `fifo` | 按入库成本层顺序消耗 | 实时 |
| 个别计价 | `specific` | 指定批次 / 成本层 | 实时 |
| 月末一次加权 | `monthly_avg` | 月末按（期初金额+本期入库金额）÷（期初数量+本期入库数量）统一分配 | 月末成本计算批次 |

- 入库行（含红冲行）金额固定；正常出库行金额、单位成本与结存由重放计算。
- 任何时点结存数量 < 0 即拒绝提交（负库存禁止）。
- **成本冻结**：倒填日期的单据会触发受影响 `(item, warehouse)` 的全量重放；若重算会改变任何已提交单据（非本次新增行）的出库成本，直接拒绝并提示先取消受影响的后续单据（取消操作同样遵守逆序）。已结账期间禁止提交/取消。
- **已取消单据**（`cancelled`）的原始行与红冲行保留用于审计展示（明细账标注「已取消 / 红冲」），但不再参与计价重放、库存数量约束与结存统计（对应 ERPNext `is_cancelled` 行不参与估值）。
- 存货一旦有库存流水，计价方法不可变更；方法只能配置到存货类别默认值或单个存货。
- 尾差处理：当出库数量等于结存数量时，出库成本取全部结存金额，确保结清时金额归零。
- **四种计价方法已在 P2 全部实现**（`backend/app/inventory.py` 按存货跨仓库全局重放）：
  - `fifo`：按 `(item, warehouse)` 维护入库成本层队列，出库从最早层依次扣减；调拨按源仓出库成本在调入仓形成新层。
  - `specific`：库存流水与单据行新增 `lot_code` 批次号字段；个别计价存货出入库/盘点必须填写批次，同一批次多次入库按批次加权；调拨同批次按批次成本结转；提供 `GET /api/inventory/lots` 查询批次结存。
  - `monthly_avg`：按 `(item, warehouse, 期间)` 以「期初 + 本期全部入库」计算期间加权单价，跨仓库调拨按调出仓当期均价结转并迭代收敛；期间内新增入库/取消可重算同期间已出库成本——**关联凭证为草稿时自动同步分录（凭证号不变），凭证已审核/已记账时拒绝并提示先反审核**；已结账期间拒绝重算。调拨不生成凭证。
  - 除 `monthly_avg` 的期间重算外，其余方法继续执行成本冻结（任何改变已提交出库成本的操作均拒绝）。

### 5.3 单据类型与凭证分录

| purpose | 库存流水 | 生成凭证（草稿，会计审核后入账） |
|---|---|---|
| `other_in` 其他入库 | +qty，金额=录入成本 | 借 存货科目（按存货档案）/ 贷 对方科目 |
| `other_out` 其他出库 | −qty，金额=引擎计算成本 | 借 对方科目 / 贷 存货科目 |
| `stocktake` 盘点调整 | 差异>0 入库（按当前结存均价或录入成本）；<0 出库按引擎成本 | 盘盈：借 存货 / 贷 对方科目；盘亏：借 对方科目 / 贷 存货 |
| `transfer` 仓库调拨 | 源仓−qty、目标仓+qty，成本一致 | 不生成凭证（内部移动） |
| `purchase_in` 采购入库 | +qty，金额=不含税金额（一般纳税人）或价税合计（小规模） | 借 存货科目 / 贷 2202 应付账款（供应商辅助核算，暂估） |
| `sales_out` 销售发货 | −qty，成本由计价引擎按存货计价方法计算 | 借 5401 主营业务成本 / 贷 存货科目（发货即结转成本） |
| `purchase_return` 采购退货 | −qty，成本由计价引擎计算 | 借 2202 应付账款 / 贷 存货科目（补充凭证处理进项税转出与价差） |
| `sales_return` 销售退货 | +qty，按原发货成本回库 | 借 存货科目 / 贷 5401 主营业务成本（并红冲收入与销项税） |
| `material_issue` 生产领料 | 原料仓 −qty、WIP 仓 +qty（成本随原料出库成本） | 借 `4001.01 生产成本-基本生产成本` / 贷 原材料存货科目 |
| `finished_in` 完工入库 | WIP 仓按比例 −原料 qty、成品仓 +成品 qty（金额=本次结转成本） | 借 库存商品（成品存货科目）/ 贷 `4001.01 生产成本-基本生产成本` |

- 购销四类库存单据（`purchase_in` / `sales_out` / `purchase_return` / `sales_return`）只能由购销引擎内部创建；制造两类（`material_issue` / `finished_in`）只能由制造引擎内部创建；库存接口直接新建/修改/提交/取消会被拒绝。
- 采购发票（一般纳税人）：借 2202（冲暂估）、借 1404 材料成本差异（票面不含税净额 − 暂估成本，可正可负）、借 2221.01.01 进项税额（按税率分行并带 `tax_rate`）、贷 2202（供应商辅助核算，价税合计）。
- 采购发票（小规模纳税人）：不单独确认进项税；按价税合计冲暂估，借 2202（暂估成本）、借/贷 1404（价税合计 − 暂估成本）、贷 2202（价税合计）。采购入库成本本身即按价税合计入账。
- 销售发票：借 1122 应收账款（客户辅助核算，价税合计）、贷 主营业务收入（按存货收入科目分组）、贷 2221.01.02 销项税额（一般纳税人，按税率分组）或 2221.18 简易计税（小规模，按征收率分组）。
- 价差统一计入 `1404 材料成本差异`（不直接改存货科目），保证库存流水金额与总账存货科目可勾稽。
- 采购退货补充凭证：借 2202（价税合计 − 出库成本）、贷 2221.01.03 进项税额转出（一般纳税人，按税率）/ 小规模不记税、借/贷 1404（不含税价 − 出库成本）。销售退货：先按原发货成本回库（借存货/贷 5401），再红冲收入、销项税（或简易计税）与应收账款。
- 收付款单：付款 借 2202（供应商辅助核算）/ 贷 结算科目；收款 借 结算科目 / 贷 1122（客户辅助核算）。关联发票时按发票未结金额校验，不允许超额；发票输出 `paid_amount / unpaid_amount / payment_status`。
- 合并开票（票货同行）：新建发票时选仓库不选来源单（`auto_entry=True`），提交时自动创建并提交对应入库/发货库存单，回填 `ref_entry_id` 与 `source_line_id` 后再生成发票凭证；取消发票时同时校验并作废自动生成的库存单与流水。
- 取消/反审核保护：已提交单据取消前校验发票/退货引用；关联凭证已审核/已记账时须先反审核凭证。

## 6. 凭证集成与期末守卫

- 凭证新增字段：`source_doc_type`、`source_doc_id`（加 `source='stock'` 等），实现「一张单据 ↔ 一套凭证」的可追溯与防重复。
- 库存单据提交 → 生成**草稿**凭证（保留制单/审核分离）；取消单据时：草稿凭证自动置为作废；已审核/已记账凭证须先反审核才能取消单据。
- 期末新增必做校验：
  1. 销售成本在发货（`sales_out` 库存单）提交时即结转：借 5401 主营业务成本 / 贷 存货科目，不另设期末结转卡片；
  2. **存货台账 ↔ 总账勾稽**：按存货的库存科目汇总流水期末金额，与 `calc.Book` 的总账期末余额比对，差异未清禁止结账。已接入 `closing-summary`（`inventory_reconciliation`）与 `close_period` 硬校验，期末处理页同步展示差异提示并禁用结账按钮；在制品仓（`kind='wip'`）流水不纳入存货科目勾稽（其原料价值已计入 `4001.01` 生产成本）。
  3. **小规模免征增值税卡片（P5）**：`closing-summary` 对 `vat_exempt` 输出当前期免征额与可生成状态；生成凭证 借 `2221.18 简易计税` / 贷 `5301 营业外收入`，生成后卡片转「待审核」；`close_period` 对「本期存在小规模免征额但未生成结转免征凭证」直接拦截。
  4. 制造工单在 `in_progress` 且有未取消的下游领料/费用/完工单据时不可取消；工单有下游单据时不可删除；`completed` 工单需先取消完工入库（若关联凭证已审核须先反审核）后才回退为「生产中」。
- 已结账期间的库存单据、制造单据、收付款与红字发票不可提交/取消/修改；业务单据关联凭证已审核/已记账时须先反审核凭证。

## 7. 税务参数化与 P5 税务融合（已实现）

- **纳税人身份**：`company.taxpayer_type` 为默认身份；`taxpayer_period` 按生效期间记录身份变更（`effective_from ~ effective_to`，止期为空=长期，期间不得重叠，无记录回退默认身份）。`tax_policy.effective_taxpayer_type(date)` 按业务日期匹配每张单据；`vat.book(period)` 按**期末日期**判断该期身份（期间内切换按期末身份整期适用，简化口径）。
- **一般纳税人**：采购专票进项税单独确认（进 `2221.01.01`），存货成本按不含税价；销售按税率分档确认销项税（`2221.01.02`）；凭证行保留 `tax_rate`（万分比），`vat.py` 自动汇总。
- **小规模纳税人**：进项税不可抵扣，采购成本按价税合计入账；销售按征收率计算应交增值税，记入 `2221.18 简易计税`（按税率分行并带 `tax_rate`）。
- **小规模增值税台账与申报（`vat.py`）**：按 `2221.18` 贷方减借方（红字/退货红冲）分档汇总简易计税，`销售额 = 税额 × 10000 ÷ 税率` 倒推；不统计进项、进项转出与留抵。`tax_config.small_scale_monthly_threshold`（分，默认 100,000 元）为月起征点配置。
- **起征点免征**：月销售额（不含税）≤ 起征点且应纳税额 > 0 时 `exempt_amount = 应纳税额`、`payable = 0`，返回 `taxpayer_type / threshold / exempt_amount / is_exempt`；申报底稿输出 `small_scale` 摘要块，年度表新增「纳税人身份」「免征增值税」列。
- **期末处理**：小规模「结转免征增值税」卡片 → `POST /api/periods/{code}/exempt-vat` 生成凭证 借 `2221.18` / 贷 `5301 营业外收入`（`source_doc_type='vat_exempt'`）；汇总 `2221.18` 时排除 `vat_exempt`、`vat_transfer` 来源避免重复扣减；小规模「结转未交增值税」同样走 `2221.18`，已缴税款仍通过 `2221.01.04 已交税金` 记录。
- **红字发票**（`trade_red_invoice` / `trade_red_invoice_line`）：仅对已提交原发票、同往来单位、同类型；按原发票行红冲不含税金额（不超过原行剩余可红冲金额），税额按原行税率计算；**只红冲金额、不移动库存**。凭证：
  - 采购红字：借 `2202 应付账款`（价税合计，供应商辅助）/ 贷 `1404 材料成本差异`；一般纳税人另贷 `2221.01.03 进项税额转出`（按税率），小规模按价税合计冲减成本；
  - 销售红字：借 `1122 应收账款`（价税合计，客户辅助）/ 贷 主营业务收入（按存货收入科目）+ 借 `2221.01.02 销项税额` 或 `2221.18 简易计税`（按原发票是否用过 2221.18 判断，按税率）。
  - 提交后生成草稿凭证并**自动把红字凭证往来行与原发票挂账行核销**（非 FIFO 的 `Settle` 核销单，已核销不重复、超额不核销）；原发票存在未取消红字时禁止取消原发票。
- **往来核销统一**：`partner.auto_settle`（期末「往来冲销」卡片）与购销收付款、红字发票生成的 `Settle` 共用同一套核销表；业务绑定核销 `is_auto=False`，期末 FIFO 只处理尚未核销挂账。
- **已知限制**：红字不改变原发票 `paid_amount / unpaid_amount / payment_status`（退款/补款另录收付款或调整收付款）；身份期间中途切换按期末日期整期适用；附加税、六税两费减半、小型微利企业所得税预提及折旧卡片继续复用现有引擎。

## 8. 制造轻量成本模型（P4 已实现）

- `bom` / `bom_item`：成品配方（产出基准数量 `qty`、版本、启用）与原料标准用量、损耗率（万分比）。
- `work_order`：成品、计划数量、BOM、原料仓/在制品仓/成品仓、状态（`draft / in_progress / completed / cancelled`）；新建时按 BOM 折算并保存用料快照 `work_order_material`（含损耗），下达后 BOM 变更不影响已下达工单。
- **生产领料**（`stock_entry`，`purpose=material_issue`）：原料仓 → 在制品仓；借 `4001.01 生产成本-基本生产成本` / 贷 原料存货科目，成本由库存计价引擎按存货计价方法计算。
- **费用归集**（`mfg_cost_entry`，`cost_type = labor | overhead`）：直接人工 借 `4001.01` / 贷 对方科目（默认 `2211.01 应付职工薪酬`）；制造费用先借 `4101.06 制造费用-其他` / 贷 对方科目（默认 `1002.01 银行存款`），同一凭证内再借 `4001.01` / 贷 `4101.06`。费用归集单同样走草稿 → 提交 → 凭证审核。
- **完工入库**（`stock_entry`，`purpose=finished_in`，由工单直接创建并提交）：成品入成品仓，金额 = 本次结转成本；同时在在制品仓按完工数量占剩余计划数量比例耗用已领原料（最后一次全部耗用；个别计价原料按批次比例耗用，成品必须录批次）。凭证 借 `1405 库存商品` / 贷 `4001.01 生产成本-基本生产成本`（金额 = 本次结转成本）。
- **结转成本**：`工单累计成本 = 材料实际成本 + 人工 + 制造费用`；本次结转 = `(累计成本 − 已转出成本) × 完工数量 ÷ 剩余计划数量`，最后一次完工取全部剩余成本（尾差归最后一批）。完工数量达到计划数量后工单自动置 `completed`。
- **成本卡**（工单详情输出）：累计成本、已转出、在产余额、材料/人工/制造费用构成、完工进度、用料对比（应领/已领/差异/已领成本）。
- **简化分配**：不做约当产量法，按工单归集全部成本并按剩余计划数量比例结转，未完工部分留 `4001.01` 余额；在制品仓仅作数量金额台账，不纳入存货科目勾稽。
- **已知边界**：月末一次加权下同期间后续采购重算已领原料成本时，已提交完工入库成本不自动追溯重算；委外加工留待 P6。

## 9. 数据模型（P1–P5 已落地）

```mermaid
erDiagram
    ACCOUNT ||--o{ ITEM : "inventory_account_id"
    ITEM ||--o{ STOCK_ENTRY_LINE : ""
    WAREHOUSE ||--o{ STOCK_ENTRY_LINE : ""
    STOCK_ENTRY ||--|{ STOCK_ENTRY_LINE : contains
    STOCK_ENTRY ||--o{ STOCK_LEDGER_ENTRY : writes
    ITEM ||--o{ STOCK_LEDGER_ENTRY : ""
    WAREHOUSE ||--o{ STOCK_LEDGER_ENTRY : ""
    STOCK_ENTRY ||--o| VOUCHER : "voucher_id (草稿凭证)"
    ACCOUNT ||--o{ STOCK_ENTRY : "offset_account_id"
    ITEM ||--o{ BOM : "成品"
    BOM ||--|{ BOM_ITEM : "原料用量"
    BOM ||--o{ WORK_ORDER : ""
    WORK_ORDER ||--|{ WORK_ORDER_MATERIAL : "用料快照"
    WORK_ORDER ||--o{ MFG_COST_ENTRY : "人工/制造费用"
    WORK_ORDER ||--o{ STOCK_ENTRY : "领料/完工"
    TRADE_INVOICE ||--o{ TRADE_RED_INVOICE : "红字"
    TRADE_RED_INVOICE ||--|{ TRADE_RED_INVOICE_LINE : ""
    TAXPAYER_PERIOD ||--o{ VOUCHER : "按日期决定计税身份"
```

| 表 | 关键字段 |
|---|---|
| `item` | code, name, spec, category(raw/goods/packaging/consumable/other), uom, tax_rate, valuation_method, inventory_account_id, income_account_id, cost_account_id, enabled, remark |
| `warehouse` | code, name, kind(normal/wip/consignment), enabled, remark |
| `stock_entry` | doc_no, purpose, vdate, period, from_warehouse_id, to_warehouse_id, offset_account_id, status(draft/submitted/cancelled), voucher_id, note, maker, submitted_at, cancelled_at；P3 增 partner_id/source_doc_type/source_doc_id |
| `stock_entry_line` | entry_id, line_no, item_id, qty(×1000，盘点可带符号), amount(分，入库/盘盈成本，可空), note；P2/P3 增 lot_code/unit_price/tax_rate/source_line_id |
| `stock_ledger_entry` | item_id, warehouse_id, vdate, period, direction, purpose, qty, unit_cost, amount, qty_after, amount_after, stock_entry_id, line_no, lot_code, is_reversal, reverses_id |
| `voucher`（改） | 新增 `source_doc_type`, `source_doc_id` |
| `company`（改） | 新增 `taxpayer_type` |
| `bom` / `bom_item`（P4） | bom: doc_no, item_id, qty(×1000 产出基准), version, enabled, note, maker；bom_item: bom_id, line_no, item_id, qty(×1000), loss_rate(万分比), note |
| `work_order` / `work_order_material`（P4） | work_order: doc_no, item_id, bom_id, qty(×1000), vdate, period, material/wip/finished_warehouse_id, status(draft/in_progress/completed/cancelled), started_at/completed_at/cancelled_at；work_order_material: work_order_id, line_no, item_id, required_qty(×1000 含损耗) |
| `mfg_cost_entry`（P4） | doc_no, work_order_id, vdate, period, cost_type(labor/overhead), amount(分), credit_account_id, status, voucher_id, note |
| `taxpayer_period`（P5） | taxpayer_type(general/small_scale), effective_from, effective_to(可空=长期), note, created_by；期间不得重叠 |
| `tax_config`（P5） | 单行表：small_scale_monthly_threshold(分，默认 10,000,000) |
| `trade_red_invoice` / `trade_red_invoice_line`（P5） | red: doc_no, kind(purchase/sales), original_invoice_id, partner_id, vdate, period, status(draft/submitted/cancelled), voucher_id, note；line: red_invoice_id, source_line_id, item_id, qty, amount(不含税红冲额), tax_rate, tax_amount, gross_amount |

## 10. API（P1–P5）

统一前缀 `/api`，共用 `api_access_guard`（未登录 401，只读账号写操作 403）。各域路由：

- **库存 `/api/inventory`**：`GET /meta`；`GET/POST /items`、`PUT /items/{id}`；`GET/POST /warehouses`、`PUT /warehouses/{id}`；`GET/POST /entries`、`GET/PUT/DELETE /entries/{id}`、`POST /entries/{id}/submit`、`POST /entries/{id}/cancel`；`GET /ledger`、`GET /balances`、`GET /reconcile`、`GET /lots`。
- **购销 `/api/trade`**：`meta`；`orders`、`entries`、`invoices`、`payments`、`returns` 各单据的列表/详情/新增/修改/删除/提交/取消/下推；`red-invoices`（红字发票）列表/新增/修改/删除/提交/取消，`POST /invoices/{iid}/red-invoice` 按原发票下推；收付款与发票未结金额联动。
- **制造 `/api/manufacturing`**：`GET /meta`（存货、普通仓/WIP 仓、科目、默认贷方科目）；`boms` CRUD；`orders` 列表/详情/CRUD、`POST /orders/{oid}/submit`（下达）、`/cancel`、`/material-issue`（创建领料草稿）、`/finish`（创建并提交完工入库）；`entries` 列表/详情/修改/删除/提交/取消（领料与完工入库单）；`costs` 列表/CRUD/提交/取消（费用归集单）。
- **税务 `/api/tax`**：`GET/PUT /config`（月起征点，分/元转换由路由处理）；`GET/POST /taxpayer-periods`、`PUT/DELETE /taxpayer-periods/{pid}`。
- **期末 `/api/periods`**：`GET /{code}/closing-summary` 含 `vat_exempt` 等卡片；`POST /{code}/exempt-vat` 生成结转免征增值税凭证；既有 `transfer-vat`、`surtax`、`depreciation`、`settle`、`carryover` 等。
- **核心 `/api`**：凭证、期初、账簿报表、往来、固定资产、增值税台账/申报底稿/年度表等既有接口不变。

## 11. 非功能、安全与演进

- **安全**：修复静态文件路由路径穿越（`main.py` 统一 resolve 并校验目录边界）；默认口令强制改密、登录限流在后续迭代跟进；租户隔离沿用现有权限体系。
- **性能**：业务量增长后，把 `calc.py` 的全表聚合改为余额快照；SLE 增加 `(item_id, warehouse_id, vdate)` 复合索引；必要时应 SQLAlchemy 可移植类型迁移 PostgreSQL（备份模块需同步支持）。
- **兼容**：新增列通过 `migrate.ADD_COLUMNS` 幂等升级，新表通过 `Base.metadata.create_all` 自动创建；旧账套开箱可用。

## 12. 实施路线与当前状态

| 阶段 | 内容 | 状态 |
|---|---|---|
| P0 | 修路径穿越、依赖与测试环境 | 已完成（路径穿越已修，`httpx` 加入依赖） |
| P1 | 库存底座：档案、库存单据（其他出入库/盘点/调拨）、移动加权引擎、明细账、结存、勾稽、凭证联动、前端「库存管理」页面、勾稽接入期末结账校验 | **已完成**（后端 `test_inventory.py` 23 项检查通过；前端 `Inventory.jsx` + 5 个子页签已构建通过） |
| P2 | FIFO / 个别计价（批次）/ 月末一次加权（期间内重算 + 草稿凭证自动同步） | **已完成**（`test_valuation_methods.py` 19 项检查通过；库存单表单支持批次号列、明细账展示批次与计价方法；版本 0.4.0） |
| P3 | 采购链（订单→入库→发票→付款，含暂估）与销售链（订单→发货→发票→收款，含退货） | **已完成**（`test_trade.py` 26 项检查通过；后端模型/引擎/路由与库存引擎集成完成；前端「采购管理」「销售管理」两页已构建并通过无头浏览器冒烟验证；版本 0.5.0） |
| P4 | 制造链：BOM → 工单 → 领料 → 费用归集 → 完工入库 → 成本卡 | **已完成**（`test_manufacturing.py` 20 项检查通过；前端「生产管理」页含工单/领料/费用/完工全流程与成本卡；无头浏览器实测通过；版本 0.6.0） |
| P5 | 税务融合：纳税人身份生效期间、小规模简易计税/起征点免征、红字发票、往来核销统一、期末免征卡片 | **已完成**（`test_tax_integration.py` 25 项检查通过；前端增值税页小规模口径 + 纳税人设置、购销红字发票页签、期末 `vat_exempt` 卡片；无头浏览器实测通过；版本 0.6.0） |
| P6 | 委外、多计量单位、批次保质期、数电票 | 规划 |

### P3 实际实现口径备忘（与早期规划的差异）

- **发货即结转成本**：`sales_out` 提交即生成「借 5401 主营业务成本 / 贷 存货」库存凭证，不再等待期末结转卡片；原 P3 规划中的「结转销售成本」期末卡片取消。
- **价差科目**：采购发票/采购退货的价差统一走 `1404 材料成本差异`，不直接调整存货科目，保证库存台账与总账存货科目勾稽通过。
- **小规模纳税人**：采购成本与暂估均按价税合计；销售税记入 `2221.18 简易计税` 而非 `2221.01.02`。
- **收付款核销**：支付/收款按发票维度统计已结/未结金额（`paid_amount / unpaid_amount / payment_status`），非发票指定时按往来单位挂账；暂不生成往来核销单（与旧 `partner.settle` 并存，P5 统一）。
- **前端**：`frontend/src/pages/Trade.jsx` 以 `kind=purchase|sales` 复用五个页签（订单 / 入库或发货 / 发票 / 付款或收款 / 退货），支持来源单下推、合并开票、发票一键去收付款、退货数量扣减与批次号录入。
- **已知遗留（P5 已解决）**：`vat.py` 已适配小规模 `2221.18` 简易计税的申报汇总（见 §7）；期末「往来冲销」统一调用 `partner.auto_settle`，与购销收付款/红字发票生成的业务核销共用同一套 `settle` 核销表。

### P4/P5 实际实现口径备忘

- **制造凭证**：领料 借 `4001.01` / 贷 原材料存货科目；费用归集人工 借 `4001.01` / 贷 对方科目、制造费用 借 `4101.06` → 贷 对方科目 且同凭证 借 `4001.01` / 贷 `4101.06`；完工入库 借 `1405 库存商品` / 贷 `4001.01`；全部生成草稿凭证，审核后入账（详见 ADR-006）。
- **制造单据入口**：领料/完工库存单只能由 `/api/manufacturing` 的工单动作生成（`material_issue` 可草稿编辑后提交；完工入库创建即提交）；库存接口直接新建会被拒绝。
- **在制品仓**：`warehouse.kind='wip'`，领料时原料数量与成本转入 WIP 仓台账；完工入库按剩余计划数量比例耗用 WIP 原料（最后一次全部耗用）；WIP 仓不纳入存货科目勾稽。
- **工单状态**：`draft` → `in_progress`（下达）→ `completed`（完工数量达到计划数量自动置位）/ `cancelled`；已完工工单取消需先取消相关完工入库单，关联凭证已审核须先反审核。
- **小规模增值税**：`vat.book(period)` 按期末日期匹配身份；`small_scale` 时只汇总 `2221.18` 分档简易计税并倒推销售额，不统计进项；未超月起征点则 `exempt_amount=应纳税额`、`payable=0`。申报底稿新增 `small_scale` 摘要块；年度表新增「纳税人身份」「免征增值税」列。
- **期末免征卡片**：`closing-summary` 的 `vat_exempt` 卡片（金额=`exempt_amount` 或已生成凭证金额）；`POST /api/periods/{code}/exempt-vat` 生成 借 `2221.18` / 贷 `5301 营业外收入`；未生成时 `close_period` 拦截。`transfer-vat` 在小规模期间同样走 `2221.18`。
- **红字发票**：只红冲金额不移动库存；可全额或部分红冲（按原行剩余可红冲金额控制），提交后生成草稿凭证并自动生成非 FIFO 的往来核销单；不修改原发票 `payment_status/unpaid_amount`（已知限制）。
- **前端**：新增 `pages/Manufacturing.jsx`（5 步流程条 + 工单/BOM/领料/完工/费用 5 页签 + 工单详情成本卡）、`components/manufacturing/*`、`components/TaxPolicyPanel.jsx`、`components/trade/TradeRedInvoices.jsx`；`pages/Vat.jsx` 按纳税人身份切换小规模口径与纳税人设置页签；`pages/Periods.jsx` 支持 `vat_exempt` 卡片；`Trade.jsx` 新增红字发票页签与发票行「红字」下推入口。

## 13. 风险与对策

| 风险 | 对策 |
|---|---|
| 存货成本算错传导至报表与税 | 引擎独立、黄金用例覆盖尾差/重算/取消；结账前台账与总账勾稽硬校验 |
| 范围蔓延（对标 ERPNext 539 DocType） | 只做中国小微高频 80%：四类库存单据 + 采购/销售/生产主干 |
| 倒填日期引发成本重算 | 重放式引擎；已结账期间改动直接拒绝 |
| 纳税人身份与税率政策变化 | 参数化配置，税率/征收率/减半比例存配置不硬编码 |
| 双总账/重复入账 | 业务只通过库存流水与系统凭证入账，一张单据一套凭证，来源字段可回溯 |

## 14. ADR 索引

- [ADR-001 模块化单体：保留 FastAPI 技术栈](adr/ADR-001-modular-monolith.md)
- [ADR-002 单据三态与凭证审核入账](adr/ADR-002-document-state-and-voucher.md)
- [ADR-003 只追加库存流水与重放式计价引擎](adr/ADR-003-append-only-ledger-valuation.md)
- [ADR-004 纳税人身份参数化与价税分离](adr/ADR-004-taxpayer-and-tax-separation.md)
- [ADR-005 制造轻量成本归集](adr/ADR-005-lightweight-manufacturing-costing.md)
- [ADR-006 制造链落地：工单成本归集、按计划数量结转与完工入库耗用](adr/ADR-006-manufacturing-cost-flow.md)
- [ADR-007 税务融合与往来核销统一：身份期间、小规模简易计税、红字发票](adr/ADR-007-tax-integration-and-settlement.md)