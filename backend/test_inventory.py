"""库存底座端到端测试（HTTP 真实入口 + 持久化结果验证）。

覆盖：
1. 元数据 / 存货 / 仓库档案校验（计价方法白名单、默认科目、停用校验）
2. 移动加权平均：多次入库、出库成本、结清尾差、调拨、盘盈（结存均价）、盘亏
3. 库存单据状态机：草稿修改删除、提交生成凭证草稿、重复提交/修改拒绝、取消（凭证作废/反审核限制）
4. 库存流水只追加：取消追加反向行，不删除历史
5. 倒填日期重放：纯入库可重算；会改变已有出库成本的操作被拒绝
6. 库存台账与总账勾稽：未审核凭证不算入总账，审核后勾稽一致
7. 期间结账锁定、权限（未登录 401、只读 403）、静态目录路径穿越防护
"""
import os
import tempfile

os.environ["ACCUCOUNT_DATA"] = tempfile.mkdtemp(prefix="accucount-inventory-")
os.environ.pop("ACCUCOUNT_DB_URL", None)
os.environ.pop("CNERP_DB_URL", None)
os.environ.pop("CNERP_DATA", None)

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.db import SessionLocal
from app.main import DIST, app
from app.models import Period, Voucher
from app.models_inventory import StockLedgerEntry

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


