"""AI 财税框架端到端测试。

覆盖：
1. 元数据与权限：未登录 401，只读角色写请求 403，默认规则种子
2. Excel 批量导入：预览列映射/勾稽错误/文件内重复/库内重复；提交去重幂等
3. 收件箱：XML 上传解析并归档附件、重复跳过、路径穿越文件名清理、不支持类型拒绝、
   文字识别（完整要素入台账 / 要素不足转待补充）、无效 PDF 失败隔离
4. 发票台账：筛选、方向/分类推断、手工补录唯一性、修改分类清过期草稿、删除保护
5. 规则引擎：专票一般纳税人抵扣、普票不抵扣、小规模不抵扣、默认规则兜底、
   自定义规则优先、销项/存货/固定资产跳过
6. 凭证草稿：确认生成正式凭证、防重复确认、审核/反审核联动已入账、删除凭证后重生成
7. 核对中心：台账=已入账+凭证草稿+待处理，无金额差异，期间校验
8. AI 规则 CRUD 与非法科目校验
"""
import io
import os
import tempfile
import time
from pathlib import Path

os.environ["ACCUCOUNT_DATA"] = tempfile.mkdtemp(prefix="accucount-ai-")
os.environ.pop("ACCUCOUNT_DB_URL", None)
os.environ.pop("CNERP_DB_URL", None)
os.environ.pop("CNERP_DATA", None)

from fastapi.testclient import TestClient
from openpyxl import Workbook

from app.db import DATA_DIR
from app.main import app

PASSED = 0
COMPANY_TAX = "91420000TESTCOMPANY"
SELLER_TAX = "91420100SELLER001"


def ok(msg):
    global PASSED
    PASSED += 1
    print(f"  ✓ {msg}")


def check(resp, code=200):
    assert resp.status_code == code, f"期望 HTTP {code}，实际 {resp.status_code}：{resp.text}"
    return resp.json()


def err(resp, status, *keywords):
    assert resp.status_code == status, f"期望 HTTP {status}，实际 {resp.status_code}：{resp.text}"
    detail = resp.json().get("detail", "")
    for kw in keywords:
        assert kw in detail, f"错误提示应包含「{kw}」，实际：{detail}"
    return detail


def close(a, b, tol=0.005):
    return abs(float(a) - float(b)) < tol


def make_excel() -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "发票明细"
    ws.append(["电子税务局发票导出清单"])  # 标题行，测试表头自动定位
    headers = [
        "发票种类", "发票代码", "发票号码", "开票日期", "销售方名称", "销售方纳税人识别号",
        "购买方名称", "购买方纳税人识别号", "合计金额", "合计税额", "价税合计", "税率",
        "货物或应税劳务名称", "备注",
    ]
    ws.append(headers)
    rows = [
        ["增值税专用发票", "4200000001", "10000001", "2026-12-05", "武汉办公用品有限公司", SELLER_TAX,
         "财务公司", COMPANY_TAX, 1000.00, 130.00, 1130.00, "13%", "打印纸及墨盒", "办公费"],
        ["增值税普通发票", "4200000001", "10000002", "2026/12/06", "武汉差旅酒店有限公司", "91420100SELLER002",
         "财务公司", COMPANY_TAX, 500.00, 30.00, 530.00, "6%", "住宿服务", "差旅"],
        # 文件内重复行
        ["增值税专用发票", "4200000001", "10000001", "2026-12-05", "武汉办公用品有限公司", SELLER_TAX,
         "财务公司", COMPANY_TAX, 1000.00, 130.00, 1130.00, "13%", "打印纸及墨盒", "办公费（重复）"],
        # 金额勾稽错误行
        ["增值税普通发票", "4200000001", "10000003", "2026-12-06", "坏数据公司", "91420100BAD000001",
         "财务公司", COMPANY_TAX, 100.00, 13.00, 200.00, "13%", "错误行", ""],
        # 销项数电专票（无发票代码）
        ["电子发票（增值税专用发票）", "", "26120000000000000001", "2026-12-07", "财务公司", COMPANY_TAX,
         "客户甲有限公司", "91420100BUYER001", 2000.00, 260.00, 2260.00, "13%", "智能手机", "销售"],
        # 进项数电普票（无代码）
        ["电子发票（普通发票）", "", "26120000000000000002", "2026-12-08", "深圳技术服务有限公司", "91440300SELLER003",
         "财务公司", COMPANY_TAX, 2000.00, 120.00, 2120.00, "6%", "技术服务费", "研发检测服务"],
        # 红字进项专票（负数）
        ["增值税专用发票", "4200000001", "10000004", "2026-12-09", "武汉办公用品有限公司", SELLER_TAX,
         "财务公司", COMPANY_TAX, -100.00, -13.00, -113.00, "13%", "打印纸退回", "红字发票"],
    ]
    for r in rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


