"""为临时账套准备一批有代表性的业务数据，让猴子能点进抽屉/弹窗/确认框。"""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any


def _call(base: str, method: str, path: str, token: str | None = None, body: Any = None):
    data = None
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if body is not None:
        data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(base + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            raw = r.read().decode("utf-8")
            return r.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            return e.code, json.loads(raw)
        except Exception:  # noqa: BLE001
            return e.code, raw


def _ok_codes(code: int) -> bool:
    return 200 <= code < 300 or code in (400, 409)


def seed_fixture(base_url: str) -> None:
    base = base_url.rstrip("/")
    code, login = _call(base, "POST", "/api/login", body={"username": "admin", "password": "admin123"})
    if code != 200:
        raise RuntimeError(f"fixture 登录失败: {code} {login}")
    token = login["token"]

    _, meta = _call(base, "GET", "/api/meta", token)
    open_period = (meta or {}).get("open_period") or "2026-12"
    vdate = f"{open_period}-05"

    _, accounts = _call(base, "GET", "/api/accounts", token)
    acc_list = accounts if isinstance(accounts, list) else []
    leafs = [a for a in acc_list if a.get("is_leaf")]
    by_code = {a["code"]: a for a in acc_list}

    def pick(prefix: str, fallback_idx: int = 0):
        for a in leafs:
            if a["code"].startswith(prefix):
                return a
        return leafs[fallback_idx % max(len(leafs), 1)]

    exp_acc = pick("5602")
    bank_acc = next((by_code[c] for c in ("1002.01", "1002", "1001") if c in by_code), None) or pick("1002")
    # 如果 1002 是汇总科目，换个叶子银行/现金科目
    if not bank_acc.get("is_leaf"):
        bank_acc = pick("1002") if any(a["code"].startswith("1002") for a in leafs) else pick("1001")

    # 1) 两张未审核草稿凭证（触发审核、删除、复制、下拉菜单）
    for i in range(2):
        code, r = _call(base, "POST", "/api/vouchers", token, {
            "date": vdate, "word": "记", "note": "猴子测试草稿",
            "lines": [
                {"summary": f"猴子测试费用 {i + 1}", "account_id": exp_acc["id"], "debit": 8800 + i * 100, "credit": 0},
                {"summary": f"猴子测试费用 {i + 1}", "account_id": bank_acc["id"], "debit": 0, "credit": 8800 + i * 100},
            ],
        })
        if not _ok_codes(code):
            print(f"[fixture] 创建凭证失败（忽略）: {code} {str(r)[:120]}")

    # 2) 往来单位
    partners = {}
    for ptype, code_txt, name in (
        ("supplier", "MON-SUP", "猴子测试供应商"),
        ("customer", "MON-CUS", "猴子测试客户"),
    ):
        code, r = _call(base, "POST", "/api/partners", token, {
            "ptype": ptype, "code": code_txt, "name": name, "tax_rate": 1300,
        })
        if isinstance(r, dict) and r.get("id"):
            partners[ptype] = r

    # 3) AI 发票台账 + 草稿
    company = (meta or {}).get("company") or {}
    tax_no = company.get("tax_no") or "91420100MONKEY01"
    created_invoices = []
    for i, (itype, number, seller, amount, tax_amount, total, rate, direction, category) in enumerate([
        ("normal", "MON-0001", "猴子测试办公用品有限公司", 100.0, 13.0, 113.0, 1300, "input", "expense"),
        ("normal", "MON-0002", "猴子测试差旅服务有限公司", 200.0, 12.0, 212.0, 600, "input", "expense"),
    ]):
        code, r = _call(base, "POST", "/api/ai/invoices", token, {
            "invoice_type": itype, "invoice_code": "4200009999", "invoice_number": number,
            "invoice_date": vdate, "seller_name": seller, "seller_tax_no": "91420100SELLERMON",
            "buyer_name": company.get("name") or "猴子测试公司", "buyer_tax_no": tax_no,
            "amount": amount, "tax_amount": tax_amount, "total_amount": total, "tax_rate": rate,
            "direction": direction, "category": category, "remark": "猴子测试票据",
        })
        if code in (200, 201) and isinstance(r, dict):
            created_invoices.append(r)
        elif code == 409:
            _, rows = _call(base, "GET", "/api/ai/invoices?size=100", token)
            rows = (rows or {}).get("rows") or []
            hit = next((x for x in rows if x.get("invoice_number") == number), None)
            if hit:
                created_invoices.append(hit)
    if created_invoices:
        code, r = _call(base, "POST", f"/api/ai/invoices/{created_invoices[0]['id']}/generate-draft", token)
        if code not in (200, 201):
            print(f"[fixture] 生成 AI 草稿失败（忽略）: {code} {str(r)[:100]}")

    # 4) 库存：仓库 + 存货 + 未提交的其他入库单
    code, wh = _call(base, "POST", "/api/inventory/warehouses", token, {"code": "MON-WH", "name": "猴子测试仓"})
    code2, item = _call(base, "POST", "/api/inventory/items", token, {
        "code": "MON-ITEM", "name": "猴子测试物料", "category": "goods", "uom": "件",
        "tax_rate": 1300, "valuation_method": "moving_avg",
    })
    if isinstance(wh, dict) and wh.get("id") and isinstance(item, dict) and item.get("id"):
        offset = next((by_code[c] for c in ("2202", "1002.01", "1002") if c in by_code), bank_acc)
        code, entry = _call(base, "POST", "/api/inventory/entries", token, {
            "purpose": "other_in", "vdate": vdate, "warehouse_id": wh["id"],
            "offset_account_id": offset["id"],
            "lines": [{"item_id": item["id"], "qty": 3, "amount": 120.0}],
        })
        if code not in (200, 201):
            print(f"[fixture] 创建库存单失败（忽略）: {code} {str(entry)[:100]}")
    elif not _ok_codes(code) or not _ok_codes(code2):
        print(f"[fixture] 仓库/存货创建失败（忽略）: {code} {code2}")

    # 5) 购销草稿订单
    sup = partners.get("supplier") or next((p for p in (_call(base, "GET", "/api/partners", token)[1] or []) if p.get("ptype") == "supplier"), None)
    if sup and isinstance(item, dict) and item.get("id"):
        code, order = _call(base, "POST", "/api/trade/orders?kind=purchase", token, {
            "vdate": vdate, "partner_id": sup["id"], "note": "猴子测试采购订单",
            "lines": [{"item_id": item["id"], "qty": 2, "unit_price": 50.0, "tax_rate": 1300}],
        })
        if code not in (200, 201):
            print(f"[fixture] 创建采购订单失败（忽略）: {code} {str(order)[:100]}")

    # 6) 固定资产（让折旧按钮/确认框可用）
    code, asset = _call(base, "POST", "/api/assets", token, {
        "name": "猴子测试电脑", "category": "电子设备", "original_value": 6000.0,
        "useful_months": 36, "method": "straight", "in_service_date": f"{open_period}-01",
        "status": "in_use",
    })
    if code not in (200, 201):
        print(f"[fixture] 创建固定资产失败（忽略）: {code} {str(asset)[:100]}")