"""P2 计价方法端到端测试：FIFO / 月末一次加权平均 / 个别计价（批次）。

覆盖：
1. FIFO：多次入库形成成本层、出库按最早层扣减、调拨按源仓成本建层、倒填改变出库成本被冻结拒绝
2. 月末一次加权平均：期间内新增入库自动重算同期间出库成本并同步草稿凭证；
   关联凭证已审核时拒绝并提示先反审核（反审核后重试成功）；跨仓库调拨成本；跨期间重置；期末尾差
3. 个别计价：批次必填、同批次多次入库加权、按批次出库成本、跨批次不足拒绝、调拨同批次结转、
   批次结存接口、盘点盈亏按批次、已有流水禁止修改计价方法、无流水可修改
4. 最终总账勾稽：全部凭证审核后存货台账 = 总账
"""
import os
import tempfile

os.environ["ACCUCOUNT_DATA"] = tempfile.mkdtemp(prefix="accucount-valuation-")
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


with TestClient(app) as client:
    admin = {"Authorization": "Bearer " + check(client.post(
        "/api/login", json={"username": "admin", "password": "admin123"}))["token"]}

    meta = check(client.get("/api/inventory/meta", headers=admin))
    accs = {a["code"]: a["id"] for a in meta["accounts"]}
    payable, expense, income = accs["2241"], accs["5602.09"], accs["5301"]

    wh1 = check(client.post("/api/inventory/warehouses", headers=admin, json={"code": "WH01", "name": "主仓"}))
    wh2 = check(client.post("/api/inventory/warehouses", headers=admin, json={"code": "WH02", "name": "分仓"}))

    def make_item(code, name, method):
        return check(client.post("/api/inventory/items", headers=admin, json={
            "code": code, "name": name, "category": "goods", "valuation_method": method,
        }))

    def create_entry(payload):
        return check(client.post("/api/inventory/entries", headers=admin, json=payload))

    def add_entry(purpose, vdate, lines, warehouse=None, from_wh=None, to_wh=None, offset=None, note="", submit=True, audit=True):
        payload = {"purpose": purpose, "vdate": vdate, "lines": lines, "note": note}
        if warehouse:
            payload["warehouse_id"] = warehouse["id"]
        if from_wh:
            payload["from_warehouse_id"] = from_wh["id"]
        if to_wh:
            payload["to_warehouse_id"] = to_wh["id"]
        if offset:
            payload["offset_account_id"] = offset
        e = create_entry(payload)
        if submit:
            e = check(client.post(f"/api/inventory/entries/{e['id']}/submit", headers=admin))
            if audit and e.get("voucher_id"):
                check(client.post(f"/api/vouchers/{e['voucher_id']}/audit", headers=admin))
        return e

    def audit(vid):
        return check(client.post(f"/api/vouchers/{vid}/audit", headers=admin))

    def unaudit(vid):
        return check(client.post(f"/api/vouchers/{vid}/unaudit", headers=admin))

    def get_voucher(vid):
        return check(client.get(f"/api/vouchers/{vid}", headers=admin))

    def voucher_amounts(vid):
        v = get_voucher(vid)
        return {l["account_code"]: (l["debit"], l["credit"]) for l in v["lines"]}

    def ledger(item, wh, pf="2026-01", pt="2026-01"):
        return check(client.get("/api/inventory/ledger", headers=admin, params={
            "item_id": item["id"], "warehouse_id": wh["id"], "period_from": pf, "period_to": pt,
        }))

    def lots(item, wh=None):
        params = {"item_id": item["id"]}
        if wh:
            params["warehouse_id"] = wh["id"]
        return check(client.get("/api/inventory/lots", headers=admin, params=params))["rows"]

    # ============================================================ FIFO
    f = make_item("F001", "FIFO 商品", "fifo")
    add_entry("other_in", "2026-01-02", [{"item_id": f["id"], "qty": 10, "unit_cost": 10}], warehouse=wh1, offset=payable)
    add_entry("other_in", "2026-01-05", [{"item_id": f["id"], "qty": 10, "unit_cost": 14}], warehouse=wh1, offset=payable)

    o1 = add_entry("other_out", "2026-01-10", [{"item_id": f["id"], "qty": 15}], warehouse=wh1, offset=expense)
    va = voucher_amounts(o1["voucher_id"])
    assert va["5602.09"] == (170.0, 0.0) and va["1405.01"] == (0.0, 170.0), va
    rep = ledger(f, wh1)
    assert rep["closing_qty"] == 5.0 and rep["closing_amount"] == 70.0, rep
    ok("FIFO：10@10 + 10@14 出库 15 → 成本 170（10×10 + 5×14），结存 5 件 70 元")

    o2 = add_entry("other_out", "2026-01-12", [{"item_id": f["id"], "qty": 5}], warehouse=wh1, offset=expense)
    va = voucher_amounts(o2["voucher_id"])
    assert va["5602.09"] == (70.0, 0.0), va
    rep = ledger(f, wh1)
    assert rep["closing_qty"] == 0.0 and rep["closing_amount"] == 0.0, rep
    ok("FIFO：出清剩余 5@14 → 成本 70，结存清零")

    bad = add_entry("other_in", "2026-01-03", [{"item_id": f["id"], "qty": 5, "unit_cost": 12}],
                    warehouse=wh1, offset=payable, submit=False)
    r = client.post(f"/api/inventory/entries/{bad['id']}/submit", headers=admin)
    err(r, "已提交单据的出库成本")
    rep = ledger(f, wh1)
    assert rep["closing_qty"] == 0.0 and rep["closing_amount"] == 0.0, rep
    ok("FIFO：倒填 1/3 入库会改变 1/10、1/12 出库成本 → 成本冻结拒绝并回滚")

    add_entry("other_in", "2026-01-20", [{"item_id": f["id"], "qty": 5, "unit_cost": 20}], warehouse=wh1, offset=payable)
    tr = add_entry("transfer", "2026-01-22", [{"item_id": f["id"], "qty": 3}],
                   from_wh=wh1, to_wh=wh2, submit=True)
    assert tr["voucher_id"] is None
    rep1 = ledger(f, wh1)
    rep2 = ledger(f, wh2)
    assert rep1["closing_qty"] == 2.0 and rep1["closing_amount"] == 40.0, rep1
    assert rep2["closing_qty"] == 3.0 and rep2["closing_amount"] == 60.0, rep2
    ok("FIFO：调拨 3 件按源仓最早层 20 元结转，调入仓形成 3@20 成本层")

    add_entry("other_in", "2026-01-23", [{"item_id": f["id"], "qty": 2, "unit_cost": 30}], warehouse=wh2, offset=payable)
    o3 = add_entry("other_out", "2026-01-24", [{"item_id": f["id"], "qty": 4}], warehouse=wh2, offset=expense)
    va = voucher_amounts(o3["voucher_id"])
    assert va["5602.09"] == (90.0, 0.0), va
    rep2 = ledger(f, wh2)
    assert rep2["closing_qty"] == 1.0 and rep2["closing_amount"] == 30.0, rep2
    ok("FIFO：分仓 3@20 + 2@30 出库 4 → 成本 90，结存 1 件 30 元")

    # ============================================================ 月末一次加权平均
    m = make_item("M001", "月末加权商品", "monthly_avg")
    m_in1 = add_entry("other_in", "2026-01-05", [{"item_id": m["id"], "qty": 10, "unit_cost": 10}], warehouse=wh1, offset=payable)
    m_out1 = add_entry("other_out", "2026-01-10", [{"item_id": m["id"], "qty": 4}], warehouse=wh1, offset=expense, audit=False)
    rep = ledger(m, wh1)
    assert rep["closing_qty"] == 6.0 and rep["closing_amount"] == 60.0, rep
    assert voucher_amounts(m_out1["voucher_id"])["5602.09"] == (40.0, 0.0)
    ok("月末加权：月初仅 10@10 时先按当前加权出库 4 件 → 暂估成本 40 元")

    m_in2 = add_entry("other_in", "2026-01-15", [{"item_id": m["id"], "qty": 10, "unit_cost": 14}], warehouse=wh1, offset=payable)
    rep = ledger(m, wh1)
    row_out1 = next(r for r in rep["rows"] if r["direction"] == "out")
    assert row_out1["amount"] == -48.0, row_out1
    assert rep["closing_qty"] == 16.0 and rep["closing_amount"] == 192.0, rep
    assert voucher_amounts(m_out1["voucher_id"])["5602.09"] == (48.0, 0.0), "草稿凭证应自动同步为 48"
    ok("月末加权：1/15 再入库 10@14 → 重算全月均价 12 元，1/10 出库成本 40→48 元，草稿凭证自动同步")

    audit(m_out1["voucher_id"])
    m_out2 = add_entry("other_out", "2026-01-20", [{"item_id": m["id"], "qty": 6}], warehouse=wh1, offset=expense, audit=False)
    assert voucher_amounts(m_out2["voucher_id"])["5602.09"] == (72.0, 0.0)

    m_in3 = add_entry("other_in", "2026-01-25", [{"item_id": m["id"], "qty": 10, "unit_cost": 16}],
                      warehouse=wh1, offset=payable, submit=False)
    r = client.post(f"/api/inventory/entries/{m_in3['id']}/submit", headers=admin)
    detail = err(r, "月末一次加权平均", "反审核凭证", m_out1["voucher_no"])
    # 失败后：草稿单仍为草稿，出库成本未变
    e = check(client.get(f"/api/inventory/entries/{m_in3['id']}", headers=admin))
    assert e["status"] == "draft"
    rep = ledger(m, wh1)
    row_out1 = next(r for r in rep["rows"] if r["direction"] == "out" and r["vdate"] == "2026-01-10")
    assert row_out1["amount"] == -48.0, row_out1
    ok("月末加权：新增 1/25 入库会重算出库成本，关联凭证已审核 → 拒绝并提示先反审核凭证")

    unaudit(m_out1["voucher_id"])
    e = check(client.post(f"/api/inventory/entries/{m_in3['id']}/submit", headers=admin))
    rep = ledger(m, wh1)
    out_rows = {r["vdate"]: r for r in rep["rows"] if r["direction"] == "out"}
    # 全月均价 = (100 + 140 + 160) / 30 = 13.3333…
    assert out_rows["2026-01-10"]["amount"] == -53.33, out_rows["2026-01-10"]
    assert out_rows["2026-01-20"]["amount"] == -80.0, out_rows["2026-01-20"]
    assert rep["closing_qty"] == 20.0 and rep["closing_amount"] == 266.67, rep
    assert voucher_amounts(m_out1["voucher_id"])["5602.09"] == (53.33, 0.0)
    assert voucher_amounts(m_out2["voucher_id"])["5602.09"] == (80.0, 0.0)
    ok("月末加权：反审核后重试成功 → 全月均价 13.3333，出库成本 53.33 / 80.00，结存 20 件 266.67 元，两张草稿凭证同步")

    # 调拨 + 分仓出库
    add_entry("transfer", "2026-01-26", [{"item_id": m["id"], "qty": 5}], from_wh=wh1, to_wh=wh2)
    add_entry("other_out", "2026-01-28", [{"item_id": m["id"], "qty": 2}], warehouse=wh2, offset=expense)
    add_entry("other_out", "2026-01-29", [{"item_id": m["id"], "qty": 3}], warehouse=wh1, offset=expense)
    rep1 = ledger(m, wh1)
    rep2 = ledger(m, wh2)
    assert rep1["closing_qty"] == 12.0 and rep1["closing_amount"] == 160.0, rep1
    assert rep2["closing_qty"] == 3.0 and rep2["closing_amount"] == 40.0, rep2
    assert rep1["closing_amount"] + rep2["closing_amount"] == 200.0, (rep1, rep2)
    ok("月末加权：调拨 5 件按调出仓均价 13.3333 结转（66.67），两仓月末结存 12/3 件 = 160.00 / 40.00 元")

    # 跨期间：2 月重新按「期初 + 2 月入库」加权
    m_feb_in = add_entry("other_in", "2026-02-02", [{"item_id": m["id"], "qty": 5, "unit_cost": 20}], warehouse=wh1, offset=payable)
    m_feb_out = add_entry("other_out", "2026-02-10", [{"item_id": m["id"], "qty": 5}], warehouse=wh1, offset=expense, audit=False)
    rep_feb = ledger(m, wh1, "2026-02", "2026-02")
    # 期初 12 件 160 + 2 月入库 5@20=100 → 均价 260/17 ≈ 15.2941；出库 5 → 76.47
    assert rep_feb["opening_qty"] == 12.0 and rep_feb["opening_amount"] == 160.0, rep_feb
    assert voucher_amounts(m_feb_out["voucher_id"])["5602.09"] == (76.47, 0.0)
    assert rep_feb["closing_qty"] == 12.0 and rep_feb["closing_amount"] == 183.53, rep_feb
    # 2/20 再入库 5@30=150（2 月凭证仍为草稿）→ 2 月均价重算：(160+100+150)/22 = 410/22 ≈ 18.6364；出库 5 → 93.18
    add_entry("other_in", "2026-02-20", [{"item_id": m["id"], "qty": 5, "unit_cost": 30}], warehouse=wh1, offset=payable)
    rep_feb = ledger(m, wh1, "2026-02", "2026-02")
    feb_out = next(r for r in rep_feb["rows"] if r["direction"] == "out")
    assert feb_out["amount"] == -93.18, feb_out
    assert voucher_amounts(m_feb_out["voucher_id"])["5602.09"] == (93.18, 0.0)
    assert rep_feb["closing_qty"] == 17.0 and rep_feb["closing_amount"] == 316.82, rep_feb
    ok("月末加权：2 月期初 12 件 160 元参与本期加权，2/10 出库 76.47；2/20 再入库后重算为 93.18，跨期间互不串用")

    # ============================================================ 个别计价（批次）
    s = make_item("S001", "个别计价设备", "specific")
    r = client.post("/api/inventory/entries", headers=admin, json={
        "purpose": "other_in", "vdate": "2026-01-05", "warehouse_id": wh1["id"],
        "offset_account_id": payable, "lines": [{"item_id": s["id"], "qty": 5, "unit_cost": 100}],
    })
    err(r, "个别计价", "批次号")
    ok("个别计价：入库未填批次号 → 拒绝建档")

    add_entry("other_in", "2026-01-05", [{"item_id": s["id"], "qty": 5, "unit_cost": 100, "lot_code": "L001"}], warehouse=wh1, offset=payable)
    add_entry("other_in", "2026-01-08", [{"item_id": s["id"], "qty": 5, "unit_cost": 120, "lot_code": "L001"}], warehouse=wh1, offset=payable)
    add_entry("other_in", "2026-01-10", [{"item_id": s["id"], "qty": 4, "unit_cost": 200, "lot_code": "L002"}], warehouse=wh1, offset=payable)
    rows = lots(s, wh1)
    by_lot = {x["lot_code"]: x for x in rows}
    assert by_lot["L001"]["qty"] == 10.0 and by_lot["L001"]["amount"] == 1100.0, by_lot
    assert by_lot["L002"]["qty"] == 4.0 and by_lot["L002"]["amount"] == 800.0, by_lot
    ok("个别计价：批次 L001 两次入库 5@100 + 5@120 → 批次结存 10 件 1100 元；L002 4 件 800 元")

    r = client.post("/api/inventory/entries", headers=admin, json={
        "purpose": "other_out", "vdate": "2026-01-12", "warehouse_id": wh1["id"],
        "offset_account_id": expense, "lines": [{"item_id": s["id"], "qty": 1}],
    })
    err(r, "批次号")

    s_out1 = add_entry("other_out", "2026-01-12", [{"item_id": s["id"], "qty": 4, "lot_code": "L001"}], warehouse=wh1, offset=expense)
    assert voucher_amounts(s_out1["voucher_id"])["5602.09"] == (440.0, 0.0)
    by_lot = {x["lot_code"]: x for x in lots(s, wh1)}
    assert by_lot["L001"]["qty"] == 6.0 and by_lot["L001"]["amount"] == 660.0, by_lot

    s_bad = add_entry("other_out", "2026-01-13", [{"item_id": s["id"], "qty": 5, "lot_code": "L002"}],
                      warehouse=wh1, offset=expense, submit=False)
    r = client.post(f"/api/inventory/entries/{s_bad['id']}/submit", headers=admin)
    err(r, "批次「L002」库存不足", "批次结存 4")

    s_out2 = add_entry("other_out", "2026-01-14", [{"item_id": s["id"], "qty": 4, "lot_code": "L002"}], warehouse=wh1, offset=expense)
    assert voucher_amounts(s_out2["voucher_id"])["5602.09"] == (800.0, 0.0)
    by_lot = {x["lot_code"]: x for x in lots(s, wh1)}
    assert "L002" not in by_lot
    ok("个别计价：出库必须指定批次；L001 出 4 件成本 440（余 6 件 660）；L002 超量出库按批次拦截，出清 4 件成本 800")

    add_entry("transfer", "2026-01-16", [{"item_id": s["id"], "qty": 3, "lot_code": "L001"}], from_wh=wh1, to_wh=wh2)
    lots1 = {x["lot_code"]: x for x in lots(s, wh1)}
    lots2 = {x["lot_code"]: x for x in lots(s, wh2)}
    assert lots1["L001"]["qty"] == 3.0 and lots1["L001"]["amount"] == 330.0, lots1
    assert lots2["L001"]["qty"] == 3.0 and lots2["L001"]["amount"] == 330.0, lots2
    ok("个别计价：同批次 L001 调拨 3 件至分仓，按批次成本 330 元结转")

    s_loss = add_entry("stocktake", "2026-01-18", [{"item_id": s["id"], "qty": -1, "lot_code": "L001"}],
                       warehouse=wh1, offset=expense)
    assert voucher_amounts(s_loss["voucher_id"])["5602.09"] == (110.0, 0.0)
    s_gain = add_entry("stocktake", "2026-01-19", [{"item_id": s["id"], "qty": 2, "amount": 300, "lot_code": "L003"}],
                       warehouse=wh1, offset=income)
    assert voucher_amounts(s_gain["voucher_id"])["1405.01"] == (300.0, 0.0)
    lots1 = {x["lot_code"]: x for x in lots(s, wh1)}
    assert lots1["L001"]["qty"] == 2.0 and lots1["L001"]["amount"] == 220.0, lots1
    assert lots1["L003"]["qty"] == 2.0 and lots1["L003"]["amount"] == 300.0, lots1
    ok("个别计价：盘亏 L001 1 件按批次成本 110 元；盘盈新批次 L003 2 件 300 元")

    r = client.put(f"/api/inventory/items/{s['id']}", headers=admin, json={"valuation_method": "fifo"})
    err(r, "不能修改")
    x = make_item("X001", "未发生业务商品", "fifo")
    x2 = check(client.put(f"/api/inventory/items/{x['id']}", headers=admin, json={"valuation_method": "specific"}))
    assert x2["valuation_method"] == "specific"
    ok("计价方法修改：已有库存流水的存货禁止修改；无流水的存货可修改")

    # ============================================================ 全部审核后勾稽
    # 2026-01 全部库存单的关联凭证审核入账（FIFO / 月末加权 / 个别计价）
    entries = check(client.get("/api/inventory/entries", headers=admin, params={"period": "2026-01", "size": 100}))["rows"]
    for e in entries:
        if e["status"] == "submitted" and e["voucher_id"] and e["voucher_status"] == "draft":
            audit(e["voucher_id"])
    # 2 月凭证也一并审核，保证后续期间数据干净
    entries2 = check(client.get("/api/inventory/entries", headers=admin, params={"period": "2026-02", "size": 100}))["rows"]
    for e in entries2:
        if e["status"] == "submitted" and e["voucher_id"] and e["voucher_status"] == "draft":
            audit(e["voucher_id"])

    rec = check(client.get("/api/inventory/reconcile", headers=admin, params={"period": "2026-01"}))
    # FIFO 70 + 月末加权 (160+40=200) + 个别计价 (220 + 330 + 300 = 850) = 1120
    assert rec["ok"] is True and rec["total_stock"] == 1120.0 and rec["total_ledger"] == 1120.0, rec
    ok("勾稽：全部凭证审核后，2026-01 存货台账 = 总账 = 1120.00 元（FIFO 70 + 月末加权 200 + 个别计价 850）")

    # 结存报表按最新成本展示
    bal = check(client.get("/api/inventory/balances", headers=admin, params={"period": "2026-01"}))
    bmap = {(r["item_code"], r["warehouse_id"]): r for r in bal["rows"]}
    assert bmap[("S001", wh1["id"])]["amount"] == 520.0 and bmap[("S001", wh2["id"])]["amount"] == 330.0, bal
    assert bmap[("M001", wh1["id"])]["amount"] == 160.0 and bmap[("M001", wh2["id"])]["amount"] == 40.0, bal
    assert bmap[("F001", wh1["id"])]["amount"] == 40.0 and bmap[("F001", wh2["id"])]["amount"] == 30.0, bal
    ok("结存表：各计价方法下按仓库结存金额与明细账一致")

print(f"\nP2 计价方法测试全部通过：{PASSED} 项检查")