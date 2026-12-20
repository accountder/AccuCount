# UI 疯猴子测试（Bombadil 风格）

随机生成页面动作（乱点、快速连击、怪字符输入、连续按键、反复切换/导航/后退/刷新），每一步都检查不可违反的 UI 性质；一旦违例，自动把整个动作前缀用 ddmin + 逐动作删除压缩成最短复现序列。

## 检查的底线性质

- `blank_screen`：`#root` 空白、只剩错误覆盖层、页面无法读取；
- `page_unresponsive`：DOM 读取失败（可能崩溃/卡死/上下文丢失）；
- `page_error`：未捕获异常、未处理的 Promise rejection、React/JS 致命 console.error；
- `http_5xx`：任何接口返回 500+；
- `conflicting_feedback`：同一动作同时弹出成功与失败提示（典型：连点「审核」后先成功再报错）；
- `duplicate_toast`：同一动作重复弹出相同成功/失败提示（典型：连点「保存并审核 / 生成草稿」）；
- `duplicate_modal`：同时可见 `.ant-modal` 多于 1 个（弹窗叠两份）；
- `duplicate_drawer`：同时可见 `.ant-drawer` 多于 1 个；
- `duplicate_popconfirm`：同时可见确认气泡多于 1 个；
- `duplicate_result_card`：同一结果 Alert 重复出现或结果卡片多于 1 份；
- `duplicate_submit`：同一动作内对同一创建类接口发起多次 POST 且都成功。

> 说明：页面被浏览器后退带到 `about:blank` 或站外时不算应用白屏；检测只在同源页面内生效。

## 运行

本机（已安装 Playwright 的解释器）：

```powershell
F:\python\python.exe tests\ui_monkey\monkey.py --seeds 1,2,3 --steps 260
```

- 不传 `--base-url` 时，脚本自动把 `data/` 复制到临时目录、用独立端口启动 uvicorn，**不会污染真实账套**；每次最小化回放前都会恢复初始账套快照。
- 想测当前 8070 服务：加 `--base-url http://127.0.0.1:8070`（注意会操作真实账套；建议不这样用）。
- 指定数据源：`--data-source path/to/data-dir`。
- 显示浏览器：`--headed`。
- 产物：`tests/ui_monkey/runs/<时间>/report.json`、`report.md`、失败截图。

## 已修复 Bug 回归

`regressions.json` 保存每个已修复 bug 的最短动作序列（来自自动最小化），每次运行会先回放它们，必须全部通过；若再次出现即回归失败并退出码 1。

当前已收录 7 条回归：
1. `ai_ledger_generate_draft_rapid_click`：发票台账连点「生成草稿」→ `duplicate_toast`（根因：无同步锁 + 无冷却，现已加 `useSubmitLock(600)` 与按钮 loading）。
2. `ai_ledger_regenerate_draft_rapid_click`：连点「重生成草稿」→ `duplicate_toast`（同上，操作完成后快速再点也会被冷却挡住）。
3. `voucher_edit_save_and_audit_ghost_click`：连点「保存并审核」→ 保存审核成功后余下点击落到导航后同一坐标的「反审核」上 → `duplicate_toast`（根因：无动作锁/冷却；现加同步锁 + 600ms 冷却 + 按钮 busy 状态）。
4. `aging_clear_auto_settle_route_shadow`：连点「清空自动核销记录」报 `Input should be a valid integer` → 后端 `DELETE /partners/settle` 被前面的 `DELETE /partners/{pid}` 遮挡（422），已调整路由顺序并加路由遮挡性质测试。
5. `voucher_list_audit_rapid_click`：凭证列表连点「审核」→ 成功 + 失败提示同时出现（`conflicting_feedback`），现已加同步动作冷却与页面刷新等待。
6. `vat_save_adjustment_rapid_click`：增值税页连点「保存」→ 重复弹出「已保存调整项」→ `duplicate_toast`（根因：`saveLock` 无冷却、按钮无 loading；现改为 `useSubmitLock(600)` + saving 状态）。
7. `modules_dependency_warning_rapid_click`：功能模块页连点「AI 财税」开关（存在已启用依赖「飞书收票」）→ 重复弹出停用依赖 warning → `duplicate_toast`（根因：告警分支未加同步守卫；现给 `onSwitchChange` 加 500ms 入口守卫，配合原有 `toggleLock`）。

## 与 Bombadil 的对应关系

- **Action generator**：`actions.py` `generate_action()` 按权重生成动作；动作序列完全可 JSON 化；
- **Properties**：`spec.py` 的 `check_properties()` 在每一步动作后判定；
- **Shrinking**：`engine.py` `MonkeyEngine.shrink()` 用 ddmin 分块删除 + 逐个动作删除，回放约 1-minimal 的最短序列；
- **Reproducible replay**：`replay_sequence()` 在干净的浏览器 context + 干净账套快照上重放，不依赖脏状态。