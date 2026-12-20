# AccuCount 隐式不变量清单（Implicit Invariants）

> 对应本轮任务：找出所有隐藏的底线规矩，能严格证明的给出证明依据，不能证明的给出反例或明确标注“未证伪”。
>
> 说明：软件不变量并没有形式化模型（TLA+/Coq/Alloy）。本文把“严格证明”限定为两种可核查的依据：
> 1. **代码级全称断言 + 有界属性测试**：对输入域做 Hypothesis 随机/边界覆盖（见 `backend/test_properties.py`，27 项），属于证伪测试，不是数学意义上的完备证明；
> 2. **反例记录**：随机测试或人工审计找到反例 → 修复 → 固化为回归属性。
> 其余“未被证伪”的条目明确标注为“测试覆盖 / 未形式化”，避免把测试通过误称为证明。

## 一、核心不变量清单

| # | 不变量 | 位置 | 现状 | 依据 / 反例 |
|---|--------|------|------|-------------|
| I1 | 每张已保存凭证借贷合计相等，且每行金额为非负整数分、单边有值 | `calc.validate_voucher_lines`、`api._apply_lines` | 已修复反例；属性测试 | 原实现先判断合计平衡后才逐行校验且不拒负数，`[-100借, -100贷]` 可通过。现逐行先校验再平衡；`test_balanced_voucher_lines_accepted`、`test_negative_voucher_amounts_rejected`、`test_zero_and_missing_fields_rejected` |
| I2 | 净资产恒等式：`资产 - 负债 - 权益 == 未结转损益净额`（`balance_sheet.diff == unclosed_profit`） | `calc.balance_sheet`、`seed.BALANCE_SHEET`、`seed.TEMPLATE_REV` | 已修复反例；属性测试 | 原模板 A9「存货」漏掉成本类科目 4101/4301/4401/4403，这些科目有余额时资产负债表不平。已补入并升 `TEMPLATE_REV=7→8`；`test_templates_cover_every_account_once`、`test_balance_sheet_cost_account_counterexample_regression`、`test_random_vouchers_accounting_invariants` |
| I3 | 损益结转凭证单边非负；结转前后利润表净利润不变；结转后资产负债表平衡 | `calc.build_carryover` | 已修复反例；属性测试 | 红字收入/费用导致损益科目余额为负时，旧实现写出负金额分录行。现按自然净额正负翻到对侧正数；`test_carryover_negative_pl_balance_regression`、随机构造凭证的结转测试 |
| I4 | 期初余额凭证单边非负；负数余额翻到对侧；`OpeningLine.opening_balance` 仍保留带符号口径 | `api.confirm_opening` | 已修复反例；脚本测试 | 旧实现按余额正负直接生成借/贷，负数余额会产生负金额行，被 I1 拒绝（`test_opening_balance.py` 曾报「第 3 行金额不能为负数」）。现翻对侧正数 |
| I5 | AI 红字草稿展示层可保留负数，但确认生成的正式凭证行必须满足 I1（单边正数） | `ai_service._normalize_signed_payload` | 已修复反例；属性测试 | I1 收紧后 `test_ai_framework.py` 红字草稿校验失败。现草稿列表保留负数展示，校验/确认时归一化为借方正数或贷方正数；`test_ai_red_draft_normalized_to_positive_voucher_lines` |
| I6 | 金额转换 `to_cents` 只接受有限、非 bool、范围内数值；越界/NaN/Infinity 统一 `ValueError`（HTTP 400） | `util.to_cents`、`api._apply_lines`、`trade._parse_price` | 已修复反例；属性测试 | 原实现 `Decimal('Infinity').quantize` 会抛 `InvalidOperation` 冒泡 500；无上限值导致 SQLite 整数溢出。增加 `MAX_SAFE_CENTS`，捕获异常并转 400；`test_to_cents_roundtrip_and_format`、`test_to_cents_half_up_rounding`、`test_to_cents_rejects_invalid_values` |
| I7 | 数量（千分位）与单位成本（万分位）转换对极端输入只抛领域异常 `InventoryError`，不抛原始 Decimal 异常；成本舍入采用整数 half-up 且不超 SQLite 整数上限 | `inventory.to_qty_milli`、`inventory.unit_cost_from_amount` | 已修复反例；属性测试 | `"1e100"`/`"1e999999"` 会抛 `decimal.InvalidOperation`/`Overflow`，路由层 500；超大金额乘以数量时 Decimal 精度上下文抛错。改为阈值预判 + 整数运算；`test_to_qty_milli_extreme_inputs_never_raw_exception`、`test_unit_cost_overflow_raises_inventory_error` 等 |
| I8 | 往来单位编码去掉首尾空格后按 Unicode `casefold` 大小写不敏感唯一（跨客户/供应商） | `api._partner_code_owner`、`update_partner`、`_validate_partner_duplicates` | 已修复反例；属性测试 | 原实现依赖 SQLite `lower(trim(code))` 只折叠 ASCII，`Ä001`/`ä001` 可绕过。现纯 ASCII 走索引查询，含非 ASCII 字母时全表 Python `casefold`；`test_partner_code_case_insensitive_regression`、`test_partner_code_owner_matches_casefold_oracle`、`test_partner_duplicate_validation_and_generation` |
| I9 | 附加税税率参数被限制在 `[0, 10000]`（万分比），各税种 `0 <= reduction <= gross <= ...`、`net = gross - reduction` | `vat.calculate_surtax`、`vat._ratio_amount` | 已修复边界；属性测试 | 原 `calculate_surtax` 只做 `max(...,0)` 下限，纯函数层可传 >10000；API 层原本已校验但纯函数可绕过。现上下限 clamp；`test_calculate_surtax_invariants`、`test_ratio_amount_half_up_and_nonnegative` |
| I10 | 应交增值税累计净额 = 2221.01 下（除 2221.01.05/06 转出未交/多交）已入账凭证的贷方累计 - 借方累计；`_cum_net_pair` 一次扫描结果与逐期累计一致 | `vat._cum_net_pair`、`vat.book` | 已增加属性测试 | 性能优化引入合并查询，`test_vat_cum_net_pair_matches_naive_oracle` 用随机凭证、草稿/作废状态、排除科目与朴素全量口径比对 |
| I11 | 模块停用后对应后端路由返回模块不可用；前端路由守卫隐藏入口 | `modules.py`、`api.py` 拦截、`App.jsx` | 测试覆盖（未形式化） | `test_modules.py`；未对所有路由做穷举属性测试 |
| I12 | 已结账期间只读、已审核/已入账凭证才计入总账；凭证状态机（草稿→审核→入账，作废） | `calc.Book`、`api` 各凭证接口 | 测试覆盖（未形式化） | `test_period_closing.py`、`test_audit_close.py`、`test_voucher_ops.py`、`test_period_rules.py`（依赖 2026-11 已结账且存在凭证的账套前置条件） |
| I13 | 库存禁止负库存；存货台账（SLE）只追加；四种计价方法（FIFO/月末加权/移动加权/个别计价）成本流转 | `inventory.py`、`manufacturing.py` | 测试覆盖（未形式化） | `test_inventory.py`、`test_valuation_methods.py`、`test_manufacturing.py`；本轮未将其纳入属性测试 |
| I14 | 业务单据与凭证一一对应、防重复生成 | `trade.py`、`inventory.py`、`manufacturing.py` | 测试覆盖（未形式化） | 各模块集成测试；未建立全单据类型的通用属性测试 |
| I15 | 同方法路由中，静态路径不得被更早声明的 `{param}` 动态路由正则遮挡 | `api.router` 路由注册顺序 | 已修复反例；属性测试 | `DELETE /partners/settle` 曾被 `DELETE /partners/{pid}` 抢先匹配，导致 422（前端提示整数解析失败）；已调整顺序并加 `test_no_route_shadowed_by_dynamic_segment` |

