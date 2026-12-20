"""P5 税务融合与往来核销统一端到端测试。

覆盖：
1. 纳税人身份生效期间 CRUD 与重叠/日期校验；税务配置（小规模月起征点）
2. 按业务日期匹配纳税人身份：1-2 月小规模、3 月起一般纳税人
3. 小规模销售 → 2221.18 简易计税；未超起征点免征 → 结转免征凭证 借 2221.18 / 贷 5301；结账守卫
4. 小规模超起征点 → 应纳税额、结转未交增值税 借 2221.18 / 贷 2221.02
5. 红字发票：销售（小规模，含 2221.18 红冲）与采购（一般纳税人，进项转出 2221.01.03 + 1404 冲减），
   红冲上限校验、下推草稿、取消与审核保护、原发票取消保护
6. 往来核销统一：收付款/红字发票自动生成核销；取消后清理；FIFO 自动核销不重复核销
"""
import os
import tempfile

os.environ["ACCUCOUNT_DATA"] = tempfile.mkdtemp(prefix="accucount-tax-")
os.environ.pop("ACCUCOUNT_DB_URL", None)
os.environ.pop("CNERP_DB_URL", None)
os.environ.pop("CNERP_DATA", None)

from fastapi.testclient import TestClient

from app.main import app

PASSED = 0


def ok(msg):
    global PASSED
    PASSED += 1
    print(f"  ✓ {msg}")


def check(resp, code=200):
    assert resp.status_code == code, f"期望 HTTP {code}，实际 {resp.status_code}：{resp.text}"
    return resp.json()


def err(resp, *keywords):
    assert resp.status_code == 400, f"期望 HTTP 400，实际 {resp.status_code}：{resp.text}"
    detail = resp.json().get("detail", "")
    for kw in keywords:
        assert kw in detail, f"错误提示应包含「{kw}」，实际：{detail}"
    return detail


def close(a, b, tol=0.005):
    return abs(float(a) - float(b)) < tol


def voucher_acc(client, headers, vid):
    v = check(client.get(f"/api/vouchers/{vid}", headers=headers))
    out = {}
    for l in v["lines"]:
        d, c = out.get(l["account_code"], (0.0, 0.0))
        out[l["account_code"]] = (round(d + l["debit"], 2), round(c + l["credit"], 2))
    return v, out


