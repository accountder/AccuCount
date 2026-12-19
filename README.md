# AccuCount

![Build and Publish](https://github.com/accountder/AccuCount/actions/workflows/docker-publish.yml/badge.svg)

**AccuCount 是一套面向中国小微企业的轻量业财一体化 ERP，按《小企业会计准则》完成日常记账、账簿查询、财务报表、期末处理，并内置库存、采购、销售、生产制造、增值税（一般纳税人 / 小规模纳税人）以及 AI 财税与飞书收票能力。**

系统适合单公司、单账套使用，覆盖从期初建账、凭证录入到期末结账的完整流程，支持管理员、会计和只读账号协作；商贸企业与制造企业、一般纳税人与小规模纳税人（可按生效期间切换）、四种存货计价方法（先进先出 / 移动加权平均 / 月末一次加权平均 / 个别计价）均可使用。

## v0.6.0 新增功能

- **进销存一体化**：采购订单 → 采购入库（含暂估）→ 采购发票 → 付款核销；销售订单 → 销售发货（发货即结转成本）→ 销售发票 → 收款核销；支持合并开票、退货与红字发票、批次与四种存货计价方法。
- **轻量生产制造**：BOM 清单 → 生产工单 → 生产领料（原料仓 → 在制品仓）→ 直接人工 / 制造费用归集 → 完工入库；提供工单成本卡（累计成本、已转出、在产余额、成本构成、用料对比）。
- **税务融合**：一般纳税人销项 / 进项台账、应纳税额与留抵计算；小规模纳税人简易计税分档、月起征点免征与「结转免征增值税」；纳税人身份生效期间维护；附加税费、小型微利企业减半政策与季度企业所得税预提。
- **AI 财税**：新增票据收件箱、批量导入、发票台账、凭证草稿、核对中心、AI 规则 6 个页面，支持票据识别入台账、规则匹配生成凭证草稿、人工确认生成正式凭证、凭证审核后自动回写「已入账」。
- **飞书收票渠道**：同事可在飞书直接发送文字票据要素或发票文件（XML / Excel / CSV / PDF / TXT / OFD / 图片），自动进入 AI 收件箱识别并回复处理结果；支持长连接（无需公网地址）与事件回调两种接入方式、发送人 `open_id` 白名单、自动回复开关与消息级幂等去重。

## 主要功能

- **凭证管理**：录入、修改、审核、反审核、作废、删除、复制、批量审核和期间查询；支持往来辅助核算、税率、人民币大写和借贷平衡校验。
- **期初余额**：按资产、负债、所有者权益、成本和损益分类录入；支持客户/供应商明细、负数余额、试算平衡、确认和反确认。
- **账簿与报表**：科目余额表、明细账、资产负债表和利润表；支持 Excel 导出。
- **往来管理**：客户/供应商档案、应收应付台账、FIFO 自动核销、账龄分析和往来对账单。
- **固定资产**：资产卡片、多种折旧方法、批量计提折旧、处置、折旧计划及总账勾稽。
- **库存管理**：存货档案（可设计价方法、批次）、仓库（普通仓/在制品仓/委外仓）、其他出入库、盘点调整、仓库调拨、数量金额式明细账、结存表、批次查询、库存台账与总账勾稽。
- **采购与销售**：采购订单 → 采购入库（含暂估）→ 采购发票 → 付款核销；销售订单 → 销售发货（发货即结转成本）→ 销售发票 → 收款核销；支持合并开票（票货同行）、退货与红字发票（只红冲金额并自动核销往来）。
- **生产制造**：BOM 清单 → 生产工单 → 生产领料（原料仓→在制品仓）→ 费用归集（直接人工 / 制造费用）→ 完工入库；工单成本卡（累计成本、已转出、在产余额、材料/人工/制造费用构成、用料对比）。
- **税务处理**：一般纳税人增值税销项/进项台账、应纳税额和留抵计算；小规模纳税人简易计税分档、月起征点免征与「结转免征增值税」期末卡片；纳税人身份生效期间维护；附加税费、小型微利企业减半政策、季度企业所得税预提。
- **期末处理**：结转未交增值税 / 结转免征增值税、计提税金和折旧、往来冲销、结转损益、年度结转及期间锁定，结账前校验存货台账与总账勾稽。
- **系统管理**：角色权限、操作日志、SQLite 一致性备份、已结账期间保护。

### AI 财税与飞书收票

AI 财税页面位于侧栏「AI 财税」分组，主链路为：

```text
票据收件箱 / 批量导入 / 飞书机器人
        ↓ 解析与判重
     发票台账（统一事实源）
        ↓ 规则匹配
  凭证草稿（AI 只生成建议草稿）
        ↓ 人工确认
  人工确认 → 凭证（草稿）→ 审核 → 发票自动回写「已入账」
        ↓
     核对中心（台账 ↔ 凭证 防重防漏）
```

- **票据收件箱**：支持网页上传 PDF / XML / Excel / CSV / TXT / OFD / 图片，也支持直接输入文字；扫描 PDF 和图片会先归档为待 OCR / 待补充要素。
- **批量导入**：面向电子税务局导出的 Excel，支持列映射、预览、文件内重复与勾稽校验、幂等入库并记录导入批次。
- **发票台账**：以发票号码 + 发票种类判重，支持期间 / 方向 / 分类筛选、手工补录、红字发票与原始附件归档。
- **凭证草稿**：按借 / 贷科目规则生成草稿，人工确认后生成正式凭证草稿，不自动审核、不自动入账。
- **核对中心与 AI 规则**：按期间核对台账与凭证的已入账 / 待处理差异，维护规则优先级与启停。
- **飞书渠道**：在票据收件箱顶部配置，推荐使用长连接（本系统主动连飞书，无需公网 IP / HTTPS 证书）；有公网地址时也可使用 `/api/channels/feishu/events` 事件回调。配置步骤、权限清单和常见问题见 [docs/feishu-channel.md](docs/feishu-channel.md)。

## 快速部署

### 方式一：使用预构建镜像（推荐）

只需要安装 Docker，不需要克隆源码或安装 Python、Node.js。

```bash
curl -LO https://raw.githubusercontent.com/accountder/AccuCount/main/docker-compose.release.yml
docker compose -f docker-compose.release.yml up -d
```

Windows PowerShell：

```powershell
Invoke-WebRequest -Uri "https://raw.githubusercontent.com/accountder/AccuCount/main/docker-compose.release.yml" -OutFile "docker-compose.release.yml"
docker compose -f docker-compose.release.yml up -d
```

打开：

```text
http://localhost:8070
```

默认账号：

```text
admin / admin123
```

首次登录后请立即修改密码。

数据保存在当前目录的 `data/`，升级或重建容器时不会丢失。建议定期备份整个 `data/` 目录，或在系统内下载一致性备份 ZIP。

镜像地址：`ghcr.io/accountder/accucount:latest`，当前发布架构为 `linux/amd64`。

### 方式二：从源码构建

```bash
git clone https://github.com/accountder/AccuCount.git
cd AccuCount
docker compose up -d --build
```

## 本地开发

后端：

```bash
cd backend
pip install -r requirements.txt
python run.py
```

前端：

```bash
cd frontend
npm install
npm run dev
```

前端开发服务器默认运行在 `http://127.0.0.1:5173`，`/api` 会代理到后端 `8090` 端口。

生产构建：

```bash
cd frontend
npm run build
```

后端启动后会直接托管 `frontend/dist`。

## 测试

```bash
cd backend
for t in test_engine.py test_phase2.py test_audit_close.py test_quick_account.py \
         test_calculators.py test_period_closing.py test_income_tax.py test_report_netting.py \
         test_year_end.py test_asset_reconciliation.py test_opening_balance.py \
         test_inventory.py test_valuation_methods.py test_trade.py \
         test_manufacturing.py test_tax_integration.py test_ai_framework.py test_feishu_channel.py; do
  ACCUCOUNT_DATA="$(mktemp -d)" python "$t"
done
```

每个测试脚本使用独立的 `ACCUCOUNT_DATA` 临时目录，不会触碰 `backend/data/cnerp.db`。其中 `test_ai_framework.py` 覆盖 26 项 AI 财税检查，`test_feishu_channel.py` 使用本地模拟飞书 OpenAPI 覆盖 15 项渠道检查（不依赖真实飞书应用）。

前端构建验证：

```bash
cd frontend
npm run build
```

## 技术栈

- 后端：FastAPI、SQLAlchemy 2.0、SQLite（WAL）、openpyxl / pypdf / lark-oapi
- 前端：React、Ant Design、Vite
- 部署：Docker、Docker Compose、GitHub Actions、GHCR

## 使用范围

AccuCount（当前版本 v0.6.0）面向中国境内小微企业的日常财务与业财核算，不替代审计、税务鉴证或金税系统。当前版本未内置现金流量表、工资个税、数电票直连、委外加工与多计量单位；制造采用轻量成本归集（按剩余计划数量比例结转，不做约当产量法与标准成本差异分摊），小规模纳税人按税款所属期末身份整期适用简易计税口径；AI 识别结果仅作为票据台账与凭证草稿来源，入账前仍需人工确认并走凭证审核流程，扫描 PDF / 图片票面 OCR 尚未接入。正式生产使用前，请根据企业会计政策完成科目、税率和期初期末数据核对。
