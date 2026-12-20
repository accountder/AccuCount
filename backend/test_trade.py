"""P3 购销链端到端测试：订单→入库/发货→发票→收付款→退货，一般纳税人与小规模纳税人。

覆盖：
1. 一般纳税人采购链：采购订单下推入库（暂估应付）→ 下推发票（冲暂估 + 进项税 + 价差）→ 部分/全额付款
2. 一般纳税人销售链：销售订单下推发货（结转成本）→ 下推发票（应收 + 收入 + 销项税）→ 收款
3. 开票即出库合并模式：发票提交自动生成并提交销售出库，成本由计价引擎计算
4. 销售退货：收入/销项/应收红冲 + 库存回库冲成本；采购退货：冲应付 + 进项转出 + 价差
5. 小规模纳税人：采购成本价税合计入账、不抵进项；销售按征收率进 2221.18 简易计税
6. 个别计价批次必填校验；最终全部凭证审核后存货勾稽通过
7. 取消与反审核保护：已审核凭证拦截取消；部分开票/退货数量上限校验
"""
import os
import tempfile

os.environ["ACCUCOUNT_DATA"] = tempfile.mkdtemp(prefix="accucount-trade-")
os.environ.pop("ACCUCOUNT_DB_URL", None)
os.environ.pop("CNERP_DB_URL", None)
os.environ.pop("CNERP_DATA", None)

from fastapi.testclient import TestClient
from sqlalchemy import update as sa_update