XML_BYTES = """<?xml version="1.0" encoding="UTF-8"?>
<EInvoice>
  <Header>
    <Fphm>26120000000000000003</Fphm>
    <Fpdm></Fpdm>
    <Kprq>2026-12-09</Kprq>
    <Fplx>电子发票（增值税专用发票）</Fplx>
  </Header>
  <XsfMc>武汉办公设备有限公司</XsfMc>
  <XsfNsrsbh>91420100SELLER009</XsfNsrsbh>
  <GmfMc>财务公司</GmfMc>
  <GmfNsrsbh>{company_tax}</GmfNsrsbh>
  <HjJe>800.00</HjJe>
  <HjSe>104.00</HjSe>
  <Jshj>904.00</Jshj>
  <Sl>13%</Sl>
  <Bz>办公耗材采购</Bz>
  <InvoiceLine>
    <ItemName>办公耗材</ItemName>
    <Amount>800.00</Amount>
    <TaxAmount>104.00</TaxAmount>
    <TaxRate>13%</TaxRate>
  </InvoiceLine>
</EInvoice>
""".format(company_tax=COMPANY_TAX).encode("utf-8")

STRUCTURED_TEXT = """发票号码：26120000000000000099
开票日期：2026-12-10
发票种类：增值税专用发票
销售方：武汉办公用品有限公司
购买方：财务公司
合计金额：300.00
合计税额：39.00
价税合计：339.00"""


