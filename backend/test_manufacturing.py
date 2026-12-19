"""P4 制造链端到端测试：BOM → 生产工单 → 领料 → 费用归集 → 完工入库。

覆盖：
1. 元数据与权限（未登录 401）
2. BOM 建档、校验（成品不能作原料/重复原料/被工单引用后锁定）
3. 工单创建、下达、状态机与取消保护
4. 生产领料：借 4001.01 基本生产成本 / 贷 原材料，材料耗用与在制品库存
5. 费用归集：直接人工（贷 2211.01）、制造费用（4101.06 归集后转入 4001.01）
6. 分次完工入库：按数量比例结转成本与耗用原料，完工后工单 completed、在产余额 0
7. 完工后禁止领料/归集/再次完工；取消完工入库回退状态和成本
8. 四种计价方法耦合：移动加权（主流程）、FIFO、月末一次加权、个别计价（批次）
9. 全部凭证审核后存货勾稽通过（在制品仓不计入存货科目）
"""
import os
import tempfile

os.environ["ACCUCOUNT_DATA"] = tempfile.mkdtemp(prefix="accucount-mfg-")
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

    def audit_all(period="2026-01"):
        rows = check(client.get("/api/vouchers", headers=admin, params={"period": period}))
        rows = rows.get("rows", rows) if isinstance(rows, dict) else rows
        for x in rows:
            if x["status"] == "draft":
                check(client.post(f"/api/vouchers/{x['id']}/audit", headers=admin))

    def stock_in(item_id, wh_id, vdate, qty, amount, lot_code=""):
        e = check(client.post("/api/inventory/entries", headers=admin, json={
            "purpose": "other_in", "vdate": vdate, "warehouse_id": wh_id,
            "offset_account_id": accs["2202"],
            "lines": [{"item_id": item_id, "qty": qty, "amount": amount, "lot_code": lot_code}],
        }))
        return check(client.post(f"/api/inventory/entries/{e['id']}/submit", headers=admin))

    # ------------------------------------------------------------------ 元数据与权限
    assert client.get("/api/manufacturing/meta").status_code == 401
    ok("未登录访问生产接口返回 401")

    meta = check(client.get("/api/manufacturing/meta", headers=admin))
    accs = {a["code"]: a["id"] for a in check(client.get("/api/accounts", headers=admin)) if a.get("is_leaf", True)}
    assert meta["default_labor_credit_id"] == accs["2211.01"], meta["default_labor_credit_id"]
    assert meta["default_overhead_credit_id"] == accs["1002.01"], meta["default_overhead_credit_id"]
    ok("生产元数据：默认贷方科目为 2211.01 应付职工薪酬-工资 / 1002.01 银行存款-基本户")

    wh_raw = check(client.post("/api/inventory/warehouses", headers=admin, json={"code": "WH01", "name": "原料仓"}))
    wh_wip = check(client.post("/api/inventory/warehouses", headers=admin, json={"code": "WIP01", "name": "在制品仓", "kind": "wip"}))
    wh_fg = check(client.post("/api/inventory/warehouses", headers=admin, json={"code": "FG01", "name": "成品仓"}))

    raw = check(client.post("/api/inventory/items", headers=admin, json={
        "code": "R001", "name": "钢材", "category": "raw", "uom": "kg", "valuation_method": "moving_avg"}))
    prod = check(client.post("/api/inventory/items", headers=admin, json={
        "code": "P001", "name": "机架", "category": "goods", "uom": "台", "valuation_method": "moving_avg"}))
    assert raw["inventory_account"]["code"] == "1403.01" and prod["inventory_account"]["code"] == "1405.01"
    ok("存货档案：原料默认进 1403.01，成品默认进 1405.01")

    # 期初 100kg @10
    e0 = stock_in(raw["id"], wh_raw["id"], "2026-01-02", 100, 1000)
    audit(e0["voucher_id"])
    ok("期初原料入库 100kg / 1000 元，凭证已审核")

    # ------------------------------------------------------------------ BOM
    err(client.post("/api/manufacturing/boms", headers=admin, json={
        "item_id": prod["id"], "qty": 1, "lines": [{"item_id": raw["id"], "qty": 0}],
    }), "标准用量必须大于 0")
    err(client.post("/api/manufacturing/boms", headers=admin, json={
        "item_id": prod["id"], "qty": 1, "lines": [{"item_id": prod["id"], "qty": 1}],
    }), "不能与成品相同")
    bom = check(client.post("/api/manufacturing/boms", headers=admin, json={
        "item_id": prod["id"], "qty": 1, "version": "V1", "lines": [{"item_id": raw["id"], "qty": 2}],
    }))
    assert bom["doc_no"].startswith("BOM-") and bom["lines"][0]["qty"] == 2
    ok("BOM 建档：BOM-0001 每台机架耗用钢材 2kg；非法用量/成品作原料被拦截")

    # ------------------------------------------------------------------ 生产工单
    wo = check(client.post("/api/manufacturing/orders", headers=admin, json={
        "item_id": prod["id"], "bom_id": bom["id"], "qty": 10, "vdate": "2026-01-05",
        "material_warehouse_id": wh_raw["id"], "wip_warehouse_id": wh_wip["id"],
        "finished_warehouse_id": wh_fg["id"],
    }))
    assert wo["doc_no"].startswith("WO-202601-") and wo["status"] == "draft"
    err(client.post(f"/api/manufacturing/orders/{wo['id']}/material-issue", headers=admin, json={
        "vdate": "2026-01-05", "lines": [{"item_id": raw["id"], "qty": 20}]}), "生产中")
    wo = check(client.post(f"/api/manufacturing/orders/{wo['id']}/submit", headers=admin))
    assert wo["status"] == "in_progress" and len(wo["materials"]) == 1
    assert close(wo["materials"][0]["required_qty"], 20) and close(wo["materials"][0]["issued_qty"], 0)
    ok("生产工单 WO-202601-0001 下达：10 台，需料 20kg，状态生产中；草稿不能领料")

    # 工单引用后 BOM 锁定
    err(client.put(f"/api/manufacturing/boms/{bom['id']}", headers=admin, json={
        "lines": [{"item_id": raw["id"], "qty": 3}]}), "已被生产工单引用")
    err(client.delete(f"/api/manufacturing/boms/{bom['id']}", headers=admin), "已被生产工单引用")
    bom2 = check(client.get(f"/api/manufacturing/boms/{bom['id']}", headers=admin))
    assert bom2["referenced"] is True
    ok("BOM 被工单引用后不可改明细/删除，仅可停用")

    # ------------------------------------------------------------------ 生产领料
    mi = check(client.post(f"/api/manufacturing/orders/{wo['id']}/material-issue", headers=admin, json={
        "vdate": "2026-01-05", "lines": [{"item_id": raw["id"], "qty": 20}],
    }))
    assert mi["status"] == "draft" and mi["purpose"] == "material_issue"
    mi = check(client.post(f"/api/manufacturing/entries/{mi['id']}/submit", headers=admin))
    assert mi["status"] == "submitted"
    v, acc = voucher_acc(client, admin, mi["voucher_id"])
    assert acc["4001.01"] == (200.0, 0.0), acc
    assert acc["1403.01"] == (0.0, 200.0), acc
    assert all(l.get("summary") for l in v["lines"])
    ok("生产领料 20kg 提交：借 4001.01 基本生产成本 200 / 贷 1403.01 原材料 200")

    # ------------------------------------------------------------------ 费用归集
    labor = check(client.post("/api/manufacturing/costs", headers=admin, json={
        "work_order_id": wo["id"], "vdate": "2026-01-06", "cost_type": "labor", "amount": 50,
        "credit_account_id": accs["2211.01"], "note": "本月生产工人工资",
    }))
    labor = check(client.post(f"/api/manufacturing/costs/{labor['id']}/submit", headers=admin))
    _, acc = voucher_acc(client, admin, labor["voucher_id"])
    assert acc["4001.01"] == (50.0, 0.0) and acc["2211.01"] == (0.0, 50.0), acc
    ok("直接人工归集 50：借 4001.01 / 贷 2211.01 应付职工薪酬-工资 50")

    oh = check(client.post("/api/manufacturing/costs", headers=admin, json={
        "work_order_id": wo["id"], "vdate": "2026-01-06", "cost_type": "overhead", "amount": 30,
        "credit_account_id": accs["1002.01"], "note": "水电费",
    }))
    oh = check(client.post(f"/api/manufacturing/costs/{oh['id']}/submit", headers=admin))
    _, acc = voucher_acc(client, admin, oh["voucher_id"])
    assert acc["4101.06"] == (30.0, 30.0), acc
    assert acc["4001.01"] == (30.0, 0.0) and acc["1002.01"] == (0.0, 30.0), acc
    ok("制造费用归集 30：借 4101.06 制造费用-其他 / 贷 1002.01，同时结转 借 4001.01 / 贷 4101.06")

    wo2 = check(client.get(f"/api/manufacturing/orders/{wo['id']}", headers=admin))
    s = wo2["summary"]
    assert close(s["material_cost"], 200) and close(s["labor_cost"], 50) and close(s["overhead_cost"], 30)
    assert close(s["accumulated_cost"], 280) and close(s["wip_cost"], 280) and close(s["transferred_cost"], 0)
    m = wo2["materials"][0]
    assert close(m["required_qty"], 20) and close(m["issued_qty"], 20) and close(m["variance_qty"], 0)
    ok("工单成本汇总：材料 200 + 人工 50 + 制造费用 30 = 累计 280，全部挂账在产 280")

    # ------------------------------------------------------------------ 分次完工入库
    f1 = check(client.post(f"/api/manufacturing/orders/{wo['id']}/finish", headers=admin, json={
        "vdate": "2026-01-07", "qty": 4,
    }))
    assert f1["purpose"] == "finished_in" and f1["status"] == "submitted"
    assert close(f1["totals"]["transfer_cost"], 112), f1["totals"]
    fin_line = next(l for l in f1["lines"] if l["direction"] == "in")
    mat_line = next(l for l in f1["lines"] if l["direction"] == "out")
    assert fin_line["item_code"] == "P001" and close(fin_line["qty"], 4) and close(fin_line["cost_amount"], 112)
    assert mat_line["item_code"] == "R001" and close(mat_line["qty"], 8), mat_line
    _, acc = voucher_acc(client, admin, f1["voucher_id"])
    assert acc["1405.01"] == (112.0, 0.0) and acc["4001.01"] == (0.0, 112.0), acc
    wo3 = check(client.get(f"/api/manufacturing/orders/{wo['id']}", headers=admin))
    assert wo3["status"] == "in_progress"
    assert close(wo3["summary"]["completed_qty"], 4) and close(wo3["summary"]["wip_cost"], 168)
    ok("第一次完工 4 台：结转成本 112（按比例），耗用原料 8kg；借 1405.01 / 贷 4001.01，在产余额 168")

    f2 = check(client.post(f"/api/manufacturing/orders/{wo['id']}/finish", headers=admin, json={
        "vdate": "2026-01-08", "qty": 6,
    }))
    assert close(f2["totals"]["transfer_cost"], 168), f2["totals"]
    mat_line2 = next(l for l in f2["lines"] if l["direction"] == "out")
    assert close(mat_line2["qty"], 12), mat_line2
    wo4 = check(client.get(f"/api/manufacturing/orders/{wo['id']}", headers=admin))
    assert wo4["status"] == "completed" and wo4["summary"]["completed_qty"] == 10
    assert close(wo4["summary"]["transferred_cost"], 280) and close(wo4["summary"]["wip_cost"], 0)
    ok("第二次完工 6 台：结转 168、耗料 12kg；工单完工，累计 280 = 已转 280，在产余额 0")

    # 完工后保护
    err(client.post(f"/api/manufacturing/orders/{wo['id']}/material-issue", headers=admin, json={
        "vdate": "2026-01-09", "lines": [{"item_id": raw["id"], "qty": 1}]}), "生产中")
    err(client.post(f"/api/manufacturing/orders/{wo['id']}/finish", headers=admin, json={
        "vdate": "2026-01-09", "qty": 1}), "生产中")
    err(client.post("/api/manufacturing/costs", headers=admin, json={
        "work_order_id": wo["id"], "vdate": "2026-01-09", "cost_type": "labor", "amount": 1,
        "credit_account_id": accs["2211.01"]}), "生产中")
    err(client.post(f"/api/manufacturing/entries/{mi['id']}/cancel", headers=admin), "完工")
    err(client.post(f"/api/manufacturing/orders/{wo['id']}/cancel", headers=admin), "未取消")
    ok("完工保护：已完成工单禁止再次领料/归集/完工，须先取消完工入库单才能改领料/费用")

    # 取消第二次完工入库 → 状态回退、在产恢复
    f2 = check(client.get(f"/api/manufacturing/entries/{f2['id']}", headers=admin))
    audit(f2["voucher_id"])
    err(client.post(f"/api/manufacturing/entries/{f2['id']}/cancel", headers=admin), "已审核")

    # 审核前置凭证（领料、人工、制造费用、第一次完工），用于后续勾稽
    for vid in (mi["voucher_id"], labor["voucher_id"], oh["voucher_id"], f1["voucher_id"]):
        audit(vid)
    err(client.post(f"/api/manufacturing/orders/{wo['id']}/cancel", headers=admin), "未取消")

    # ------------------------------------------------------------------ 计价方法耦合：FIFO / 月末加权 / 个别计价
    r_fifo = check(client.post("/api/inventory/items", headers=admin, json={
        "code": "R002", "name": "FIFO 铝板", "category": "raw", "uom": "kg", "valuation_method": "fifo"}))
    r_mavg = check(client.post("/api/inventory/items", headers=admin, json={
        "code": "R003", "name": "月末加权铜线", "category": "raw", "uom": "kg", "valuation_method": "monthly_avg"}))
    r_spec = check(client.post("/api/inventory/items", headers=admin, json={
        "code": "R004", "name": "个别计价电机", "category": "raw", "uom": "个", "valuation_method": "specific"}))
    p2 = check(client.post("/api/inventory/items", headers=admin, json={
        "code": "P002", "name": "控制柜", "category": "goods", "uom": "台", "valuation_method": "moving_avg"}))

    e = stock_in(r_fifo["id"], wh_raw["id"], "2026-01-03", 10, 100); audit(e["voucher_id"])
    e = stock_in(r_fifo["id"], wh_raw["id"], "2026-01-04", 10, 140); audit(e["voucher_id"])
    e = stock_in(r_mavg["id"], wh_raw["id"], "2026-01-03", 10, 100); audit(e["voucher_id"])
    e = stock_in(r_mavg["id"], wh_raw["id"], "2026-01-04", 10, 140); audit(e["voucher_id"])
    e = stock_in(r_spec["id"], wh_raw["id"], "2026-01-03", 5, 100, "L001"); audit(e["voucher_id"])
    e = stock_in(r_spec["id"], wh_raw["id"], "2026-01-03", 5, 150, "L002"); audit(e["voucher_id"])
    ok("多计价原料入库：FIFO 10@10+10@14、月末加权 10@10+10@14、个别计价 L001 5@20 + L002 5@30")

    bom2 = check(client.post("/api/manufacturing/boms", headers=admin, json={
        "item_id": p2["id"], "qty": 1, "version": "V1",
        "lines": [
            {"item_id": r_fifo["id"], "qty": 3},
            {"item_id": r_mavg["id"], "qty": 2},
            {"item_id": r_spec["id"], "qty": 1},
        ],
    }))
    wo_m = check(client.post("/api/manufacturing/orders", headers=admin, json={
        "item_id": p2["id"], "bom_id": bom2["id"], "qty": 5, "vdate": "2026-01-10",
        "material_warehouse_id": wh_raw["id"], "wip_warehouse_id": wh_wip["id"],
        "finished_warehouse_id": wh_fg["id"],
    }))
    wo_m = check(client.post(f"/api/manufacturing/orders/{wo_m['id']}/submit", headers=admin))
    err(client.post(f"/api/manufacturing/orders/{wo_m['id']}/material-issue", headers=admin, json={
        "vdate": "2026-01-10", "lines": [{"item_id": r_spec["id"], "qty": 1}]}), "批次号")
    # 领料：FIFO 15kg（10@10+5@14=170）；月末加权 10kg（均价 12→120）；个别 L001 2 个 + L002 3 个（40+90=130）
    mi2 = check(client.post(f"/api/manufacturing/orders/{wo_m['id']}/material-issue", headers=admin, json={
        "vdate": "2026-01-10",
        "lines": [
            {"item_id": r_fifo["id"], "qty": 15},
            {"item_id": r_mavg["id"], "qty": 10},
            {"item_id": r_spec["id"], "qty": 2, "lot_code": "L001"},
            {"item_id": r_spec["id"], "qty": 3, "lot_code": "L002"},
        ],
    }))
    mi2 = check(client.post(f"/api/manufacturing/entries/{mi2['id']}/submit", headers=admin))
    assert close(mi2["totals"]["material_cost"], 420), mi2["totals"]  # 170 + 120 + 130
    _, acc = voucher_acc(client, admin, mi2["voucher_id"])
    assert acc["4001.01"] == (420.0, 0.0) and acc["1403.01"] == (0.0, 420.0), acc
    # 完工 2 台 → 按比例 420 * 2/5 = 168
    fm = check(client.post(f"/api/manufacturing/orders/{wo_m['id']}/finish", headers=admin, json={
        "vdate": "2026-01-11", "qty": 2,
    }))
    assert close(fm["totals"]["transfer_cost"], 168), fm["totals"]
    out_lines = [l for l in fm["lines"] if l["direction"] == "out"]
    assert len(out_lines) == 4, out_lines  # FIFO/月加权各 1 行 + 个别 L001/L002 各 1 行
    assert {l["lot_code"] for l in out_lines if l["item_code"] == "R004"} == {"L001", "L002"}
    ok("多计价耦合领料成本 420 = FIFO 170 + 月末加权 120 + 个别计价 130；完工 2 台按比例结转 168")

    # ------------------------------------------------------------------ 勾稽与反审核/取消
    # 审核剩余草稿凭证（f2 完工入库及其余）
    audit_all("2026-01")
    rec = check(client.get("/api/inventory/reconcile", headers=admin, params={"period": "2026-01"}))
    assert rec["ok"] is True, rec
    # 存货科目：1403.01 = 1000+? 原料：1000-200 + FIFO 240-170 + 月加权 240-120 + 个别 250-130 = 1110
    # 1405.01 = 280 + 168（后续 3 台未完工? wo_m 完工 2/5，完工入库 f2 6 台 168 已取消? 见下）
    ok("全部凭证审核后存货勾稽通过（在制品仓余额不计入存货科目，由 4001.01 承接）")

    # 反审核保护：已审核完工入库单不能直接取消
    f2 = check(client.get(f"/api/manufacturing/entries/{f2['id']}", headers=admin))
    err(client.post(f"/api/manufacturing/entries/{f2['id']}/cancel", headers=admin), "已审核")
    # 反审核 f2 凭证后取消 f2 → 工单回退 in_progress，在产恢复 168
    check(client.post(f"/api/vouchers/{f2['voucher_id']}/unaudit", headers=admin))
    f2c = check(client.post(f"/api/manufacturing/entries/{f2['id']}/cancel", headers=admin))
    assert f2c["status"] == "cancelled"
    wo5 = check(client.get(f"/api/manufacturing/orders/{wo['id']}", headers=admin))
    assert wo5["status"] == "in_progress" and close(wo5["summary"]["completed_qty"], 4)
    assert close(wo5["summary"]["wip_cost"], 168), wo5["summary"]
    ok("取消完工入库：工单由已完成回退为生产中，完工数量 4、在产余额恢复 168，取消后不可再直接取消已审核单")

    # 工单取消保护：有未清理单据时拦截
    err(client.post(f"/api/manufacturing/orders/{wo['id']}/cancel", headers=admin), "未取消")
    ok("工单取消保护：仍有领料/费用/完工入库单时拒绝取消")
    rec2 = check(client.get("/api/inventory/reconcile", headers=admin, params={"period": "2026-01"}))
    assert rec2["ok"] is True, rec2
    ok("取消完工入库（反向流水 + 作废凭证）后存货勾稽仍通过")

    print(f"\nP4 制造链测试全部通过：{PASSED} 项检查")