from app.db import SessionLocal
from app.main import app
from app.models_trade import TradeOrderLine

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
        return check(client.post(f"/api/vouchers/{vid}/audit", headers=admin))

    def audit_entry(obj, key="voucher_id"):
        if obj.get(key):
            audit(obj[key])

    # ------------------------------------------------------------------ 基础档案
    check(client.put("/api/company", headers=admin, json={"taxpayer_type": "general"}))
    meta = check(client.get("/api/inventory/meta", headers=admin))
    accs = {a["code"]: a["id"] for a in meta["accounts"]}
    wh = check(client.post("/api/inventory/warehouses", headers=admin, json={"code": "WH01", "name": "主仓"}))

    sup1 = check(client.post("/api/partners", headers=admin, json={
        "ptype": "supplier", "code": "S001", "name": "东莞立讯精密", "tax_rate": 1300}))
    cus1 = check(client.post("/api/partners", headers=admin, json={
        "ptype": "customer", "code": "C001", "name": "深圳蓝海通讯", "tax_rate": 1300}))
    sup2 = check(client.post("/api/partners", headers=admin, json={
        "ptype": "supplier", "code": "S002", "name": "小规模供应商", "tax_rate": 300}))
    cus2 = check(client.post("/api/partners", headers=admin, json={
        "ptype": "customer", "code": "C002", "name": "小规模客户", "tax_rate": 300}))

    item_a = check(client.post("/api/inventory/items", headers=admin, json={
        "code": "I001", "name": "智能模组A", "category": "goods", "uom": "个",
        "tax_rate": 1300, "valuation_method": "moving_avg"}))
    item_lot = check(client.post("/api/inventory/items", headers=admin, json={
        "code": "I002", "name": "批次定制件", "category": "goods", "uom": "件",
        "tax_rate": 1300, "valuation_method": "specific"}))
    item_s = check(client.post("/api/inventory/items", headers=admin, json={
        "code": "I003", "name": "小规模商品B", "category": "goods", "uom": "件",
        "tax_rate": 300, "valuation_method": "moving_avg"}))

    tmeta = check(client.get("/api/trade/meta", headers=admin))
    assert tmeta["taxpayer_type"] == "general"
    check(client.get("/api/trade/meta", headers=admin))
    ok("购销元数据：一般纳税人、档案与税率列表")

    # 库存接口不能直接新建购销库存单
    err(client.post("/api/inventory/entries", headers=admin, json={
        "purpose": "purchase_in", "vdate": "2026-01-05", "warehouse_id": wh["id"],
        "offset_account_id": accs["2202"], "lines": [{"item_id": item_a["id"], "qty": 1, "amount": 100}],
    }), "购销")
    ok("库存接口拦截直接新建采购入库单")

    # ------------------------------------------------------------------ 1. 采购订单 → 入库 → 发票 → 付款（一般纳税人）
    po = check(client.post("/api/trade/orders?kind=purchase", headers=admin, json={
        "vdate": "2026-01-05", "partner_id": sup1["id"], "note": "1月采购订单",
        "lines": [{"item_id": item_a["id"], "qty": 10, "unit_price": 100, "tax_rate": 1300}],
    }))
    assert po["doc_no"].startswith("PO-202601-") and po["status"] == "draft"
    assert close(po["totals"]["net"], 1000) and close(po["totals"]["tax"], 130)
    po = check(client.post(f"/api/trade/orders/{po['id']}/submit", headers=admin))
    assert po["status"] == "submitted"
    ok("采购订单：创建、金额税额计算、提交")

    receipt = check(client.post(f"/api/trade/orders/{po['id']}/push", headers=admin, json={
        "warehouse_id": wh["id"], "vdate": "2026-01-06"}))
    assert receipt["purpose"] == "purchase_in" and receipt["status"] == "draft"
    assert receipt["order_doc_no"] == po["doc_no"]
    assert close(receipt["lines"][0]["qty"], 10) and close(receipt["lines"][0]["cost_amount"], 1000)
    # 草稿入库单修改（改数量）后再改回，验证编辑
    receipt = check(client.put(f"/api/trade/entries/{receipt['id']}", headers=admin, json={
        "lines": [{"item_id": item_a["id"], "qty": 10, "unit_price": 100, "tax_rate": 1300,
                   "source_line_id": receipt["lines"][0]["source_line_id"]}],
    }))
    receipt = check(client.post(f"/api/trade/entries/{receipt['id']}/submit", headers=admin))
    assert receipt["status"] == "submitted"
    v, m = voucher_acc(client, admin, receipt["voucher_id"])
    assert m["1405.01"] == (1000.0, 0.0) and m["2202"] == (0.0, 1000.0), m
    assert any(l["account_code"] == "2202" and l["aux_name"] == "东莞立讯精密" for l in v["lines"])
    audit(receipt["voucher_id"])
    ok("采购入库（暂估）：下推带出订单数量/单价，提交生成 借存货 1000 / 贷应付-暂估 1000（供应商辅助核算）")

    inv1 = check(client.post(f"/api/trade/entries/{receipt['id']}/invoice", headers=admin,
                             json={"vdate": "2026-01-07"}))
    assert inv1["doc_no"].startswith("PI-202601-") and inv1["status"] == "draft"
    assert inv1["auto_entry"] is False
    assert close(inv1["totals"]["net"], 1000) and close(inv1["totals"]["tax"], 130)
    # 发票单价改为 105，产生 50 元价差
    inv1 = check(client.put(f"/api/trade/invoices/{inv1['id']}", headers=admin, json={
        "lines": [{"item_id": item_a["id"], "qty": 10, "unit_price": 105, "tax_rate": 1300,
                   "source_line_id": receipt["lines"][0]["id"]}],
    }))
    assert close(inv1["totals"]["net"], 1050) and close(inv1["totals"]["tax"], 136.5)
    inv1 = check(client.post(f"/api/trade/invoices/{inv1['id']}/submit", headers=admin))
    assert inv1["status"] == "submitted"
    v, m = voucher_acc(client, admin, inv1["voucher_id"])
    assert m["2202"] == (1000.0, 1186.5), m
    assert m["1404"] == (50.0, 0.0), m
    assert m["2221.01.01"] == (136.5, 0.0), m
    assert any(l["account_code"] == "2221.01.01" and l["tax_rate"] == 1300 for l in v["lines"])
    audit(inv1["voucher_id"])
    ok("采购发票：冲暂估 1000 + 价差 50 进材料成本差异 + 进项税 136.50 / 应付 1186.50，带税率")

    # 订单完成进度
    po_view = check(client.get("/api/trade/orders", headers=admin))["rows"][0]
    assert close(po_view["lines"][0]["done_qty"], 10) and close(po_view["lines"][0]["remain_qty"], 0)
    err(client.post(f"/api/trade/orders/{po['id']}/push", headers=admin, json={"warehouse_id": wh["id"]}),
        "全部")
    ok("订单进度：已入库 10 / 剩余 0，不能重复下推")

    # 部分付款 500，再付剩余 686.50
    pay1 = check(client.post("/api/trade/payments", headers=admin, json={
        "kind": "purchase", "vdate": "2026-01-08", "invoice_id": inv1["id"],
        "account_id": accs["1002.01"], "amount": 500, "note": "首付款",
    }))
    assert pay1["doc_no"].startswith("PP-202601-") and pay1["status"] == "draft"
    pay1 = check(client.post(f"/api/trade/payments/{pay1['id']}/submit", headers=admin))
    v, m = voucher_acc(client, admin, pay1["voucher_id"])
    assert m["2202"] == (500.0, 0.0) and m["1002.01"] == (0.0, 500.0), m
    audit(pay1["voucher_id"])
    inv1_view = check(client.get(f"/api/trade/invoices/{inv1['id']}", headers=admin))
    assert inv1_view["payment_status"] == "partial" and close(inv1_view["unpaid_amount"], 686.5)
    err(client.post("/api/trade/payments", headers=admin, json={
        "kind": "purchase", "vdate": "2026-01-09", "invoice_id": inv1["id"],
        "account_id": accs["1002.01"], "amount": 700,
    }), "超过")
    pay2 = check(client.post("/api/trade/payments", headers=admin, json={
        "kind": "purchase", "vdate": "2026-01-09", "invoice_id": inv1["id"],
        "account_id": accs["1002.01"], "amount": 686.5,
    }))
    pay2 = check(client.post(f"/api/trade/payments/{pay2['id']}/submit", headers=admin))
    audit(pay2["voucher_id"])
    inv1_view = check(client.get(f"/api/trade/invoices/{inv1['id']}", headers=admin))
    assert inv1_view["payment_status"] == "paid" and close(inv1_view["unpaid_amount"], 0)
    ok("付款单：部分付款→部分结清，超付拦截，付清后状态已结清；凭证 借应付 / 贷银行")

    # 已审核凭证取消保护
    err(client.post(f"/api/trade/payments/{pay1['id']}/cancel", headers=admin), "反审核")
    err(client.post(f"/api/trade/invoices/{inv1['id']}/cancel", headers=admin), "反审核")
    ok("取消保护：已审核凭证关联单据取消被拦截并提示先反审核")

    # ------------------------------------------------------------------ 2. 销售订单 → 发货 → 发票 → 收款（一般纳税人）
    so = check(client.post("/api/trade/orders?kind=sales", headers=admin, json={
        "vdate": "2026-01-10", "partner_id": cus1["id"], "note": "1月销售订单",
        "lines": [{"item_id": item_a["id"], "qty": 4, "unit_price": 200, "tax_rate": 1300}],
    }))
    assert so["doc_no"].startswith("SO-202601-")
    so = check(client.post(f"/api/trade/orders/{so['id']}/submit", headers=admin))
    delivery = check(client.post(f"/api/trade/orders/{so['id']}/push", headers=admin, json={
        "warehouse_id": wh["id"], "vdate": "2026-01-10"}))
    assert delivery["purpose"] == "sales_out" and delivery["status"] == "draft"
    delivery = check(client.post(f"/api/trade/entries/{delivery['id']}/submit", headers=admin))
    v, m = voucher_acc(client, admin, delivery["voucher_id"])
    assert m["5401"] == (400.0, 0.0) and m["1405.01"] == (0.0, 400.0), m
    audit(delivery["voucher_id"])
    ok("销售发货：移动加权重放按 100 元/个结转成本，凭证 借主营业务成本 400 / 贷库存商品 400")

    sinv = check(client.post(f"/api/trade/entries/{delivery['id']}/invoice", headers=admin,
                             json={"vdate": "2026-01-10"}))
    assert sinv["doc_no"].startswith("SI-202601-")
    sinv = check(client.post(f"/api/trade/invoices/{sinv['id']}/submit", headers=admin))
    v, m = voucher_acc(client, admin, sinv["voucher_id"])
    assert m["1122"] == (904.0, 0.0) and m["5001.01"] == (0.0, 800.0) and m["2221.01.02"] == (0.0, 104.0), m
    assert any(l["account_code"] == "1122" and l["aux_name"] == "深圳蓝海通讯" for l in v["lines"])
    assert any(l["account_code"] == "2221.01.02" and l["tax_rate"] == 1300 for l in v["lines"])
    audit(sinv["voucher_id"])
    ok("销售发票：借应收 904（客户辅助核算）/ 贷收入 800 + 销项税 104（带税率）")

    recv = check(client.post("/api/trade/payments", headers=admin, json={
        "kind": "sales", "vdate": "2026-01-11", "invoice_id": sinv["id"],
        "account_id": accs["1002.01"], "amount": 904,
    }))
    recv = check(client.post(f"/api/trade/payments/{recv['id']}/submit", headers=admin))
    v, m = voucher_acc(client, admin, recv["voucher_id"])
    assert m["1002.01"] == (904.0, 0.0) and m["1122"] == (0.0, 904.0), m
    audit(recv["voucher_id"])
    ok("收款单：借银行 904 / 贷应收 904（客户辅助核算）")

    # 部分开票测试：再次下推发票应报已全部开票
    err(client.post(f"/api/trade/entries/{delivery['id']}/invoice", headers=admin, json={}), "全部开票")
    ok("发货单已全部开票后再次下推被拦截")

    # ------------------------------------------------------------------ 3. 开票即出库合并模式
    inv2 = check(client.post("/api/trade/invoices", headers=admin, json={
        "kind": "sales", "vdate": "2026-01-12", "partner_id": cus1["id"],
        "warehouse_id": wh["id"], "note": "开票即出库",
        "lines": [{"item_id": item_a["id"], "qty": 2, "unit_price": 250, "tax_rate": 1300}],
    }))
    assert inv2["ref_entry_id"] is None and inv2["auto_entry"] is True and inv2["status"] == "draft"
    inv2 = check(client.post(f"/api/trade/invoices/{inv2['id']}/submit", headers=admin))
    assert inv2["ref_entry_id"] and inv2["auto_entry"] is True
    auto_entry = check(client.get(f"/api/trade/entries/{inv2['ref_entry_id']}", headers=admin))
    assert auto_entry["purpose"] == "sales_out" and auto_entry["status"] == "submitted"
    v, m = voucher_acc(client, admin, auto_entry["voucher_id"])
    assert m["5401"] == (200.0, 0.0) and m["1405.01"] == (0.0, 200.0), m
    v, m = voucher_acc(client, admin, inv2["voucher_id"])
    assert m["1122"] == (565.0, 0.0) and m["5001.01"] == (0.0, 500.0) and m["2221.01.02"] == (0.0, 65.0), m
    audit(auto_entry["voucher_id"])
    audit(inv2["voucher_id"])
    ok("开票即出库：一次提交自动生成并提交销售出库（成本 200）+ 收入 500 / 销项 65 / 应收 565")

    # ------------------------------------------------------------------ 4. 销售退货
    err(client.post(f"/api/trade/returns", headers=admin, json={
        "kind": "sales", "vdate": "2026-01-13", "ref_entry_id": auto_entry["id"],
        "lines": [{"source_line_id": auto_entry["lines"][0]["id"], "qty": 3}],
    }), "超过")
    sret = check(client.post(f"/api/trade/entries/{auto_entry['id']}/return", headers=admin, json={
        "vdate": "2026-01-13", "note": "客户退 1 件"}))
    assert sret["doc_no"].startswith("SRT-202601-") and sret["status"] == "draft"
    sret = check(client.put(f"/api/trade/returns/{sret['id']}", headers=admin, json={
        "lines": [{"source_line_id": auto_entry["lines"][0]["id"], "qty": 1}],
    }))
    sret = check(client.post(f"/api/trade/returns/{sret['id']}/submit", headers=admin))
    assert sret["status"] == "submitted" and sret["stock_entry_id"]
    # 回库成本凭证（库存单凭证）：借库存 100 / 贷主营业务成本 100
    sv, sm = voucher_acc(client, admin, sret["stock_voucher_id"])
    assert sm["1405.01"] == (100.0, 0.0) and sm["5401"] == (0.0, 100.0), sm
    rv, rm = voucher_acc(client, admin, sret["voucher_id"])
    assert rm["5001.01"] == (250.0, 0.0) and rm["2221.01.02"] == (32.5, 0.0) and rm["1122"] == (0.0, 282.5), rm
    audit(sret["stock_voucher_id"])
    audit(sret["voucher_id"])
    ok("销售退货：借库存 100 / 贷成本 100；借收入 250 + 借销项 32.50 / 贷应收 282.50")

    # 剩余可退 1 件：下推生成草稿后删除草稿，验证数量扣减与草稿删除
    ret_again = check(client.post(f"/api/trade/entries/{auto_entry['id']}/return", headers=admin, json={
        "vdate": "2026-01-14"}))
    assert close(ret_again["lines"][0]["qty"], 1)
    check(client.delete(f"/api/trade/returns/{ret_again['id']}", headers=admin))
    ok("退货数量扣减：已退 1 件后再下推仅剩 1 件，草稿退货单可删除")

    # ------------------------------------------------------------------ 5. 采购退货（先退 2 件）
    pret = check(client.post(f"/api/trade/entries/{receipt['id']}/return", headers=admin, json={
        "vdate": "2026-01-14", "note": "退供应商 2 件"}))
    pret = check(client.put(f"/api/trade/returns/{pret['id']}", headers=admin, json={
        "lines": [{"source_line_id": receipt["lines"][0]["id"], "qty": 2}],
    }))
    pret = check(client.post(f"/api/trade/returns/{pret['id']}/submit", headers=admin))
    assert pret["status"] == "submitted"
    # 库存出库凭证：借应付 200 / 贷库存 200（移动加权当前成本 100）
    sv, sm = voucher_acc(client, admin, pret["stock_voucher_id"])
    assert sm["2202"] == (200.0, 0.0) and sm["1405.01"] == (0.0, 200.0), sm
    # 补充凭证：借应付 26 / 贷进项转出 26（价差为 0）
    rv, rm = voucher_acc(client, admin, pret["voucher_id"])
    assert rm["2202"] == (26.0, 0.0) and rm["2221.01.03"] == (0.0, 26.0), rm
    audit(pret["stock_voucher_id"])
    audit(pret["voucher_id"])
    ok("采购退货：借应付 200 / 贷库存 200 + 借应付 26 / 贷进项税转出 26（带税率）")

    # ------------------------------------------------------------------ 6. 个别计价批次必填 + 成功链路
    err(client.post("/api/trade/entries", headers=admin, json={
        "purpose": "purchase_in", "vdate": "2026-01-15", "partner_id": sup1["id"],
        "warehouse_id": wh["id"], "lines": [{"item_id": item_lot["id"], "qty": 5, "unit_price": 50, "tax_rate": 1300}],
    }), "批次号")
    lot_rc = check(client.post("/api/trade/entries", headers=admin, json={
        "purpose": "purchase_in", "vdate": "2026-01-15", "partner_id": sup1["id"],
        "warehouse_id": wh["id"],
        "lines": [{"item_id": item_lot["id"], "qty": 5, "unit_price": 50, "tax_rate": 1300, "lot_code": "L001"}],
    }))
    lot_rc = check(client.post(f"/api/trade/entries/{lot_rc['id']}/submit", headers=admin))
    audit(lot_rc["voucher_id"])
    lot_inv = check(client.post(f"/api/trade/entries/{lot_rc['id']}/invoice", headers=admin))
    lot_inv = check(client.post(f"/api/trade/invoices/{lot_inv['id']}/submit", headers=admin))
    audit(lot_inv["voucher_id"])
    err(client.post("/api/trade/invoices", headers=admin, json={
        "kind": "sales", "vdate": "2026-01-16", "partner_id": cus1["id"], "warehouse_id": wh["id"],
        "lines": [{"item_id": item_lot["id"], "qty": 2, "unit_price": 80, "tax_rate": 1300}],
    }), "批次号")
    lot_si = check(client.post("/api/trade/invoices", headers=admin, json={
        "kind": "sales", "vdate": "2026-01-16", "partner_id": cus1["id"], "warehouse_id": wh["id"],
        "lines": [{"item_id": item_lot["id"], "qty": 2, "unit_price": 80, "tax_rate": 1300, "lot_code": "L001"}],
    }))
    lot_si = check(client.post(f"/api/trade/invoices/{lot_si['id']}/submit", headers=admin))
    lot_delivery = check(client.get(f"/api/trade/entries/{lot_si['ref_entry_id']}", headers=admin))
    audit(lot_delivery["voucher_id"])
    audit(lot_si["voucher_id"])
    lots = check(client.get("/api/inventory/lots", headers=admin, params={
        "item_id": item_lot["id"], "warehouse_id": wh["id"]}))
    assert any(r["lot_code"] == "L001" and close(r["qty"], 3) for r in lots["rows"]), lots
    ok("个别计价：采购入库/销售出库批次必填，批次结存 L001 剩 3 件")

    # ------------------------------------------------------------------ 勾稽（一般纳税人阶段）
    # 先把此刻所有草稿凭证之外的单据全部审核：上面已逐单审核
    rec = check(client.get("/api/inventory/reconcile", headers=admin, params={"period": "2026-01"}))
    assert rec["ok"], rec
    ok(f"一般纳税人阶段存货勾稽通过：台账 = 总账 {rec['total_stock']:.2f} 元")

    # ------------------------------------------------------------------ 7. 小规模纳税人
    check(client.put("/api/company", headers=admin, json={"taxpayer_type": "small_scale"}))
    tmeta = check(client.get("/api/trade/meta", headers=admin))
    assert tmeta["taxpayer_type"] == "small_scale" and tmeta["default_tax_rate"] == 300

    # 采购入库：价税合计入成本（10 × 100 × 1.03 = 1030）
    sr = check(client.post("/api/trade/entries", headers=admin, json={
        "purpose": "purchase_in", "vdate": "2026-01-17", "partner_id": sup2["id"],
        "warehouse_id": wh["id"],
        "lines": [{"item_id": item_s["id"], "qty": 10, "unit_price": 100, "tax_rate": 300}],
    }))
    assert close(sr["lines"][0]["cost_amount"], 1030)
    sr = check(client.post(f"/api/trade/entries/{sr['id']}/submit", headers=admin))
    v, m = voucher_acc(client, admin, sr["voucher_id"])
    assert m["1405.01"] == (1030.0, 0.0) and m["2202"] == (0.0, 1030.0), m
    audit(sr["voucher_id"])
    ok("小规模采购入库：成本按价税合计 1030 入账（借存货 1030 / 贷应付 1030）")

    sinv_s = check(client.post(f"/api/trade/entries/{sr['id']}/invoice", headers=admin,
                               json={"vdate": "2026-01-17"}))
    sinv_s = check(client.post(f"/api/trade/invoices/{sinv_s['id']}/submit", headers=admin))
    v, m = voucher_acc(client, admin, sinv_s["voucher_id"])
    assert "2221.01.01" not in m, m
    assert m["2202"] == (1030.0, 1030.0), m   # 冲暂估 1030 / 确认应付 1030
    audit(sinv_s["voucher_id"])
    ok("小规模采购发票：不记进项税，冲暂估 1030 / 应付价税合计 1030")

    # 小规模销售：开票即出库 4 × 150，征收率 3% → 收入 600 / 税 18 / 应收 618；成本 4×103=412
    ssi = check(client.post("/api/trade/invoices", headers=admin, json={
        "kind": "sales", "vdate": "2026-01-18", "partner_id": cus2["id"], "warehouse_id": wh["id"],
        "lines": [{"item_id": item_s["id"], "qty": 4, "unit_price": 150, "tax_rate": 300}],
    }))
    ssi = check(client.post(f"/api/trade/invoices/{ssi['id']}/submit", headers=admin))
    auto2 = check(client.get(f"/api/trade/entries/{ssi['ref_entry_id']}", headers=admin))
    v, m = voucher_acc(client, admin, auto2["voucher_id"])
    assert m["5401"] == (412.0, 0.0) and m["1405.01"] == (0.0, 412.0), m
    v, m = voucher_acc(client, admin, ssi["voucher_id"])
    assert m["1122"] == (618.0, 0.0) and m["5001.01"] == (0.0, 600.0) and m["2221.18"] == (0.0, 18.0), m
    assert any(l["account_code"] == "2221.18" and l["tax_rate"] == 300 for l in v["lines"])
    audit(auto2["voucher_id"])
    audit(ssi["voucher_id"])
    ok("小规模销售（开票即出库）：收入 600 / 简易计税 18 / 应收 618；成本 412")

    # 小规模退货：销售退货 1 件 → 收入红冲 150，简易计税 4.5，应收 154.5；回库成本 103
    sret2 = check(client.post(f"/api/trade/entries/{auto2['id']}/return", headers=admin, json={
        "vdate": "2026-01-19"}))
    sret2 = check(client.put(f"/api/trade/returns/{sret2['id']}", headers=admin, json={
        "lines": [{"source_line_id": auto2["lines"][0]["id"], "qty": 1}],
    }))
    sret2 = check(client.post(f"/api/trade/returns/{sret2['id']}/submit", headers=admin))
    sv, sm = voucher_acc(client, admin, sret2["stock_voucher_id"])
    assert sm["1405.01"] == (103.0, 0.0) and sm["5401"] == (0.0, 103.0), sm
    rv, rm = voucher_acc(client, admin, sret2["voucher_id"])
    assert rm["5001.01"] == (150.0, 0.0) and rm["2221.18"] == (4.5, 0.0) and rm["1122"] == (0.0, 154.5), rm
    audit(sret2["stock_voucher_id"])
    audit(sret2["voucher_id"])
    ok("小规模销售退货：回库 103，收入红冲 150 + 简易计税红冲 4.50 / 应收 154.50")

    # 小规模采购退货（退 2 件）：成本 206；应付价税合计 206；无进项转出
    pret2 = check(client.post(f"/api/trade/entries/{sr['id']}/return", headers=admin, json={
        "vdate": "2026-01-20"}))
    # 采购退货必须已开票：该入库单已开票 10，可退 2 件（但下推默认带出全部未退 10 件）
    pret2 = check(client.put(f"/api/trade/returns/{pret2['id']}", headers=admin, json={
        "lines": [{"source_line_id": sr["lines"][0]["id"], "qty": 2}],
    }))
    pret2 = check(client.post(f"/api/trade/returns/{pret2['id']}/submit", headers=admin))
    sv, sm = voucher_acc(client, admin, pret2["stock_voucher_id"])
    assert sm["2202"] == (206.0, 0.0) and sm["1405.01"] == (0.0, 206.0), sm
    assert not pret2.get("voucher_id"), pret2  # 价差为 0、无税，无需补充凭证
    audit(pret2["stock_voucher_id"])
    ok("小规模采购退货：借应付 206 / 贷库存 206，无进项税转出")

    # 最终勾稽
    rec = check(client.get("/api/inventory/reconcile", headers=admin, params={"period": "2026-01"}))
    assert rec["ok"], rec
    ok(f"小规模阶段存货勾稽仍通过：台账 = 总账 {rec['total_stock']:.2f} 元")

    # ------------------------------------------------------------------ 8. 取消草稿/已提交单据（单据链完整性）
    # 新建一张未开票的采购入库单，提交后因草稿凭证尚未审核可以取消
    tmp = check(client.post("/api/trade/entries", headers=admin, json={
        "purpose": "purchase_in", "vdate": "2026-01-21", "partner_id": sup2["id"],
        "warehouse_id": wh["id"],
        "lines": [{"item_id": item_s["id"], "qty": 1, "unit_price": 100, "tax_rate": 300}],
    }))
    tmp = check(client.post(f"/api/trade/entries/{tmp['id']}/submit", headers=admin))
    tmp = check(client.post(f"/api/trade/entries/{tmp['id']}/cancel", headers=admin))
    assert tmp["status"] == "cancelled" and tmp["voucher_status"] == "void"
    rec = check(client.get("/api/inventory/reconcile", headers=admin, params={"period": "2026-01"}))
    assert rec["ok"], rec
    ok("取消已提交未开票入库单：正向+红冲流水抵消，凭证作废，勾稽仍一致")

    # 已审核入库单取消被拦截
    err(client.post(f"/api/trade/entries/{sr['id']}/cancel", headers=admin), "已开票")
    ok("已开票入库单禁止直接取消")

    # ------------------------------------------------------------------ 9. 极值边界保护（保存/下推均返回 400，而非 500）
    base_order = {
        "vdate": "2026-01-22", "partner_id": sup2["id"],
        "lines": [{"item_id": item_s["id"], "qty": 10, "unit_price": 100, "tax_rate": 300}],
    }
    for line, keyword in [
        ({"qty": 999999999999, "unit_price": 999999999999}, "数量超出系统支持范围"),
        ({"qty": 10, "unit_price": 999999999999}, "单价超出系统支持范围"),
        ({"qty": 999999999, "unit_price": 1000000}, "金额超出系统支持范围"),
    ]:
        bad = {**base_order, "lines": [{"item_id": item_s["id"], "tax_rate": 300, **line}]}
        err(client.post("/api/trade/orders?kind=purchase", headers=admin, json=bad), keyword)
    ok("订单极值数量 / 单价 / 金额在保存草稿阶段即返回 400")

    err(client.post("/api/inventory/entries", headers=admin, json={
        "purpose": "other_in", "vdate": "2026-01-22", "warehouse_id": wh["id"],
        "offset_account_id": accs["2241"],
        "lines": [{"item_id": item_s["id"], "qty": 1, "amount": 1_000_000_000_000}],
    }), "金额超出系统支持范围")
    err(client.post("/api/inventory/entries", headers=admin, json={
        "purpose": "other_in", "vdate": "2026-01-22", "warehouse_id": wh["id"],
        "offset_account_id": accs["2241"],
        "lines": [{"item_id": item_s["id"], "qty": 999999999999, "amount": 1}],
    }), "数量超出系统支持范围")
    ok("库存单极值数量 / 金额返回 400")

    # 模拟修复前已存在的极值订单：下推时必须被业务校验拦截为 400，不能触发 SQLite 溢出 500
    legacy = check(client.post("/api/trade/orders?kind=purchase", headers=admin, json=base_order))
    legacy = check(client.post(f"/api/trade/orders/{legacy['id']}/submit", headers=admin))
    with SessionLocal() as db:
        db.execute(
            sa_update(TradeOrderLine)
            .where(TradeOrderLine.order_id == legacy["id"])
            .values(qty=999_999_999_999_000, unit_price=999_999_999_999_00)
        )
        db.commit()
    err(client.post(f"/api/trade/orders/{legacy['id']}/push", headers=admin, json={
        "warehouse_id": wh["id"], "vdate": "2026-01-22",
    }), "超出系统支持范围")
    ok("历史极值订单下推被拦截为 400，不再触发 500")

print(f"\n全部通过：{PASSED} 项检查")