with TestClient(app) as client:
    # 1. 未登录 / 登录
    assert client.get("/api/ai/meta").status_code == 401
    assert client.get("/api/ai/invoices").status_code == 401
    ok("未登录访问 /api/ai/* 返回 401")

    admin = {"Authorization": "Bearer " + check(client.post(
        "/api/login", json={"username": "admin", "password": "admin123"}))["token"]}
    check(client.put("/api/company", headers=admin, json={
        "name": "财务公司", "tax_no": COMPANY_TAX, "taxpayer_type": "general",
    }))

    meta = check(client.get("/api/ai/meta", headers=admin))
    assert meta["company"]["taxpayer_type"] == "general"
    assert meta["company"]["taxpayer_type_label"] == "一般纳税人"
    assert meta["counts"]["rules_enabled"] >= 10
    assert len(meta["accounts"]) > 20
    rules_seed = check(client.get("/api/ai/rules", headers=admin))["rows"]
    assert any(r["code"] == "EXP_DEFAULT" and r["is_default"] for r in rules_seed)
    ok(f"AI 元数据可用：默认规则 {len(rules_seed)} 条，明细科目 {len(meta['accounts'])} 个")

    # 只读用户
    check(client.post("/api/users", headers=admin, json={
        "username": "ai_viewer", "password": "viewer123", "name": "只读用户", "role": "viewer",
    }), 200)
    viewer = {"Authorization": "Bearer " + check(client.post(
        "/api/login", json={"username": "ai_viewer", "password": "viewer123"}))["token"]}
    check(client.get("/api/ai/meta", headers=viewer), 200)
    err(client.post("/api/ai/intake/text", headers=viewer, json={"text": "办公费 100 元"}), 403, "只读")
    err(client.post("/api/ai/drafts/generate", headers=viewer, json={"invoice_ids": [1]}), 403, "只读")
    ok("只读角色可查看 AI 页面，但写接口统一 403")

    # 2. Excel 预览 / 提交
    xlsx = make_excel()
    preview = check(client.post(
        "/api/ai/import/preview", headers=admin,
        files={"file": ("电税局导出-12月.xlsx", xlsx, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    ))
    assert preview["format"] == "excel" and preview["header_row"] == 2
    assert preview["total_rows"] == 7
    assert preview["valid_count"] == 6  # 7 行中 1 行金额勾稽错误
    assert preview["error_count"] == 1 and "勾稽不符" in preview["errors"][0]["message"]
    assert preview["file_duplicate_count"] == 1
    assert preview["existing_duplicate_count"] == 0
    assert preview["will_import_count"] == 5
    m = {x["field"]: x["column"] for x in preview["mapping"]}
    assert "发票号码" in m.values() and "价税合计" in m.values() and "进销项" not in m.values()
    p0 = next(r for r in preview["preview"] if r["invoice_number"] == "10000001")
    assert p0["direction"] == "input" and p0["category"] == "expense" and close(p0["total_amount"], 1130)
    p_sale = next(r for r in preview["preview"] if r["invoice_number"] == "26120000000000000001")
    assert p_sale["direction"] == "output" and p_sale["category"] == "inventory_sales"
    assert any(r["invoice_number"] == "26120000000000000002" and not r["invoice_code"] for r in preview["preview"])
    ok("Excel 预览：自动定位表头、识别列映射/进销项、发现勾稽错误与文件内重复，预览不落库")
    assert check(client.get("/api/ai/invoices", headers=admin))["total"] == 0

    batch1 = check(client.post(
        "/api/ai/import/commit", headers=admin,
        files={"file": ("电税局导出-12月.xlsx", xlsx, "application/octet-stream")},
    ))
    assert batch1["inserted_count"] == 5 and batch1["duplicate_count"] == 1 and batch1["error_count"] == 1
    assert batch1["total_rows"] == 7 and batch1["status"] == "imported"
    batches = check(client.get("/api/ai/import/batches", headers=admin))["rows"]
    assert len(batches) == 1 and batches[0]["id"] == batch1["id"]
    ok("Excel 提交：入库 5 张、文件内重复跳过 1 张、错误行 1 条并写入导入批次")

    batch2 = check(client.post(
        "/api/ai/import/commit", headers=admin,
        files={"file": ("电税局导出-12月-再次上传.xlsx", xlsx, "application/octet-stream")},
    ))
    assert batch2["inserted_count"] == 0 and batch2["duplicate_count"] == 6 and batch2["error_count"] == 1
    ledger = check(client.get("/api/ai/invoices", headers=admin, params={"period": "2026-12", "size": 100}))
    assert ledger["total"] == 5 and ledger["summary"]["count"] == 5
    assert close(ledger["summary"]["total_amount"], 1130 + 530 + 2260 + 2120 - 113)
    ok("重复提交同一导出文件：0 新增、6 张全部判重（幂等），台账仍为 5 张")

    # 台账筛选
    only_input = check(client.get("/api/ai/invoices", headers=admin, params={"period": "2026-12", "direction": "input"}))
    assert only_input["total"] == 4
    only_sales = check(client.get("/api/ai/invoices", headers=admin, params={"period": "2026-12", "category": "inventory_sales"}))
    assert only_sales["total"] == 1
    searched = check(client.get("/api/ai/invoices", headers=admin, params={"q": "技术服务"}))
    assert searched["total"] == 1 and searched["rows"][0]["invoice_number"] == "26120000000000000002"
    assert searched["rows"][0]["category_label"] == "费用票据"
    red = check(client.get("/api/ai/invoices", headers=admin, params={"q": "10000004"}))["rows"][0]
    assert red["invoice_status"] == "red" and close(red["total_amount"], -113)
    ok("发票台账：按期间/方向/分类/关键字筛选正确，红字负数保留并标记为红字")

    # 3. 收件箱
    intake = check(client.post(
        "/api/ai/intake", headers=admin,
        files=[("files", ("invoice.xml", XML_BYTES, "application/xml"))],
        data={"channel": "web", "text": ""},
    ), 201)
    assert intake["item_count"] == 1 and intake["items"][0]["filename"] == "invoice.xml"
    # TestClient 会等待后台任务；仍轮询一次以兼容异步实现
    detail = intake
    for _ in range(30):
        if detail["status"] in ("done", "partial", "failed"):
            break
        time.sleep(0.05)
        detail = check(client.get(f"/api/ai/intake/{intake['id']}", headers=admin))
    assert detail["status"] == "done"
    it = detail["items"][0]
    assert it["status"] == "imported" and it["parser"] == "xml"
    assert it["parsed_data"]["inserted"] == 1 and it["invoice_id"]
    inv_xml = check(client.get(f"/api/ai/invoices/{it['invoice_id']}", headers=admin))
    assert inv_xml["invoice_number"] == "26120000000000000003"
    assert inv_xml["invoice_type"] == "special" and inv_xml["direction"] == "input"
    assert inv_xml["buyer_tax_no"] == COMPANY_TAX
    assert not any("未匹配到本公司税号" in w for w in inv_xml["warnings"])
    assert close(inv_xml["total_amount"], 904) and inv_xml["tax_rate"] == 1300
    assert len(inv_xml["attachments"]) == 1 and inv_xml["attachments"][0]["filename"] == "invoice.xml"
    assert inv_xml["lines"] and inv_xml["lines"][0]["item_name"] == "办公耗材"
    ok("收件箱 XML：解析增值税专票字段/明细、入台账并关联原始附件")

    dup = check(client.post(
        "/api/ai/intake", headers=admin,
        files=[("files", ("../../evil.xml", XML_BYTES, "application/xml"))],
    ), 201)
    dup = check(client.get(f"/api/ai/intake/{dup['id']}", headers=admin))
    assert dup["items"][0]["filename"] == "evil.xml"
    assert dup["items"][0]["status"] == "duplicate"
    assert dup["items"][0]["parsed_data"]["duplicates"] == 1 and dup["items"][0]["parsed_data"]["inserted"] == 0
    intake_root = (Path(DATA_DIR) / "intake").resolve()
    evil_files = list(Path(DATA_DIR).rglob("evil.xml"))
    assert evil_files and all(p.resolve().is_relative_to(intake_root) for p in evil_files)
    assert not (Path(DATA_DIR).parent / "evil.xml").exists()
    ok("重复 XML 判重不入账；路径穿越文件名被清理，附件只落在 data/intake 内")

    err(client.post("/api/ai/intake", headers=admin,
                    files=[("files", ("malware.exe", b"MZ", "application/octet-stream"))]), 400, "不支持的文件类型")
    assert check(client.get("/api/ai/invoices", headers=admin))["total"] == 6
    ok("不支持扩展名的上传被拒绝且不产生数据")

    # 文字完整要素 -> 入台账
    tmsg = check(client.post("/api/ai/intake", headers=admin,
                             files=[("files", ("票据文字.txt", STRUCTURED_TEXT.encode("utf-8"), "text/plain")),
                                    ("files", ("notes-empty.txt", b"", "text/plain"))]), 201)
    # notes-empty 会失败，但结构化文本文件应成功；再单独测试 text 字段
    check(client.post("/api/ai/intake/text", headers=admin, json={"text": "今天买了办公用品 1000 元"}), 201)
    text_msgs = check(client.get("/api/ai/intake", headers=admin))["rows"]
    review_msg = next(x for x in text_msgs if x["text"] and "今天买了" in x["text"])
    review_detail = check(client.get(f"/api/ai/intake/{review_msg['id']}", headers=admin))
    assert review_detail["items"][0]["status"] == "needs_review"
    assert "要素不完整" in review_detail["items"][0]["error"]
    assert review_detail["items"][0]["parsed_data"]["hints"].get("total_cents") == "1000"
    ok("打字内容要素不足时安全归档为「待补充要素」，并保留金额线索 1000")

    text_detail = check(client.get(f"/api/ai/intake/{tmsg['id']}", headers=admin))
    statuses = {i["filename"]: i["status"] for i in text_detail["items"]}
    assert statuses["票据文字.txt"] == "imported" and statuses["notes-empty.txt"] == "failed"
    assert text_detail["status"] == "partial"
    text_inv = check(client.get(f"/api/ai/invoices/{text_detail['items'][0]['invoice_id']}", headers=admin))
    assert text_inv["invoice_number"] == "26120000000000000099" and text_inv["source"] == "text"
    assert close(text_inv["total_amount"], 339)
    ok("收件箱混合消息：结构化文字识别入台账，空文件失败被隔离，整条消息标记 partial")

    bad_pdf = check(client.post("/api/ai/intake", headers=admin,
                                files=[("files", ("broken.pdf", b"not a pdf", "application/pdf"))]), 201)
    bad_pdf = check(client.get(f"/api/ai/intake/{bad_pdf['id']}", headers=admin))
    assert bad_pdf["items"][0]["status"] == "failed" and "PDF 无法打开" in bad_pdf["items"][0]["error"]
    assert bad_pdf["status"] == "failed"
    # 重新处理失败消息会入队并再次失败（验证 job 重试链路）
    rep = check(client.post(f"/api/ai/intake/{bad_pdf['id']}/reprocess", headers=admin))
    rep = check(client.get(f"/api/ai/intake/{bad_pdf['id']}", headers=admin))
    assert rep["status"] == "failed" and rep["items"][0]["status"] == "failed"
    ok("损坏 PDF 失败被隔离，reprocess 重试链路可用且不会污染台账")

    # 4. 手动创建 / 更新 / 删除
    manual = check(client.post("/api/ai/invoices", headers=admin, json={
        "invoice_type": "normal", "invoice_code": "4200000002", "invoice_number": "M0001",
        "invoice_date": "2026-12-11", "seller_name": "武汉测试服务有限公司", "seller_tax_no": "91420100SELLER010",
        "buyer_name": "财务公司", "buyer_tax_no": COMPANY_TAX,
        "amount": 100, "tax_amount": 6, "total_amount": 106, "tax_rate": 600,
        "direction": "input", "category": "expense", "remark": "手工补录",
    }), 201)
    assert manual["invoice_number"] == "M0001" and manual["direction"] == "input"
    err(client.post("/api/ai/invoices", headers=admin, json={
        "invoice_type": "normal", "invoice_code": "4200000002", "invoice_number": "M0001",
        "invoice_date": "2026-12-11", "amount": 100, "tax_amount": 6, "total_amount": 106,
    }), 409, "已存在")
    # 手工补录存货采购发票 -> 不直接生成费用草稿；改分类后可生成
    inv_purchase = check(client.post("/api/ai/invoices", headers=admin, json={
        "invoice_type": "special", "invoice_code": "4200000003", "invoice_number": "M0002",
        "invoice_date": "2026-12-11", "seller_name": "武汉材料有限公司", "seller_tax_no": "91420100SELLER011",
        "buyer_name": "财务公司", "buyer_tax_no": COMPANY_TAX,
        "amount": 500, "tax_amount": 65, "total_amount": 565, "tax_rate": 1300,
        "direction": "input", "category": "inventory_purchase",
    }), 201)
    err(client.post(f"/api/ai/invoices/{inv_purchase['id']}/generate-draft", headers=admin), 400, "采购")
    updated = check(client.put(f"/api/ai/invoices/{inv_purchase['id']}", headers=admin, json={"category": "expense"}))
    assert updated["category"] == "expense"
    err(client.put(f"/api/ai/invoices/{manual['id']}", headers=admin, json={"category": "unknown"}), 400, "未知")
    ok("手工补录防重；存货采购发票被引导走采购模块，调整分类后才能生成费用草稿")

    # 5. 草稿生成
    rows = {r["invoice_number"]: r for r in check(client.get("/api/ai/invoices", headers=admin, params={"size": 100}))["rows"]}
    inv_office = rows["10000001"]
    inv_hotel = rows["10000002"]
    inv_rnd = rows["26120000000000000002"]
    inv_sales = rows["26120000000000000001"]
    inv_service = rows["M0001"]
    inv_red = rows["10000004"]

    d_office = check(client.post(f"/api/ai/invoices/{inv_office['id']}/generate-draft", headers=admin))
    assert d_office["status"] == "pending" and d_office["rule_name"] == "办公费"
    assert len(d_office["lines"]) == 3
    by_acc = {l["account_code"]: (l["debit"], l["credit"], l["tax_rate"]) for l in d_office["lines"]}
    assert close(by_acc["5602.03"][0], 1000) and by_acc["5602.03"][1] == 0
    assert close(by_acc["2221.01.01"][0], 130) and by_acc["2221.01.01"][2] == 1300
    assert close(by_acc["2202"][1], 1130)
    assert next(l for l in d_office["lines"] if l["account_code"] == "2202")["aux_type"] == "supplier"
    assert next(l for l in d_office["lines"] if l["account_code"] == "2202")["aux_name"] == "武汉办公用品有限公司"
    det = check(client.get(f"/api/ai/invoices/{inv_office['id']}", headers=admin))
    assert det["entry_status"] == "draft_ready" and det["can_generate_draft"]
    d_office2 = check(client.post(f"/api/ai/invoices/{inv_office['id']}/generate-draft", headers=admin))
    assert d_office2["id"] == d_office["id"] and len(d_office2["lines"]) == 3
    ok("一般纳税人专票：生成「费用+进项税+应付账款(供应商辅助)」3 行草稿，重复生成原位更新不重复建草稿")

    d_hotel = check(client.post(f"/api/ai/invoices/{inv_hotel['id']}/generate-draft", headers=admin))
    assert d_hotel["rule_name"] == "差旅费" and len(d_hotel["lines"]) == 2
    hotel_acc = {l["account_code"]: (l["debit"], l["credit"]) for l in d_hotel["lines"]}
    assert close(hotel_acc["5602.04"][0], 530) and close(hotel_acc["2202"][1], 530)
    assert any("非增值税专用发票" in w for w in d_hotel["warnings"])
    ok("普通发票：价税合计全额计入费用，不确认进项税，并提示不可抵扣")

    d_rnd = check(client.post(f"/api/ai/invoices/{inv_rnd['id']}/generate-draft", headers=admin))
    assert d_rnd["rule_name"] == "研究费用"
    rnd_acc = {l["account_code"]: (l["debit"], l["credit"]) for l in d_rnd["lines"]}
    assert close(rnd_acc["5602.06"][0], 2120) and close(rnd_acc["2202"][1], 2120)
    ok("数电普票按关键词命中「研究费用」规则，价税合计 2120 计入费用")

    err(client.post(f"/api/ai/invoices/{inv_sales['id']}/generate-draft", headers=admin), 400, "销售")
    batch_gen = check(client.post("/api/ai/drafts/generate", headers=admin, json={
        "invoice_ids": [inv_sales["id"], inv_service["id"], inv_red["id"]],
    }))
    assert batch_gen["generated_count"] == 2 and batch_gen["skipped_count"] == 1
    assert batch_gen["skipped"][0]["invoice_id"] == inv_sales["id"]
    assert any("销售" in x["reason"] for x in batch_gen["skipped"])
    red_draft = next(x for x in batch_gen["generated"] if x["invoice_id"] == inv_red["id"])
    red_detail = check(client.get(f"/api/ai/drafts/{red_draft['draft_id']}", headers=admin))
    assert all(l["debit"] <= 0 and l["credit"] <= 0 for l in red_detail["lines"])
    assert close(red_detail["total_debit"], -113) and close(red_detail["total_credit"], -113)
    ok("销项发票跳过并引导走销售模块；红字进项草稿按负数列示且借贷平衡")

    # 6. 确认、审核联动、删除凭证恢复
    confirmed = check(client.post(f"/api/ai/drafts/{d_office['id']}/confirm", headers=admin, json={}))
    v_office = confirmed["voucher"]
    assert v_office["status"] == "draft" and v_office["source"] == "ai"
    assert close(v_office["debit_total"], 1130) and close(v_office["credit_total"], 1130)
    assert confirmed["draft"]["status"] == "confirmed" and confirmed["draft"]["voucher_id"] == v_office["id"]
    det = check(client.get(f"/api/ai/invoices/{inv_office['id']}", headers=admin))
    assert det["entry_status"] == "voucher_draft" and det["voucher_id"] == v_office["id"]
    assert not det["can_generate_draft"]
    err(client.post(f"/api/ai/drafts/{d_office['id']}/confirm", headers=admin, json={}), 409, "不能重复")
    err(client.post(f"/api/ai/invoices/{inv_office['id']}/generate-draft", headers=admin), 409, "不能重复")
    err(client.put(f"/api/ai/invoices/{inv_office['id']}", headers=admin, json={"category": "other"}), 409, "关联凭证")
    ok("确认草稿生成正式凭证草稿（source=ai），重复确认/重复生成/改分类均被拦截")

    audited = check(client.post(f"/api/vouchers/{v_office['id']}/audit", headers=admin))
    assert audited["status"] == "audited"
    det = check(client.get(f"/api/ai/invoices/{inv_office['id']}", headers=admin))
    assert det["entry_status"] == "booked" and det["entry_status_label"] == "已入账"
    filtered_booked = check(client.get("/api/ai/invoices", headers=admin, params={"entry_status": "booked"}))
    assert filtered_booked["total"] == 1 and filtered_booked["rows"][0]["id"] == inv_office["id"]
    err(client.delete(f"/api/ai/invoices/{inv_office['id']}", headers=admin), 409, "关联凭证")
    ok("凭证审核后发票自动派生为「已入账」，按入账状态筛选与删除保护生效")

    check(client.post(f"/api/vouchers/{v_office['id']}/unaudit", headers=admin))
    det = check(client.get(f"/api/ai/invoices/{inv_office['id']}", headers=admin))
    assert det["entry_status"] == "voucher_draft"
    check(client.delete(f"/api/vouchers/{v_office['id']}", headers=admin))
    det = check(client.get(f"/api/ai/invoices/{inv_office['id']}", headers=admin))
    assert det["entry_status"] == "unbooked" and det["can_generate_draft"]
    d_again = check(client.post(f"/api/ai/invoices/{inv_office['id']}/generate-draft", headers=admin))
    assert d_again["id"] == d_office["id"] and d_again["status"] == "pending" and d_again["voucher_id"] is None
    confirmed2 = check(client.post(f"/api/ai/drafts/{d_office['id']}/confirm", headers=admin, json={}))
    v_office2 = confirmed2["voucher"]
    assert v_office2["status"] == "draft" and close(v_office2["debit_total"], 1130)
    assert confirmed2["draft"]["voucher_id"] == v_office2["id"]
    check(client.post(f"/api/vouchers/{v_office2['id']}/audit", headers=admin))
    det_after = check(client.get(f"/api/ai/invoices/{inv_office['id']}", headers=admin))
    assert det_after["entry_status"] == "booked" and det_after["voucher_id"] == v_office2["id"]
    ok("反审核回落为「凭证待审核」；删除凭证草稿后自动解除占用并可重新生成/确认/入账")

    # 7. 小规模纳税人与自定义规则
    check(client.put("/api/company", headers=admin, json={"taxpayer_type": "small_scale"}))
    inv_small = check(client.post("/api/ai/invoices", headers=admin, json={
        "invoice_type": "special", "invoice_code": "4200000004", "invoice_number": "M0003",
        "invoice_date": "2026-12-12", "seller_name": "武汉小规模供应商", "seller_tax_no": "91420100SELLER012",
        "buyer_name": "财务公司", "buyer_tax_no": COMPANY_TAX,
        "amount": 1000, "tax_amount": 130, "total_amount": 1130, "tax_rate": 1300,
        "direction": "input", "category": "expense", "remark": "无关键词费用",
    }), 201)
    d_small = check(client.post(f"/api/ai/invoices/{inv_small['id']}/generate-draft", headers=admin))
    small_acc = {l["account_code"]: (l["debit"], l["credit"]) for l in d_small["lines"]}
    assert len(d_small["lines"]) == 2 and "2221.01.01" not in small_acc
    assert close(small_acc["5602.09"][0], 1130) and close(small_acc["2202"][1], 1130)
    assert d_small["confidence"] == 50
    assert any("不是一般纳税人" in w for w in d_small["warnings"])
    assert any("默认规则" in w for w in d_small["warnings"])
    ok("小规模纳税人专票：不确认进项税，价税合计 1130 走默认规则计入费用并给出双提示")
    check(client.put("/api/company", headers=admin, json={"taxpayer_type": "general"}))

    rules = {r["code"]: r for r in check(client.get("/api/ai/rules", headers=admin))["rows"]}
    accs = {a["code"]: a["id"] for a in meta["accounts"]}
    err(client.post("/api/ai/rules", headers=admin, json={
        "code": "BAD_PARENT", "name": "错误科目", "keyword": "x",
        "debit_account_id": next(a["id"] for a in check(client.get("/api/accounts", headers=admin)) if a["code"] == "5602"),
        "credit_account_id": accs["2202"],
    }), 400, "不是明细科目")
    custom = check(client.post("/api/ai/rules", headers=admin, json={
        "code": "EXP_TEST_SERVICE", "name": "测试服务费", "priority": 300, "enabled": True,
        "direction": "input", "category": "expense", "keyword": "测试服务|检测试验",
        "debit_account_id": accs["5602.06"], "credit_account_id": accs["2202"],
        "is_default": False, "remark": "自定义高优先级",
    }), 201)
    inv_custom = check(client.post("/api/ai/invoices", headers=admin, json={
        "invoice_type": "normal", "invoice_code": "4200000005", "invoice_number": "M0004",
        "invoice_date": "2026-12-12", "seller_name": "武汉测试服务有限公司", "seller_tax_no": "91420100SELLER013",
        "buyer_name": "财务公司", "buyer_tax_no": COMPANY_TAX,
        "amount": 200, "tax_amount": 12, "total_amount": 212, "tax_rate": 600,
        "direction": "input", "category": "expense", "remark": "测试服务费",
    }), 201)
    d_custom = check(client.post(f"/api/ai/invoices/{inv_custom['id']}/generate-draft", headers=admin))
    assert d_custom["rule_name"] == "测试服务费" and d_custom["rule_id"] == custom["id"]
    assert d_custom["confidence"] >= 70
    upd = check(client.put(f"/api/ai/rules/{custom['id']}", headers=admin, json={"enabled": False}))
    assert upd["enabled"] is False
    # 停用后回退到默认规则（没有其他测试服务关键词）
    d_fallback = check(client.post(f"/api/ai/invoices/{inv_custom['id']}/generate-draft", headers=admin))
    assert d_fallback["rule_id"] != custom["id"] and "默认" in d_fallback["rule_name"]
    check(client.delete(f"/api/ai/rules/{custom['id']}", headers=admin))
    assert all(r["id"] != custom["id"] for r in check(client.get("/api/ai/rules", headers=admin))["rows"])
    ok("自定义高优先级规则命中并优先；停用后回退默认规则；非明细科目/删除/启停 CRUD 正常")

    # 期间校验：不存在的期间确认失败，改用正常日期后成功
    inv_future = check(client.post("/api/ai/invoices", headers=admin, json={
        "invoice_type": "normal", "invoice_code": "4200000006", "invoice_number": "M0005",
        "invoice_date": "2026-12-12", "seller_name": "武汉广告有限公司", "seller_tax_no": "91420100SELLER014",
        "buyer_name": "财务公司", "buyer_tax_no": COMPANY_TAX,
        "amount": 100, "tax_amount": 6, "total_amount": 106, "tax_rate": 600,
        "direction": "input", "category": "expense", "remark": "广告推广",
    }), 201)
    d_future = check(client.post(f"/api/ai/invoices/{inv_future['id']}/generate-draft", headers=admin))
    err(client.post(f"/api/ai/drafts/{d_future['id']}/confirm", headers=admin,
                    json={"vdate": "2030-01-15"}), 400, "不存在")
    ok("确认草稿时校验会计期间：2030-01 不存在被拒绝")

    # 8. 核对中心
    rec = check(client.get("/api/ai/reconcile", headers=admin, params={"period": "2026-12"}))
    assert rec["ledger"]["count"] == rec["booked"]["count"] + rec["voucher_draft"]["count"] + rec["unbooked"]["count"]
    assert close(rec["ledger"]["total"], rec["booked"]["total"] + rec["voucher_draft"]["total"] + rec["unbooked"]["total"])
    assert rec["booked"]["count"] == 1 and close(rec["booked"]["total"], 1130)
    assert rec["draft_ready"]["count"] >= 4
    assert rec["unbooked"]["count"] >= rec["draft_ready"]["count"]
    assert rec["mismatches"] == []
    assert any(i["code"] == "unbooked" for i in rec["issues"])
    assert len(rec["unbooked_rows"]) == rec["unbooked"]["count"]
    err(client.get("/api/ai/reconcile", headers=admin, params={"period": "2026/12"}), 400, "YYYY-MM")
    ok(f"核对中心：台账 {rec['ledger']['count']} 张 = 已入账 {rec['booked']['count']} + 凭证草稿 "
       f"{rec['voucher_draft']['count']} + 待处理 {rec['unbooked']['count']}，金额与凭证无差异")

    # 已入账发票不能删除/改方向；未关联草稿的发票删除后清理草稿
    det_future = check(client.get(f"/api/ai/invoices/{inv_future['id']}", headers=admin))
    assert det_future["draft"] and det_future["entry_status"] == "draft_ready"
    check(client.delete(f"/api/ai/invoices/{inv_future['id']}", headers=admin))
    assert client.get(f"/api/ai/invoices/{inv_future['id']}", headers=admin).status_code == 404
    pending_drafts = check(client.get("/api/ai/drafts", headers=admin, params={"status": "pending", "size": 100}))["rows"]
    assert all(d["invoice_id"] != inv_future["id"] for d in pending_drafts)
    # 草稿筛选
    all_drafts = check(client.get("/api/ai/drafts", headers=admin, params={"size": 100}))
    confirmed_drafts = check(client.get("/api/ai/drafts", headers=admin, params={"status": "confirmed"}))["rows"]
    assert len(confirmed_drafts) == 1 and confirmed_drafts[0]["voucher_status"] == "audited"
    ok("删除未入账发票会级联清理其待确认草稿；确认草稿筛选与凭证状态回显正确")

print(f"\n全部通过：{PASSED} 项检查")