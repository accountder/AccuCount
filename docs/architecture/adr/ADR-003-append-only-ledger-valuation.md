# ADR-003 只追加库存流水与重放式计价引擎

- 状态：已采纳（2026-12-19）

## 背景

ERPNext 以 `Stock Ledger Entry` 作为库存与估值的唯一事实来源，出库成本在提交时计算；倒填日期或取消会触发 `repost_item_valuation`。AccuCount 需要支持移动加权、FIFO、月末一次加权、个别计价四种方法，并禁止负库存。

## 决策

1. 新增 `stock_ledger_entry`（SLE），只追加不修改：数量以 `qty × 1000` 整数、金额以分、单位成本以万分之一元整数存储；每行记录 `qty_after` / `amount_after`。
2. 入库行（含反向行）金额固定；正常出库行金额由计价引擎重放 `(item, warehouse)` 流水时计算：
   - `moving_avg`：出库成本 = 结存金额 × 出库数量 ÷ 结存数量，四舍五入到分；出清时取全部结存金额吸收尾差；
   - `fifo` / `specific` / `monthly_avg` 在同一重放接口下以策略插件实现（P2）。
3. 任何提交若导致某时点结存数量 < 0，直接拒绝。
4. 倒填日期单据按 `(vdate, id)` 顺序全量重放受影响的 `(item, warehouse)`；若重放会改变任何已提交单据的出库成本，则直接拒绝（成本冻结，要求逆序取消受影响的后续单据），不改历史成本、不产生总账差异。
5. 取消单据不删除原流水，而是追加反向行（`is_reversal=true`, `reverses_id`）；已取消单据的原始行与反向行保留用于审计展示，但不再参与计价重放与库存约束（类似 ERPNext `is_cancelled`）。结账前用 `reconcile` 对比 SLE 与总账科目余额，差异须清零。
6. 首期只开放 `moving_avg`；`fifo` / `monthly_avg` / `specific` 的创建请求被明确拒绝，P2 再开放。

## 后果

- 正向：可追溯、可重算、无尾差漏洞；取消与倒填有确定语义。
- 负向：重放为 O(n)，依赖 `(item_id, warehouse_id, vdate, id)` 索引；月末一次加权需要额外期间成本计算步骤。