with TestClient(app) as client:
    # ------------------------------------------------------------ 登录与权限
    admin = {"Authorization": "Bearer " + check(client.post(
        "/api/login", json={"username": "admin", "password": "admin123"}))["token"]}
    assert client.get("/api/inventory/items").status_code == 401
    ok("未登录访问库存接口返回 401")

    # ------------------------------------------------------------ 元数据
    meta = check(client.get("/api/inventory/meta", headers=admin))
    assert meta["company"]["taxpayer_type"] == "general"
    supported_p = {p["value"] for p in meta["purposes"] if p["supported"]}
    assert supported_p == {
        "other_in", "other_out", "stocktake", "transfer",
        "purchase_in", "sales_out", "purchase_return", "sales_return",
        "material_issue", "finished_in",
    }, supported_p
    supported_m = {m["value"] for m in meta["valuation_methods"] if m["supported"]}
    assert supported_m == {"moving_avg", "fifo", "monthly_avg", "specific"}, supported_m
    accs = {a["code"]: a["id"] for a in meta["accounts"]}
    offset_payable, offset_expense, offset_income = accs["2241"], accs["5602.09"], accs["5301"]
    ok("元数据：库存直接单据 4 种 + 购销 4 种 + 生产 2 种、计价方法 4 种开放")

    # ------------------------------------------------------------ 档案
    item_a = check(client.post("/api/inventory/items", headers=admin, json={
        "code": "A001", "name": "测试商品A", "category": "goods", "uom": "台", "tax_rate": 1300,
    }))
    assert item_a["inventory_account"]["code"] == "1405.01", item_a
    assert item_a["valuation_method"] == "moving_avg"
    assert item_a["valuation_method_label"] == "移动加权平均"

    item_b = check(client.post("/api/inventory/items", headers=admin, json={
        "code": "B001", "name": "测试原料B", "category": "raw", "uom": "千克",
    }))
    assert item_b["inventory_account"]["code"] == "1403.01", item_b

    item_c = check(client.post("/api/inventory/items", headers=admin, json={
        "code": "C001", "name": "取消测试商品C", "category": "goods",
    }))

    item_f = check(client.post("/api/inventory/items", headers=admin, json={
        "code": "F001", "name": "FIFO 商品", "category": "goods", "valuation_method": "fifo",
    }))
    assert item_f["valuation_method"] == "fifo" and item_f["valuation_method_label"] == "先进先出", item_f
    item_m = check(client.post("/api/inventory/items", headers=admin, json={
        "code": "M001", "name": "月末加权商品", "category": "goods", "valuation_method": "monthly_avg",
    }))
    assert item_m["valuation_method_label"] == "月末一次加权平均", item_m
    err(client.post("/api/inventory/items", headers=admin, json={
        "code": "A001", "name": "重复编码", "category": "goods",
    }), "已存在")
    ok("存货档案：默认科目映射、四种计价方法均可建档、编码重复拒绝")

    wh1 = check(client.post("/api/inventory/warehouses", headers=admin, json={"code": "WH01", "name": "主仓"}))
    wh2 = check(client.post("/api/inventory/warehouses", headers=admin, json={"code": "WH02", "name": "门店仓"}))
    err(client.post("/api/inventory/warehouses", headers=admin, json={"code": "WH01", "name": "重复仓"}), "已存在")
    ok("仓库档案创建与编码重复校验")

    # ------------------------------------------------------------ 工具函数
    def create_entry(payload):
        return check(client.post("/api/inventory/entries", headers=admin, json=payload))

    def get_entry(eid):
        return check(client.get(f"/api/inventory/entries/{eid}", headers=admin))

    def submit(eid, expect=200):
        r = client.post(f"/api/inventory/entries/{eid}/submit", headers=admin)
        if expect == 200:
            return check(r)
        return r

    def cancel(eid, expect=200):
        r = client.post(f"/api/inventory/entries/{eid}/cancel", headers=admin)
        if expect == 200:
            return check(r)
        return r

    def get_voucher(vid):
        return check(client.get(f"/api/vouchers/{vid}", headers=admin))

    def audit(vid):
        return check(client.post(f"/api/vouchers/{vid}/audit", headers=admin))

    def unaudit(vid):
        return check(client.post(f"/api/vouchers/{vid}/unaudit", headers=admin))

    def ledger(item_id, wh_id, pf="2026-03", pt="2026-03"):
        return check(client.get("/api/inventory/ledger", headers=admin, params={
            "item_id": item_id, "warehouse_id": wh_id, "period_from": pf, "period_to": pt,
        }))

    def balances(period="2026-03"):
        return check(client.get("/api/inventory/balances", headers=admin, params={"period": period}))

    def reconcile(period="2026-03"):
        return check(client.get("/api/inventory/reconcile", headers=admin, params={"period": period}))

    def find_balance(rep, item_id, wh_id):
        for r in rep["rows"]:
            if r["item_id"] == item_id and r["warehouse_id"] == wh_id:
                return r
        return None

    def voucher_total():
        return check(client.get("/api/vouchers", headers=admin, params={"page": 1, "size": 1}))["total"]

    # ------------------------------------------------------------ 其他入库（移动加权起步）
    e_in1 = create_entry({
        "purpose": "other_in", "vdate": "2026-03-05", "warehouse_id": wh1["id"],
        "offset_account_id": offset_payable, "note": "期初采购入库",
        "lines": [{"item_id": item_a["id"], "qty": 100, "unit_cost": 10}],
    })
    assert e_in1["doc_no"] == "SE-202603-0001", e_in1["doc_no"]
    assert e_in1["status"] == "draft"
    assert e_in1["lines"][0]["amount"] == 1000.0, e_in1["lines"]
    assert e_in1["lines"][0]["qty"] == 100.0

    e_in1 = submit(e_in1["id"])
    assert e_in1["status"] == "submitted"
    assert e_in1["voucher_id"], "提交应生成凭证"
    assert e_in1["voucher_status"] == "draft"
    v_in1 = get_voucher(e_in1["voucher_id"])
    assert v_in1["source"] == "stock"
    assert v_in1["status"] == "draft"
    assert v_in1["lines"][0]["account_code"] == "1405.01" and v_in1["lines"][0]["debit"] == 1000.0
    assert v_in1["lines"][1]["account_code"] == "2241" and v_in1["lines"][1]["credit"] == 1000.0
    with SessionLocal() as db:
        v = db.get(Voucher, e_in1["voucher_id"])
        assert v.source_doc_type == "stock_entry" and v.source_doc_id == e_in1["id"]
    ok("其他入库提交：生成草稿凭证（借 库存商品 / 贷 对方科目）并回写来源单据")

    rep = ledger(item_a["id"], wh1["id"])
    assert rep["opening_qty"] == 0 and rep["closing_qty"] == 100.0
    assert rep["closing_amount"] == 1000.0
    assert len(rep["rows"]) == 1 and rep["rows"][0]["doc_no"] == e_in1["doc_no"]
    assert rep["rows"][0]["unit_cost"] == 10.0 and rep["rows"][0]["qty_after"] == 100.0
    ok("明细账：入库流水数量、单位成本、结存正确")

    # 草稿凭证未审核：总账还没有余额，勾稽应显示差异
    rec = reconcile()
    assert rec["ok"] is False
    row = next(r for r in rec["rows"] if r["code"] == "1405.01")
    assert row["stock_amount"] == 1000.0 and row["ledger_amount"] == 0.0 and row["diff"] == 1000.0, row
    ok("勾稽：凭证草稿未审核时总账为 0，暴露差异 1000 元")

    audit(e_in1["voucher_id"])
    rec = reconcile()
    assert rec["ok"] is True and rec["diff"] == 0, rec
    row = next(r for r in rec["rows"] if r["code"] == "1405.01")
    assert row["stock_amount"] == 1000.0 and row["ledger_amount"] == 1000.0
    ok("勾稽：凭证审核入账后 台账 = 总账")

    err(client.post(f"/api/inventory/entries/{e_in1['id']}/submit", headers=admin), "草稿")
    err(client.put(f"/api/inventory/entries/{e_in1['id']}", headers=admin, json={"note": "改"}), "草稿")
    ok("状态机：已提交单据不可重复提交、不可修改")

    # ------------------------------------------------------------ 第二次入库 → 加权平均
    e_in2 = create_entry({
        "purpose": "other_in", "vdate": "2026-03-10", "warehouse_id": wh1["id"],
        "offset_account_id": offset_payable,
        "lines": [{"item_id": item_a["id"], "qty": 100, "amount": 1600}],
    })
    e_in2 = submit(e_in2["id"])
    audit(e_in2["voucher_id"])
    rep = ledger(item_a["id"], wh1["id"])
    assert rep["closing_qty"] == 200.0 and rep["closing_amount"] == 2600.0, rep

    # ------------------------------------------------------------ 其他出库（移动加权成本 13 元）
    e_out1 = create_entry({
        "purpose": "other_out", "vdate": "2026-03-15", "warehouse_id": wh1["id"],
        "offset_account_id": offset_expense, "note": "领用出库",
        "lines": [{"item_id": item_a["id"], "qty": 50}],
    })
    err_at_create = client.post("/api/inventory/entries", headers=admin, json={
        "purpose": "other_out", "vdate": "2026-03-15", "warehouse_id": wh1["id"],
        "offset_account_id": offset_expense,
        "lines": [{"item_id": item_a["id"], "qty": 50, "amount": 500}],
    })
    err(err_at_create, "系统按计价方法计算")
    e_out1 = submit(e_out1["id"])
    v_out1 = get_voucher(e_out1["voucher_id"])
    vlines = {l["account_code"]: (l["debit"], l["credit"]) for l in v_out1["lines"]}
    assert vlines["5602.09"] == (650.0, 0.0) and vlines["1405.01"] == (0.0, 650.0), v_out1["lines"]
    audit(e_out1["voucher_id"])
    rep = ledger(item_a["id"], wh1["id"])
    out_row = next(r for r in rep["rows"] if r["doc_no"] == e_out1["doc_no"])
    assert out_row["unit_cost"] == 13.0 and out_row["amount"] == -650.0, out_row
    assert out_row["qty_after"] == 150.0 and out_row["amount_after"] == 1950.0, out_row
    assert rep["closing_qty"] == 150.0 and rep["closing_amount"] == 1950.0
    ok("移动加权出库：200 件 / 2600 元 出库 50 件 → 成本 650 元，结存 150 件 / 1950 元")

    # 库存不足拒绝（原子回滚：不残留流水/凭证）
    v_before = voucher_total()
    e_bad = create_entry({
        "purpose": "other_out", "vdate": "2026-03-16", "warehouse_id": wh1["id"],
        "offset_account_id": offset_expense, "lines": [{"item_id": item_a["id"], "qty": 999999}],
    })
    r = submit(e_bad["id"], expect=400)
    err(r, "库存不足")
    assert get_entry(e_bad["id"])["status"] == "draft"
    assert voucher_total() == v_before, "失败提交不应残留凭证"
    rep2 = ledger(item_a["id"], wh1["id"])
    assert len(rep2["rows"]) == len(rep["rows"]) and rep2["closing_amount"] == 1950.0
    check(client.delete(f"/api/inventory/entries/{e_bad['id']}", headers=admin))
    assert client.get(f"/api/inventory/entries/{e_bad['id']}", headers=admin).status_code == 404
    ok("负库存拒绝并原子回滚；草稿可删除")

    # ------------------------------------------------------------ 仓库调拨
    e_tr = create_entry({
        "purpose": "transfer", "vdate": "2026-03-18", "from_warehouse_id": wh1["id"],
        "to_warehouse_id": wh2["id"], "lines": [{"item_id": item_a["id"], "qty": 20}],
    })
    e_tr = submit(e_tr["id"])
    assert e_tr["voucher_id"] is None and e_tr["voucher_no"] == ""
    rep_wh1 = ledger(item_a["id"], wh1["id"])
    rep_wh2 = ledger(item_a["id"], wh2["id"])
    assert rep_wh1["closing_qty"] == 130.0 and rep_wh1["closing_amount"] == 1690.0, rep_wh1
    assert rep_wh2["closing_qty"] == 20.0 and rep_wh2["closing_amount"] == 260.0, rep_wh2
    assert rep_wh2["rows"][0]["unit_cost"] == 13.0
    ok("仓库调拨：不生成凭证，两仓按 13 元成本移动（130/1690 + 20/260）")

    # ------------------------------------------------------------ 盘点调整（盘盈按结存均价 / 盘亏）
    e_gain = create_entry({
        "purpose": "stocktake", "vdate": "2026-03-20", "warehouse_id": wh1["id"],
        "offset_account_id": offset_income, "lines": [{"item_id": item_a["id"], "qty": 5}],
    })
    e_gain = submit(e_gain["id"])
    v_gain = get_voucher(e_gain["voucher_id"])
    assert v_gain["lines"][0]["account_code"] == "1405.01" and v_gain["lines"][0]["debit"] == 65.0, v_gain["lines"]
    assert v_gain["lines"][1]["account_code"] == "5301" and v_gain["lines"][1]["credit"] == 65.0
    audit(e_gain["voucher_id"])
    rep = ledger(item_a["id"], wh1["id"])
    assert rep["closing_qty"] == 135.0 and rep["closing_amount"] == 1755.0, rep

    e_loss = create_entry({
        "purpose": "stocktake", "vdate": "2026-03-22", "warehouse_id": wh1["id"],
        "offset_account_id": offset_expense, "lines": [{"item_id": item_a["id"], "qty": -10}],
    })
    e_loss = submit(e_loss["id"])
    v_loss = get_voucher(e_loss["voucher_id"])
    vlines = {l["account_code"]: (l["debit"], l["credit"]) for l in v_loss["lines"]}
    assert vlines["5602.09"] == (130.0, 0.0) and vlines["1405.01"] == (0.0, 130.0), v_loss["lines"]
    audit(e_loss["voucher_id"])
    rep = ledger(item_a["id"], wh1["id"])
    assert rep["closing_qty"] == 125.0 and rep["closing_amount"] == 1625.0, rep
    ok("盘点：盘盈 5 件按结存均价 13 元入账 65 元；盘亏 10 件成本 130 元")

    err(client.post("/api/inventory/entries", headers=admin, json={
        "purpose": "stocktake", "vdate": "2026-03-22", "warehouse_id": wh1["id"],
        "offset_account_id": offset_expense, "lines": [{"item_id": item_a["id"], "qty": -1, "amount": 10}],
    }), "请勿填写金额")
    err(client.post("/api/inventory/entries", headers=admin, json={
        "purpose": "purchase_in", "vdate": "2026-03-22", "warehouse_id": wh1["id"],
        "offset_account_id": offset_expense, "lines": [{"item_id": item_a["id"], "qty": 1, "amount": 10}],
    }), "购销")
    ok("盘点盘亏不可手填成本；采购入库需从购销管理创建，库存接口直接新建被拒绝")

    # 全部审核后勾稽：1405.01 = 1885 元（1625 + 260）
    rec = reconcile()
    assert rec["ok"] is True, rec
    row = next(r for r in rec["rows"] if r["code"] == "1405.01")
    assert row["stock_amount"] == 1885.0 and row["ledger_amount"] == 1885.0 and row["diff"] == 0.0, row
    bal = balances()
    assert find_balance(bal, item_a["id"], wh1["id"])["amount"] == 1625.0
    assert find_balance(bal, item_a["id"], wh2["id"])["amount"] == 260.0
    assert bal["total_amount"] == 1885.0
    ok("结存表与勾稽：1405.01 台账 1885 元 = 总账 1885 元（含两个仓库）")

    # ------------------------------------------------------------ 倒填日期：改变历史出库成本 → 拒绝
    v_before = voucher_total()
    e_back_bad = create_entry({
        "purpose": "other_in", "vdate": "2026-03-01", "warehouse_id": wh1["id"],
        "offset_account_id": offset_payable, "lines": [{"item_id": item_a["id"], "qty": 100, "unit_cost": 7}],
    })
    err(submit(e_back_bad["id"], expect=400), "已提交单据的出库成本")
    assert get_entry(e_back_bad["id"])["status"] == "draft"
    assert voucher_total() == v_before
    rep = ledger(item_a["id"], wh1["id"])
    assert rep["closing_qty"] == 125.0 and rep["closing_amount"] == 1625.0
    check(client.delete(f"/api/inventory/entries/{e_back_bad['id']}", headers=admin))
    ok("倒填入库若改变已有出库成本 → 拒绝并回滚（成本冻结）")

    # ------------------------------------------------------------ 倒填日期：纯入库流水允许重放
    e_b1 = submit(create_entry({
        "purpose": "other_in", "vdate": "2026-03-05", "warehouse_id": wh1["id"],
        "offset_account_id": offset_payable, "lines": [{"item_id": item_b["id"], "qty": 100, "unit_cost": 10}],
    })["id"])
    audit(e_b1["voucher_id"])
    e_b2 = submit(create_entry({
        "purpose": "other_in", "vdate": "2026-03-10", "warehouse_id": wh1["id"],
        "offset_account_id": offset_payable, "lines": [{"item_id": item_b["id"], "qty": 100, "unit_cost": 16}],
    })["id"])
    audit(e_b2["voucher_id"])
    e_b3 = submit(create_entry({
        "purpose": "other_in", "vdate": "2026-03-01", "warehouse_id": wh1["id"],
        "offset_account_id": offset_payable, "lines": [{"item_id": item_b["id"], "qty": 100, "unit_cost": 7}],
    })["id"])
    audit(e_b3["voucher_id"])
    rep = ledger(item_b["id"], wh1["id"])
    assert [r["qty_after"] for r in rep["rows"]] == [100.0, 200.0, 300.0], rep["rows"]
    assert [r["amount_after"] for r in rep["rows"]] == [700.0, 1700.0, 3300.0], rep["rows"]
    assert rep["closing_amount"] == 3300.0 and rep["closing_qty"] == 300.0
    rec = reconcile()
    assert rec["ok"] is True, rec
    row_b = next(r for r in rec["rows"] if r["code"] == "1403.01")
    assert row_b["stock_amount"] == 3300.0 and row_b["ledger_amount"] == 3300.0
    ok("倒填入库触发重放：B 原料结存 300 / 3300 元，1403.01 勾稽一致")

    # ------------------------------------------------------------ 取消规则（凭证审核限制 / 追加反向流水）
    c_in = submit(create_entry({
        "purpose": "other_in", "vdate": "2026-03-05", "warehouse_id": wh1["id"],
        "offset_account_id": offset_payable, "lines": [{"item_id": item_c["id"], "qty": 100, "unit_cost": 10}],
    })["id"])
    audit(c_in["voucher_id"])
    c_out = submit(create_entry({
        "purpose": "other_out", "vdate": "2026-03-10", "warehouse_id": wh1["id"],
        "offset_account_id": offset_expense, "lines": [{"item_id": item_c["id"], "qty": 50}],
    })["id"])
    out_voucher_id = c_out["voucher_id"]

    err(cancel(c_in["id"], expect=400), "反审核")
    assert get_entry(c_in["id"])["status"] == "submitted"
    unaudit(c_in["voucher_id"])
    err(cancel(c_in["id"], expect=400), "库存不足")
    assert get_entry(c_in["id"])["status"] == "submitted"

    # 先取消后续出库单（其草稿凭证自动作废）
    c_out_cancelled = cancel(c_out["id"])
    assert c_out_cancelled["status"] == "cancelled"
    assert get_voucher(out_voucher_id)["status"] == "void"
    rep_c = ledger(item_c["id"], wh1["id"])
    assert rep_c["closing_qty"] == 100.0 and rep_c["closing_amount"] == 1000.0, rep_c
    assert any(r["is_reversal"] for r in rep_c["rows"]), "取消应追加反向流水"

    c_in_cancelled = cancel(c_in["id"])
    assert c_in_cancelled["status"] == "cancelled"
    assert get_voucher(c_in["voucher_id"])["status"] == "void"
    rep_c = ledger(item_c["id"], wh1["id"])
    assert rep_c["closing_qty"] == 0.0 and rep_c["closing_amount"] == 0.0, rep_c
    assert len(rep_c["rows"]) == 4, "两张单据各 1 条原始行 + 1 条反向行，只追加不删除"
    assert find_balance(balances(), item_c["id"], wh1["id"]) is None
    err(cancel(c_in["id"], expect=400), "只有已提交")
    with SessionLocal() as db:
        sle_count = len(db.scalars(select(StockLedgerEntry).where(StockLedgerEntry.item_id == item_c["id"])).all())
        assert sle_count == 4, sle_count
    rec = reconcile()
    assert rec["ok"] is True, rec
    ok("取消：已审核凭证须先反审核；取消须逆序（后续出库先取消）；反向流水只追加；台账/总账仍勾稽")

    # ------------------------------------------------------------ 草稿修改与删除
    e_draft = create_entry({
        "purpose": "other_in", "vdate": "2026-03-25", "warehouse_id": wh1["id"],
        "offset_account_id": offset_payable, "note": "待改",
        "lines": [{"item_id": item_a["id"], "qty": 1, "amount": 20}],
    })
    e_draft = check(client.put(f"/api/inventory/entries/{e_draft['id']}", headers=admin, json={
        "offset_account_id": offset_payable, "note": "已改", "lines": [{"item_id": item_a["id"], "qty": 2, "amount": 30}],
    }))
    assert e_draft["lines"][0]["amount"] == 30.0 and e_draft["lines"][0]["qty"] == 2.0 and e_draft["note"] == "已改"
    check(client.delete(f"/api/inventory/entries/{e_draft['id']}", headers=admin))
    ok("草稿修改（整单替换明细）与删除")

    # ------------------------------------------------------------ 期间结账锁定
    e_closed = create_entry({
        "purpose": "other_in", "vdate": "2026-06-10", "warehouse_id": wh1["id"],
        "offset_account_id": offset_payable, "lines": [{"item_id": item_a["id"], "qty": 1, "amount": 10}],
    })
    with SessionLocal() as db:
        p = db.scalar(select(Period).where(Period.code == "2026-06"))
        assert p is not None
        p.status = "closed"
        db.commit()
    try:
        err(client.post(f"/api/inventory/entries/{e_closed['id']}/submit", headers=admin), "已结账")
        assert get_entry(e_closed["id"])["status"] == "draft"
        err(client.post("/api/inventory/entries", headers=admin, json={
            "purpose": "other_in", "vdate": "2026-06-12", "warehouse_id": wh1["id"],
            "offset_account_id": offset_payable, "lines": [{"item_id": item_a["id"], "qty": 1, "amount": 10}],
        }), "已结账")
    finally:
        with SessionLocal() as db:
            p = db.scalar(select(Period).where(Period.code == "2026-06"))
            p.status = "open"
            db.commit()
    check(client.delete(f"/api/inventory/entries/{e_closed['id']}", headers=admin))
    ok("已结账期间：新建与提交库存单均被拒绝")

    # ------------------------------------------------------------ 只读角色
    check(client.post("/api/users", headers=admin, json={
        "username": "viewer1", "password": "viewer123", "name": "只读用户", "role": "viewer",
    }))
    viewer = {"Authorization": "Bearer " + check(client.post(
        "/api/login", json={"username": "viewer1", "password": "viewer123"}))["token"]}
    check(client.get("/api/inventory/meta", headers=viewer))
    check(client.get("/api/inventory/ledger", headers=viewer, params={
        "item_id": item_a["id"], "warehouse_id": wh1["id"], "period_from": "2026-03", "period_to": "2026-03",
    }))
    r = client.post("/api/inventory/items", headers=viewer, json={"code": "V001", "name": "只读创建"})
    assert r.status_code == 403, r.text
    r = client.post(f"/api/inventory/entries/{c_in['id']}/cancel", headers=viewer)
    assert r.status_code == 403, r.text
    ok("只读角色：可查询库存报表，写接口统一 403")

    # ------------------------------------------------------------ 路径穿越防护
    if DIST.exists():
        for path in ("/..%2F..%2Fbackend%2Fdata%2Fcnerp.db", "/..%2F..%2F..%2Fbackend%2Fdata%2Fcnerp.db",
                     "/../requirements.txt", "/..%2Frequirements.txt"):
            r = client.get(path)
            assert not r.content.startswith(b"SQLite format 3"), "路径穿越泄露数据库文件"
            assert b"fastapi" not in r.content[:200].lower(), "路径穿越泄露后端文件"
        ok("静态文件路由已阻止 ../ 路径穿越")

    # ------------------------------------------------------------ 期末结账勾稽校验
    summary = check(client.get("/api/periods/2026-01/closing-summary", headers=admin))
    assert "inventory_reconciliation" in summary, summary.keys()
    assert summary["inventory_reconciliation"]["ok"] is True, summary["inventory_reconciliation"]
    assert summary["inventory_reconciliation"]["total_stock"] == 0.0

    # 2026-01（当前待结账期间）：其他入库 10 件 @10 元 → 提交并审核凭证，台账与总账 100 元勾稽一致
    e_jan = submit(create_entry({
        "purpose": "other_in", "vdate": "2026-01-10", "warehouse_id": wh1["id"],
        "offset_account_id": offset_payable, "lines": [{"item_id": item_c["id"], "qty": 10, "unit_cost": 10}],
    })["id"])
    audit(e_jan["voucher_id"])
    summary = check(client.get("/api/periods/2026-01/closing-summary", headers=admin))
    inv_rec = summary["inventory_reconciliation"]
    assert inv_rec["ok"] is True and inv_rec["total_stock"] == 100.0 and inv_rec["total_ledger"] == 100.0, inv_rec

    # 手工补一张只动 1405.01 总账的已审核凭证，制造 50 元勾稽差异
    all_accs = {a["code"]: a["id"] for a in check(client.get("/api/accounts", headers=admin))}
    mv = check(client.post("/api/vouchers", headers=admin, json={
        "date": "2026-01-20", "note": "制造勾稽差异（测试）",
        "lines": [
            {"summary": "测试调增库存", "account_id": all_accs["1405.01"], "debit": 50, "credit": 0},
            {"summary": "测试调增库存", "account_id": all_accs["1002.01"], "debit": 0, "credit": 50},
        ],
    }))
    audit(mv["id"])
    summary = check(client.get("/api/periods/2026-01/closing-summary", headers=admin))
    inv_rec = summary["inventory_reconciliation"]
    assert inv_rec["ok"] is False and inv_rec["diff"] == -50.0, inv_rec
    row = next(r for r in inv_rec["rows"] if r["code"] == "1405.01")
    assert row["stock_amount"] == 100.0 and row["ledger_amount"] == 150.0 and row["diff"] == -50.0, row

    r = client.post("/api/periods/2026-01/close", headers=admin)
    err(r, "存货台账与总账不一致", "1405.01", "50.00")
    with SessionLocal() as db:
        p = db.scalar(select(Period).where(Period.code == "2026-01"))
        assert p.status == "open", "勾稽不一致时期间不应被结账"
    ok("期末校验：closing-summary 返回存货勾稽结果，台账与总账差异时拒绝结账")

print(f"\n库存底座测试全部通过：{PASSED} 项检查")