with TestClient(app) as client:
    admin = {"Authorization": "Bearer " + check(client.post(
        "/api/login", json={"username": "admin", "password": "admin123"}))["token"]}

    def audit(vid):
        if not vid:
            return None
        v = check(client.get(f"/api/vouchers/{vid}", headers=admin))
        if v["status"] in ("audited", "posted"):
            return v
        return check(client.post(f"/api/vouchers/{vid}/audit", headers=admin))

    def unaudit(vid):
        return check(client.post(f"/api/vouchers/{vid}/unaudit", headers=admin))

    def audit_all(period):
        rows = check(client.get("/api/vouchers", headers=admin, params={"period": period}))
        rows = rows.get("rows", rows) if isinstance(rows, dict) else rows
        for x in rows:
            if x["status"] == "draft":
                check(client.post(f"/api/vouchers/{x['id']}/audit", headers=admin))

    # ------------------------------------------------------------------ 1. 税务配置
    assert client.get("/api/tax/config").status_code == 401
    ok("未登录访问税务配置返回 401")

    cfg = check(client.get("/api/tax/config", headers=admin))
    assert close(cfg["small_scale_monthly_threshold"], 100000)
    cfg = check(client.put("/api/tax/config", headers=admin, json={"small_scale_monthly_threshold": 50000}))
    assert close(cfg["small_scale_monthly_threshold"], 50000)
    err(client.put("/api/tax/config", headers=admin, json={"small_scale_monthly_threshold": -1}), "不能为负")
    ok("税务配置：小规模月销售额起征点默认 100,000，调整并落库为 50,000，负数拦截")

    check(client.put("/api/company", headers=admin, json={"taxpayer_type": "general"}))
    p1 = check(client.post("/api/tax/taxpayer-periods", headers=admin, json={
        "taxpayer_type": "small_scale", "effective_from": "2026-01-01", "effective_to": "2026-02-28",
        "note": "2026 年 1-2 月小规模",
    }))
    assert p1["taxpayer_type_label"] == "小规模纳税人"
    p2 = check(client.post("/api/tax/taxpayer-periods", headers=admin, json={
        "taxpayer_type": "general", "effective_from": "2026-03-01", "note": "3 月起一般纳税人",
    }))
    assert p2["effective_to"] is None
    err(client.post("/api/tax/taxpayer-periods", headers=admin, json={
        "taxpayer_type": "general", "effective_from": "2026-01-15", "effective_to": "2026-03-15"}), "重叠")
    err(client.post("/api/tax/taxpayer-periods", headers=admin, json={
        "taxpayer_type": "general", "effective_from": "2026-05-01", "effective_to": "2026-04-01"}), "不能早于")
    err(client.post("/api/tax/taxpayer-periods", headers=admin, json={
        "taxpayer_type": "unknown", "effective_from": "2027-01-01"}), "未知")
    rows = check(client.get("/api/tax/taxpayer-periods", headers=admin))["rows"]
    assert len(rows) == 2
    ok("纳税人身份生效期间：小规模 2026-01-01~02-28、一般纳税人 2026-03-01 起；重叠/日期倒挂/非法身份拦截")

    meta = check(client.get("/api/trade/meta", headers=admin))
    assert meta["taxpayer_type"] == "general" and meta["default_tax_rate"] == 1300
    assert close(meta["small_scale_monthly_threshold"], 50000) and len(meta["taxpayer_periods"]) == 2
    ok("购销元数据：按当前日期（2026-12）生效身份为一般纳税人，默认税率 13%，回传身份期间与起征点")

    accounts = check(client.get("/api/accounts", headers=admin))
    accs = {a["code"]: a["id"] for a in accounts if a.get("is_leaf", True)}
    wh = check(client.post("/api/inventory/warehouses", headers=admin, json={"code": "WH01", "name": "主仓"}))
    cus = check(client.post("/api/partners", headers=admin, json={
        "ptype": "customer", "code": "C001", "name": "武汉小规模客户", "tax_rate": 300}))
    sup = check(client.post("/api/partners", headers=admin, json={
        "ptype": "supplier", "code": "S001", "name": "苏州一般纳税人供应商", "tax_rate": 1300}))
    item_a = check(client.post("/api/inventory/items", headers=admin, json={
        "code": "A001", "name": "智能模组", "category": "goods", "uom": "个",
        "tax_rate": 300, "valuation_method": "moving_avg"}))
    item_b = check(client.post("/api/inventory/items", headers=admin, json={
        "code": "B001", "name": "工业传感器", "category": "goods", "uom": "个",
        "tax_rate": 300, "valuation_method": "moving_avg"}))
    item_c = check(client.post("/api/inventory/items", headers=admin, json={
        "code": "C001", "name": "电子元件", "category": "goods", "uom": "个",
        "tax_rate": 1300, "valuation_method": "moving_avg"}))

    def stock_in(item_id, vdate, qty, amount, lot_code=""):
        e = check(client.post("/api/inventory/entries", headers=admin, json={
            "purpose": "other_in", "vdate": vdate, "warehouse_id": wh["id"],
            "offset_account_id": accs["2202"],
            "lines": [{"item_id": item_id, "qty": qty, "amount": amount, "lot_code": lot_code}],
        }))
        e = check(client.post(f"/api/inventory/entries/{e['id']}/submit", headers=admin))
        audit(e["voucher_id"])
        return e

    stock_in(item_a["id"], "2026-01-03", 100, 5000)   # 50 元/个
    stock_in(item_b["id"], "2026-02-03", 200, 20000)  # 100 元/个
    stock_in(item_c["id"], "2026-03-03", 50, 3000)    # 60 元/个
    ok("期初库存：A 100@50（1 月）、B 200@100（2 月）、C 50@60（3 月），凭证均已审核")

    # ------------------------------------------------------------------ 2. 1 月小规模：销售 + 起征点免征
    inv1 = check(client.post("/api/trade/invoices", headers=admin, json={
        "kind": "sales", "vdate": "2026-01-15", "partner_id": cus["id"], "warehouse_id": wh["id"],
        "note": "1 月小规模销售",
        "lines": [{"item_id": item_a["id"], "qty": 10, "unit_price": 100, "tax_rate": 300}],
    }))
    inv1 = check(client.post(f"/api/trade/invoices/{inv1['id']}/submit", headers=admin))
    assert close(inv1["totals"]["net"], 1000) and close(inv1["totals"]["tax"], 30) and close(inv1["totals"]["gross"], 1030)
    v, m = voucher_acc(client, admin, inv1["voucher_id"])
    assert m["1122"] == (1030.0, 0.0) and m["5001.01"] == (0.0, 1000.0) and m["2221.18"] == (0.0, 30.0), m
    assert "2221.01.02" not in m
    ok("按业务日期匹配为小规模：1 月销售发票 1000 + 简易计税 30 = 应收 1030（使用 2221.18，非 2221.01.02）")

    auto1 = check(client.get(f"/api/trade/entries/{inv1['ref_entry_id']}", headers=admin))
    assert auto1["purpose"] == "sales_out" and auto1["status"] == "submitted"
    _, m_auto = voucher_acc(client, admin, auto1["voucher_id"])
    assert m_auto["5401"] == (500.0, 0.0) and m_auto["1405.01"] == (0.0, 500.0), m_auto
    audit(auto1["voucher_id"])
    audit(inv1["voucher_id"])

    vb1 = check(client.get("/api/vat/book", headers=admin, params={"period": "2026-01"}))
    assert vb1["taxpayer_type"] == "small_scale"
    assert close(vb1["total_sales"], 1000) and close(vb1["output_tax"], 30) and close(vb1["threshold"], 50000)
    assert close(vb1["exempt_amount"], 30) and close(vb1["payable"], 0) and close(vb1["input_tax"], 0)
    assert vb1["output_by_rate"][0]["rate"] == 300 and close(vb1["output_by_rate"][0]["sales"], 1000)
    chk1 = check(client.get("/api/vat/check", headers=admin, params={"period": "2026-01"}))
    assert chk1["taxpayer_type"] == "small_scale" and chk1["balanced"] is True
    assert any("免征增值税" in i["msg"] for i in chk1["issues"])
    decl1 = check(client.get("/api/vat/declaration", headers=admin, params={"period": "2026-01"}))
    assert decl1["taxpayer_type"] == "small_scale" and decl1["small_scale"] is not None
    assert close(decl1["small_scale"]["exempt_amount"], 30) and close(decl1["small_scale"]["threshold"], 50000)
    ok("小规模增值税台账：销售额 1000 ≤ 起征点 50000，免征 30，应纳税额 0；台账/自检/申报底稿返回小规模口径")

    vb1_put = check(client.put("/api/vat/book", headers=admin, params={"period": "2026-01"}, json={
        "adjust_output_tax": 0, "adjust_input_tax": 0, "adjust_note": "", "paid_tax": 0, "confirmed": True,
    }))
    assert vb1_put["ok"] is True
    # 收付款自动核销：先付 400
    pay1 = check(client.post("/api/trade/payments", headers=admin, json={
        "kind": "sales", "vdate": "2026-01-20", "invoice_id": inv1["id"],
        "account_id": accs["1002.01"], "amount": 400, "note": "部分收款",
    }))
    pay1 = check(client.post(f"/api/trade/payments/{pay1['id']}/submit", headers=admin))
    audit(pay1["voucher_id"])
    led = check(client.get("/api/partners/ledger", headers=admin, params={"period": "2026-01", "ptype": "customer"}))
    row = next(r for r in led["rows"] if r["name"] == "武汉小规模客户")
    open_item = next(i for i in row["items"] if i["direction"] == "open")
    assert close(open_item["open_amount"], 1030) and close(open_item["settled"], 400) and close(open_item["remain"], 630)
    assert close(row["balance"], 630)
    ok("收款 400 提交后自动核销原发票挂账行：已核销 400、未核销 630，往来余额 630")

    # FIFO 自动核销不得重复核销已被收付款占用的挂账/收款行
    fifo = check(client.post("/api/partners/settle", headers=admin, params={"period": "2026-01", "ptype": "customer"}))
    assert fifo["created"] == 0 and close(fifo["amount"], 0), fifo
    ok("FIFO 自动核销兼容既有核销记录：不重复核销收付款已占用的 400")

    # 收款单取消：已审核拦截 → 反审核后取消 → 自动核销清理
    err(client.post(f"/api/trade/payments/{pay1['id']}/cancel", headers=admin), "反审核")
    unaudit(pay1["voucher_id"])
    cancelled = check(client.post(f"/api/trade/payments/{pay1['id']}/cancel", headers=admin))
    assert cancelled["status"] == "cancelled"
    led = check(client.get("/api/partners/ledger", headers=admin, params={"period": "2026-01", "ptype": "customer"}))
    row = next(r for r in led["rows"] if r["name"] == "武汉小规模客户")
    open_item = next(i for i in row["items"] if i["direction"] == "open")
    assert close(open_item["settled"], 0) and close(open_item["remain"], 1030) and close(row["balance"], 1030)
    ok("取消收款单：已审核先拦截，反审核后取消并清除对应核销记录，往来恢复未核销 1030")

    # 结转免征增值税 + 结账守卫
    summary = check(client.get("/api/periods/2026-01/closing-summary", headers=admin))
    card = next(c for c in summary["cards"] if c["key"] == "vat_exempt")
    assert close(card["amount"], 30) and card["can_generate"] is True
    err(client.post("/api/periods/2026-01/close", headers=admin), "免征增值税")
    exv = check(client.post("/api/periods/2026-01/exempt-vat", headers=admin))
    assert close(exv["amount"], 30)
    _, m = voucher_acc(client, admin, exv["voucher_id"])
    assert m["2221.18"] == (30.0, 0.0) and m["5301"] == (0.0, 30.0), m
    err(client.post("/api/periods/2026-01/exempt-vat", headers=admin), "已生成过")
    audit(exv["voucher_id"])
    vb1 = check(client.get("/api/vat/book", headers=admin, params={"period": "2026-01"}))
    assert close(vb1["exempt_amount"], 30) and close(vb1["payable"], 0)
    summary = check(client.get("/api/periods/2026-01/closing-summary", headers=admin))
    card = next(c for c in summary["cards"] if c["key"] == "vat_exempt")
    assert card["status"] == "audited" and card["voucher"] and card["can_generate"] is False
    ok("期末结账守卫：未生成免征凭证时拒绝结账；生成 借 2221.18 30 / 贷 5301 营业外收入 30 并审核后不再重复")

    # ------------------------------------------------------------------ 3. 红字发票（销售 · 小规模）
    red0 = check(client.post(f"/api/trade/invoices/{inv1['id']}/red-invoice", headers=admin, json={}))
    assert red0["doc_no"].startswith("SRI-202601-") and red0["status"] == "draft"
    err(client.put(f"/api/trade/red-invoices/{red0['id']}", headers=admin, json={
        "lines": [{"source_line_id": red0["lines"][0]["source_line_id"], "amount": 2000}]}), "超过")
    err(client.put(f"/api/trade/red-invoices/{red0['id']}", headers=admin, json={
        "lines": [{"source_line_id": red0["lines"][0]["source_line_id"], "amount": 0}]}), "大于 0")
    red = check(client.post(f"/api/trade/red-invoices/{red0['id']}/submit", headers=admin))
    assert red["status"] == "submitted"
    assert close(red["totals"]["net"], 1000) and close(red["totals"]["tax"], 30) and close(red["totals"]["gross"], 1030)
    v_red, m = voucher_acc(client, admin, red["voucher_id"])
    assert m["5001.01"] == (1000.0, 0.0) and m["2221.18"] == (30.0, 0.0) and m["1122"] == (0.0, 1030.0), m
    assert any(l["account_code"] == "1122" and l["aux_name"] == "武汉小规模客户" for l in v_red["lines"])
    assert any(l["account_code"] == "2221.18" and l["tax_rate"] == 300 for l in v_red["lines"])
    ok("销售红字发票（小规模）：借 收入 1000 + 借 简易计税 30 / 贷 应收 1030，原发票行税率带出")

    audit(red["voucher_id"])
    led = check(client.get("/api/partners/ledger", headers=admin, params={"period": "2026-01", "ptype": "customer"}))
    assert all(r["name"] != "武汉小规模客户" for r in led["rows"]), led["rows"]
    unaudit(inv1["voucher_id"])
    err(client.post(f"/api/trade/invoices/{inv1['id']}/cancel", headers=admin), "红字发票")
    audit(inv1["voucher_id"])
    ok("红字发票提交并审核后自动核销原挂账 1030（往来余额清零）；原发票存在红字发票时禁止取消")

    err(client.post(f"/api/trade/invoices/{inv1['id']}/red-invoice", headers=admin, json={}), "全部红冲")
    ok("红冲上限校验：原发票已全部红冲后再次下推被拦截；超原行金额/零金额被拦截")

    # 取消红字发票：已审核拦截 → 反审核后取消 → 核销恢复
    err(client.post(f"/api/trade/red-invoices/{red['id']}/cancel", headers=admin), "已审核")
    unaudit(red["voucher_id"])
    rcan = check(client.post(f"/api/trade/red-invoices/{red['id']}/cancel", headers=admin))
    assert rcan["status"] == "cancelled"
    led = check(client.get("/api/partners/ledger", headers=admin, params={"period": "2026-01", "ptype": "customer"}))
    row = next(r for r in led["rows"] if r["name"] == "武汉小规模客户")
    open_item = next(i for i in row["items"] if i["direction"] == "open")
    assert close(open_item["settled"], 0) and close(open_item["remain"], 1030)
    ok("取消红字发票：凭证已审核先拦截；反审核后取消，对应核销记录清理、往来恢复未核销 1030")

    # 重新下推并提交红字发票，保持最终核销状态
    red2 = check(client.post(f"/api/trade/invoices/{inv1['id']}/red-invoice", headers=admin, json={}))
    red2 = check(client.post(f"/api/trade/red-invoices/{red2['id']}/submit", headers=admin))
    audit(red2["voucher_id"])
    red_list = check(client.get("/api/trade/red-invoices", headers=admin, params={"kind": "sales"}))["rows"]
    assert len(red_list) == 2 and {r["status"] for r in red_list} == {"submitted", "cancelled"}
    ok("重新下推红字发票并提交审核；红字发票列表区分已提交与已取消")

    # 1 月全部凭证审核后结账：免征凭证已审核，结账应成功并推进当前期间到 2026-02
    audit_all("2026-01")
    closed_jan = check(client.post("/api/periods/2026-01/close", headers=admin))
    assert closed_jan["ok"] is True and closed_jan["status"] == "closed", closed_jan
    my = check(client.get("/api/periods", headers=admin))
    periods = my.get("rows", my) if isinstance(my, dict) else my
    jan_row = next(p for p in periods if p["code"] == "2026-01")
    assert jan_row["status"] == "closed"
    ok("1 月结账成功（免征凭证已审核、存货勾稽通过，自动结转损益并锁定期间）")

    # ------------------------------------------------------------------ 4. 2 月小规模：超起征点 → 简易计税缴纳
    inv2 = check(client.post("/api/trade/invoices", headers=admin, json={
        "kind": "sales", "vdate": "2026-02-15", "partner_id": cus["id"], "warehouse_id": wh["id"],
        "note": "2 月小规模销售（超起征点）",
        "lines": [{"item_id": item_b["id"], "qty": 100, "unit_price": 600, "tax_rate": 300}],
    }))
    inv2 = check(client.post(f"/api/trade/invoices/{inv2['id']}/submit", headers=admin))
    assert close(inv2["totals"]["net"], 60000) and close(inv2["totals"]["tax"], 1800) and close(inv2["totals"]["gross"], 61800)
    v, m = voucher_acc(client, admin, inv2["voucher_id"])
    assert m["1122"] == (61800.0, 0.0) and m["5001.01"] == (0.0, 60000.0) and m["2221.18"] == (0.0, 1800.0), m
    auto2 = check(client.get(f"/api/trade/entries/{inv2['ref_entry_id']}", headers=admin))
    audit(auto2["voucher_id"])
    audit(inv2["voucher_id"])
    vb2 = check(client.get("/api/vat/book", headers=admin, params={"period": "2026-02"}))
    assert vb2["taxpayer_type"] == "small_scale"
    assert close(vb2["total_sales"], 60000) and close(vb2["output_tax"], 1800)
    assert close(vb2["exempt_amount"], 0) and close(vb2["payable"], 1800)
    chk2 = check(client.get("/api/vat/check", headers=admin, params={"period": "2026-02"}))
    assert any("超过月起征点" in i["msg"] for i in chk2["issues"])
    ok("2 月小规模销售额 60000 > 起征点 50000：不享受免征，应纳增值税 1800（收入 60000 + 简易计税 1800）")

    summary2 = check(client.get("/api/periods/2026-02/closing-summary", headers=admin))
    ex_card = next(c for c in summary2["cards"] if c["key"] == "vat_exempt")
    assert close(ex_card["amount"], 0) and ex_card["can_generate"] is False
    tr_card = next(c for c in summary2["cards"] if c["key"] == "vat_transfer")
    assert close(tr_card["amount"], 1800) and tr_card["can_generate"] is True
    tr = check(client.post("/api/periods/2026-02/transfer-vat", headers=admin))
    assert close(tr["amount"], 1800)
    _, m = voucher_acc(client, admin, tr["voucher_id"])
    assert m["2221.18"] == (1800.0, 0.0) and m["2221.02"] == (0.0, 1800.0), m
    err(client.post("/api/periods/2026-02/transfer-vat", headers=admin), "已生成过")
    audit(tr["voucher_id"])
    vb2 = check(client.get("/api/vat/book", headers=admin, params={"period": "2026-02"}))
    assert close(vb2["payable"], 1800) and close(vb2["exempt_amount"], 0)
    tbl = check(client.get("/api/vat/table", headers=admin, params={"year": 2026}))
    row_feb = next(r for r in tbl["rows"] if r["period"] == "2026-02")
    assert row_feb["taxpayer_type"] == "small_scale" and close(row_feb["exempt"], 0) and close(row_feb["payable"], 1800)
    assert "exempt" in tbl["total"]
    ok("2 月期末：无免征卡片；结转未交增值税 借 2221.18 1800 / 贷 2221.02 1800；年度台账含小规模/免征字段")

    # ------------------------------------------------------------------ 5. 3 月一般纳税人：采购发票 + 采购红字（进项转出）
    pinv = check(client.post("/api/trade/invoices", headers=admin, json={
        "kind": "purchase", "vdate": "2026-03-10", "partner_id": sup["id"], "warehouse_id": wh["id"],
        "note": "3 月一般纳税人采购",
        "lines": [{"item_id": item_c["id"], "qty": 10, "unit_price": 100, "tax_rate": 1300}],
    }))
    pinv = check(client.post(f"/api/trade/invoices/{pinv['id']}/submit", headers=admin))
    assert close(pinv["totals"]["net"], 1000) and close(pinv["totals"]["tax"], 130) and close(pinv["totals"]["gross"], 1130)
    v, m = voucher_acc(client, admin, pinv["voucher_id"])
    assert m["2202"] == (1000.0, 1130.0) and m["2221.01.01"] == (130.0, 0.0), m
    assert "2221.18" not in m
    auto3 = check(client.get(f"/api/trade/entries/{pinv['ref_entry_id']}", headers=admin))
    _, m_auto3 = voucher_acc(client, admin, auto3["voucher_id"])
    assert m_auto3["1405.01"] == (1000.0, 0.0) and m_auto3["2202"] == (0.0, 1000.0), m_auto3
    audit(auto3["voucher_id"])
    audit(pinv["voucher_id"])
    ok("按业务日期匹配为一般纳税人：3 月采购发票冲暂估 1000 + 进项税 130 / 应付 1130；自动入库凭证 借库存 1000 / 贷暂估 1000")

    pred0 = check(client.post(f"/api/trade/invoices/{pinv['id']}/red-invoice", headers=admin, json={}))
    assert pred0["doc_no"].startswith("PRI-202603-")
    pred = check(client.put(f"/api/trade/red-invoices/{pred0['id']}", headers=admin, json={
        "lines": [{"source_line_id": pred0["lines"][0]["source_line_id"], "amount": 500}],
    }))
    assert close(pred["totals"]["net"], 500) and close(pred["totals"]["tax"], 65) and close(pred["totals"]["gross"], 565)
    pred = check(client.post(f"/api/trade/red-invoices/{pred['id']}/submit", headers=admin))
    v_pred, m = voucher_acc(client, admin, pred["voucher_id"])
    assert m["2202"] == (565.0, 0.0) and m["1404"] == (0.0, 500.0) and m["2221.01.03"] == (0.0, 65.0), m
    assert any(l["account_code"] == "2202" and l["aux_name"] == "苏州一般纳税人供应商" for l in v_pred["lines"])
    audit(pred["voucher_id"])
    led = check(client.get("/api/partners/ledger", headers=admin, params={"period": "2026-03", "ptype": "supplier"}))
    row = next(r for r in led["rows"] if r["name"] == "苏州一般纳税人供应商")
    open_items = [i for i in row["items"] if i["direction"] == "open"]
    open_item = next(i for i in open_items if close(i["open_amount"], 1130))
    assert close(open_item["settled"], 565) and close(open_item["remain"], 565)
    assert close(row["balance"], 565)
    ok("采购红字发票（一般纳税人）红冲 500：借 应付 565 / 贷 1404 500 + 贷 进项税转出 65；自动核销应付 565")

    pred_rem = check(client.post(f"/api/trade/invoices/{pinv['id']}/red-invoice", headers=admin, json={}))
    assert close(pred_rem["lines"][0]["amount"], 500)
    err(client.put(f"/api/trade/red-invoices/{pred_rem['id']}", headers=admin, json={
        "lines": [{"source_line_id": pred_rem["lines"][0]["source_line_id"], "amount": 600}]}), "超过")
    ok("采购红字剩余可红冲 500（1000 - 已红冲 500）；再次修改超额被拒")

    # 删除草稿红字
    deleted = check(client.delete(f"/api/trade/red-invoices/{pred_rem['id']}", headers=admin))
    assert deleted["ok"] is True
    ok("草稿红字发票可删除")

    vb3 = check(client.get("/api/vat/book", headers=admin, params={"period": "2026-03"}))
    assert vb3["taxpayer_type"] == "general"
    assert close(vb3["input_tax"], 130) and close(vb3["transfer_out"], 65)
    assert close(vb3["deductible"], 65) and close(vb3["closing_credit"], 65) and close(vb3["payable"], 0)
    assert close(vb3["exempt_amount"], 0) and close(vb3["threshold"], 0)
    chk3 = check(client.get("/api/vat/check", headers=admin, params={"period": "2026-03"}))
    assert chk3["taxpayer_type"] == "general" and chk3["balanced"] is True
    ok("一般纳税人 3 月增值税台账保持原口径：进项 130 - 进项转出 65 = 可抵扣 65，期末留抵 65，应纳税额 0")

    # ------------------------------------------------------------------ 6. 最终勾稽
    audit_all("2026-01")
    audit_all("2026-02")
    audit_all("2026-03")
    for period in ("2026-01", "2026-02", "2026-03"):
        rec = check(client.get("/api/inventory/reconcile", headers=admin, params={"period": period}))
        assert rec["ok"] is True, (period, rec)
    ok("1-3 月全部凭证审核后，各期存货台账 = 总账勾稽通过")

    # DELETE /partners/settle 必须命中清空核销接口，而不是被 /partners/{pid} 遮挡
    cleared = check(client.delete("/api/partners/settle", headers=admin, params={"period": "2026-03"}))
    assert isinstance(cleared.get("removed"), int), cleared
    ok("清空自动核销记录接口可正常访问（不再被 DELETE /partners/{pid} 抢占导致 422）")

    print(f"\nP5 税务融合与往来核销测试全部通过：{PASSED} 项检查")