## 二、发现并修复的反例记录

| 反例 | 发现方式 | 根因 | 修复 | 固化测试 |
|------|----------|------|------|----------|
| 资产负债表漏列 4101/4301/4401/4403 导致不平 | 随机凭证属性测试（500 次中 84 次失败） | 模板 A9 只列 1xxx/4001，漏成本类 | 模板补科目 + `TEMPLATE_REV` 升级，启动自动覆盖旧模板 | `test_balance_sheet_cost_account_counterexample_regression` |
| 负金额凭证 `[-100 借, -100 贷]` 通过校验 | 属性测试随机/边界 | 逐行校验在借贷平衡之后且不拒绝负数 | 逐行先行校验非负、单边有值、科目存在，再校验平衡 | `test_negative_voucher_amounts_rejected` |
| 红字损益结转生成负金额行 | 随机凭证生成结转凭证 | 按余额原方向直接写金额 | 按自然净额正负翻到对侧正数，保持结转总额 | `test_carryover_negative_pl_balance_regression` |
| 期初负余额生成负金额凭证被拒 400 | 既有 `test_opening_balance.py` 回归 | `confirm_opening` 直接按带符号余额写借贷 | 单边正数、负数翻对侧 | `test_opening_balance.py` |
| AI 红字草稿确认时被负数校验拦截 | 既有 `test_ai_framework.py` 回归 | 草稿按负数列示，正式凭证要求非负 | `_normalize_signed_payload` 仅在校验/确认时归一化 | `test_ai_red_draft_normalized_to_positive_voucher_lines` |
| `to_cents("Infinity")` 等抛 `InvalidOperation` 冒泡 500 | 属性测试边界 | 无上限、未统一捕获 | `MAX_SAFE_CENTS` 与统一 `ValueError`，API 转 400 | `test_to_cents_rejects_invalid_values` |
| `to_qty_milli("1e100")` 抛原始 Decimal 异常 | 属性测试边界 | 先 quantize 才检查异常类型 | 先判有限与阈值，再量化并捕获 `DecimalException` | `test_to_qty_milli_extreme_inputs_never_raw_exception` |
| `unit_cost_from_amount` 超大值受 Decimal 精度上下文影响 | 属性测试边界 | Decimal 精度 28 位限制 | 纯整数 half-up 运算 + 上限检查 | `test_unit_cost_from_amount_is_rounded_or_clean_error` |
| 非 ASCII 往来编码大小写绕过唯一性 | 属性测试随机 Unicode | SQLite `lower()` 只折叠 ASCII | 全表 `casefold()` 回退 + 两端 strip | `test_partner_code_case_insensitive_regression` |
| `calculate_surtax` 纯函数可接收 >10000 税率 | 属性测试 | 只 clamp 下限 | clamp 0..10000 | `test_calculate_surtax_invariants` |
| `DELETE /partners/settle` 被 `DELETE /partners/{pid}` 路由遮挡 | 疯猴子随机测试（Aging 页连点清空自动核销） | FastAPI 按注册顺序先匹配动态段 `"settle"` 当 int 解析 | 静态路由前移 + 扫描全部路由 | `test_no_route_shadowed_by_dynamic_segment`、`test_tax_integration.py` |

## 三、证明边界与已知缺口

- **未形式化建模**：并发写入（前端已用同步提交锁 + 冷却窗口覆盖主要写操作，但多进程/多连接同时直接调用 API 过账仍未做数据库级约束或模型检验）、HTTP 路由绕过直接改库、SQLite 文件损坏等场景没有做模型检验。
- **服务层约束而非数据库约束**：非负金额、借贷平衡、唯一编码等主要在应用层保证；直接执行 SQL 或导入脚本仍可能写入违反不变量的数据。
- **属性测试是证伪而非证明**：Hypothesis 随机样本覆盖有限，最多说明“在已测输入域内未发现反例”。
- **外部依赖不变量**：税率、准则、飞书回调可达性等属于外部规则，不在代码内部不变式范围。
- **未纳入属性测试的模块**：库存计价、制造工序、往来核销、固定资产等目前依赖原有脚本测试（部分需要已有账套或外部 HTTP 服务前置条件），尚未逐条属性化。
- **本次未完成的能力**：`test_period_rules.py` 依赖“2026-11 已结账且存在凭证”的账套前置，真实账套不满足时无法直接验证；其余 21 个自包含脚本 + 3 个 HTTP 脚本（其中 2 个已验证通过）见最终答复。