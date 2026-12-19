"""库存域 HTTP 接口：存货、仓库、库存单据、库存流水、结存、勾稽。

接口金额单位为元，内部引擎使用分；数量为元单位（引擎内部 ×1000）。
"""
from __future__ import annotations

from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from .. import inventory as inv
from ..api import api_access_guard, log
from ..auth import current_user
from ..db import get_db
from ..models import Account, Company, Partner, Voucher
from ..models_inventory import Item, StockEntry, StockEntryLine, StockLedgerEntry, Warehouse
from ..util import from_cents

router = APIRouter(prefix="/api/inventory", dependencies=[Depends(api_access_guard)])

STATUS_LABELS = {"draft": "草稿", "submitted": "已提交", "cancelled": "已取消"}


# ------------------------------------------------------------------ 输出格式
def _item_out(item: Item, accs: dict[int, Account] | None = None) -> dict:
    accs = accs or {}

    def acc_brief(aid):
        a = accs.get(aid) if aid else None
        return {"id": aid, "code": a.code if a else "", "name": a.name if a else ""}

    return {
        "id": item.id,
        "code": item.code,
        "name": item.name,
        "spec": item.spec,
        "category": item.category,
        "category_label": inv.ITEM_CATEGORIES.get(item.category, item.category),
        "uom": item.uom,
        "tax_rate": item.tax_rate,
        "valuation_method": item.valuation_method,
        "valuation_method_label": inv.VALUATION_METHODS.get(item.valuation_method, item.valuation_method),
        "inventory_account_id": item.inventory_account_id,
        "inventory_account": acc_brief(item.inventory_account_id),
        "income_account_id": item.income_account_id,
        "cost_account_id": item.cost_account_id,
        "enabled": bool(item.enabled),
        "remark": item.remark,
    }


def _warehouse_out(wh: Warehouse) -> dict:
    return {
        "id": wh.id,
        "code": wh.code,
        "name": wh.name,
        "kind": wh.kind,
        "kind_label": inv.WAREHOUSE_KINDS.get(wh.kind, wh.kind),
        "enabled": bool(wh.enabled),
        "remark": wh.remark,
    }


def _entry_out(db, entry: StockEntry, with_lines: bool = True) -> dict:
    item_ids = {l.item_id for l in entry.lines} if with_lines else set()
    items = {i.id: i for i in db.scalars(select(Item).where(Item.id.in_(item_ids))).all()} if item_ids else {}
    voucher = db.get(Voucher, entry.voucher_id) if entry.voucher_id else None
    accs = {}
    if entry.offset_account_id:
        a = db.get(Account, entry.offset_account_id)
        if a:
            accs[a.id] = a
    data = {
        "id": entry.id,
        "doc_no": entry.doc_no,
        "purpose": entry.purpose,
        "purpose_label": inv.PURPOSES.get(entry.purpose, entry.purpose),
        "vdate": entry.vdate.isoformat() if entry.vdate else "",
        "period": entry.period,
        "status": entry.status,
        "status_label": STATUS_LABELS.get(entry.status, entry.status),
        "warehouse_id": entry.from_warehouse_id if entry.purpose == "other_out" else entry.to_warehouse_id,
        "from_warehouse_id": entry.from_warehouse_id,
        "to_warehouse_id": entry.to_warehouse_id,
        "offset_account_id": entry.offset_account_id,
        "partner_id": entry.partner_id,
        "partner_name": (db.get(Partner, entry.partner_id).name if entry.partner_id else ""),
        "source_doc_type": entry.source_doc_type,
        "source_doc_id": entry.source_doc_id,
        "offset_account": (
            {"id": entry.offset_account_id, "code": accs[entry.offset_account_id].code, "name": accs[entry.offset_account_id].name}
            if entry.offset_account_id in accs else None
        ),
        "note": entry.note,
        "maker": entry.maker,
        "voucher_id": entry.voucher_id,
        "voucher_no": f"{voucher.word}-{voucher.seq:04d}" if voucher else "",
        "voucher_status": voucher.status if voucher else "",
        "created_at": entry.created_at.isoformat() if entry.created_at else "",
        "submitted_at": entry.submitted_at.isoformat() if entry.submitted_at else "",
        "cancelled_at": entry.cancelled_at.isoformat() if entry.cancelled_at else "",
    }
    if with_lines:
        data["lines"] = [
            {
                "id": l.id,
                "line_no": l.line_no,
                "item_id": l.item_id,
                "item_code": items[l.item_id].code if l.item_id in items else "",
                "item_name": items[l.item_id].name if l.item_id in items else "",
                "uom": items[l.item_id].uom if l.item_id in items else "",
                "qty": inv.from_qty_milli(l.qty),
                "amount": from_cents(l.amount) if l.amount is not None else None,
                "unit_price": from_cents(l.unit_price) if l.unit_price else None,
                "tax_rate": l.tax_rate or 0,
                "lot_code": l.lot_code or "",
                "note": l.note,
            }
            for l in entry.lines
        ]
    return data


def _period_or_400(period: str | None) -> str:
    if not period:
        raise HTTPException(400, "请指定期间（YYYY-MM）")
    return period


# ------------------------------------------------------------------ 元数据
@router.get("/meta")
def inventory_meta(db=Depends(get_db), user=Depends(current_user)):
    company = db.scalar(select(Company).limit(1))
    accounts = db.scalars(
        select(Account).where(Account.is_leaf.is_(True), Account.enabled.is_(True)).order_by(Account.code)
    ).all()
    accs = {a.id: a for a in accounts}
    items = db.scalars(select(Item).order_by(Item.code)).all()
    whs = db.scalars(select(Warehouse).order_by(Warehouse.code)).all()
    return {
        "company": {
            "id": company.id if company else None,
            "name": company.name if company else "",
            "taxpayer_type": getattr(company, "taxpayer_type", "general") if company else "general",
            "taxpayer_type_label": {"general": "一般纳税人", "small_scale": "小规模纳税人"}.get(
                getattr(company, "taxpayer_type", "general") if company else "general", ""
            ),
        },
        "purposes": [
            {"value": k, "label": v, "supported": k in inv.SUPPORTED_PURPOSES}
            for k, v in inv.PURPOSES.items()
        ],
        "item_categories": [{"value": k, "label": v} for k, v in inv.ITEM_CATEGORIES.items()],
        "valuation_methods": [
            {"value": k, "label": v, "supported": k in inv.SUPPORTED_VALUATION_METHODS}
            for k, v in inv.VALUATION_METHODS.items()
        ],
        "warehouse_kinds": [{"value": k, "label": v} for k, v in inv.WAREHOUSE_KINDS.items()],
        "accounts": [
            {"id": a.id, "code": a.code, "name": a.name, "cat": a.cat, "direction": a.direction}
            for a in accounts
        ],
        "inventory_accounts": [
            {"id": a.id, "code": a.code, "name": a.name}
            for a in accounts
            if a.cat == "asset" and a.direction == "dr"
        ],
        "items": [_item_out(i, accs) for i in items],
        "warehouses": [_warehouse_out(w) for w in whs],
    }


# ------------------------------------------------------------------ 存货档案
class ItemIn(BaseModel):
    code: str = ""
    name: str = ""
    spec: str = ""
    category: Literal["raw", "goods", "packaging", "consumable", "other"] = "goods"
    uom: str = "个"
    tax_rate: int = 1300
    valuation_method: Literal["moving_avg", "fifo", "monthly_avg", "specific"] = "moving_avg"
    inventory_account_id: Optional[int] = None
    income_account_id: Optional[int] = None
    cost_account_id: Optional[int] = None
    enabled: bool = True
    remark: str = ""


class ItemPatch(BaseModel):
    code: Optional[str] = None
    name: Optional[str] = None
    spec: Optional[str] = None
    category: Optional[Literal["raw", "goods", "packaging", "consumable", "other"]] = None
    uom: Optional[str] = None
    tax_rate: Optional[int] = None
    valuation_method: Optional[Literal["moving_avg", "fifo", "monthly_avg", "specific"]] = None
    inventory_account_id: Optional[int] = None
    income_account_id: Optional[int] = None
    cost_account_id: Optional[int] = None
    enabled: Optional[bool] = None
    remark: Optional[str] = None


@router.get("/items")
def list_items(db=Depends(get_db), user=Depends(current_user)):
    accs = {a.id: a for a in db.scalars(select(Account)).all()}
    items = db.scalars(select(Item).order_by(Item.code)).all()
    rows = []
    for i in items:
        d = _item_out(i, accs)
        # 附带当前结存合计
        qty = db.scalar(select(func.coalesce(func.sum(StockLedgerEntry.qty), 0)).where(StockLedgerEntry.item_id == i.id)) or 0
        amt = db.scalar(select(func.coalesce(func.sum(StockLedgerEntry.amount), 0)).where(StockLedgerEntry.item_id == i.id)) or 0
        d["stock_qty"] = inv.from_qty_milli(int(qty))
        d["stock_amount"] = from_cents(int(amt))
        rows.append(d)
    return {"rows": rows}


@router.post("/items")
def create_item(body: ItemIn, db=Depends(get_db), user=Depends(current_user)):
    try:
        item = inv.create_item(db, body.model_dump())
        log(db, user, "inventory.item.create", item.code, item.name)
        db.commit()
    except inv.InventoryError as e:
        db.rollback()
        raise HTTPException(400, str(e))
    accs = {a.id: a for a in db.scalars(select(Account)).all()}
    db.refresh(item)
    return _item_out(item, accs)


@router.put("/items/{item_id}")
def update_item(item_id: int, body: ItemPatch, db=Depends(get_db), user=Depends(current_user)):
    item = db.get(Item, item_id)
    if not item:
        raise HTTPException(404, "存货不存在")
    try:
        inv.update_item(db, item, body.model_dump(exclude_unset=True))
        log(db, user, "inventory.item.update", item.code, item.name)
        db.commit()
    except inv.InventoryError as e:
        db.rollback()
        raise HTTPException(400, str(e))
    accs = {a.id: a for a in db.scalars(select(Account)).all()}
    db.refresh(item)
    return _item_out(item, accs)


# ------------------------------------------------------------------ 仓库档案
class WarehouseIn(BaseModel):
    code: str = ""
    name: str = ""
    kind: Literal["normal", "wip", "consignment"] = "normal"
    enabled: bool = True
    remark: str = ""


class WarehousePatch(BaseModel):
    code: Optional[str] = None
    name: Optional[str] = None
    kind: Optional[Literal["normal", "wip", "consignment"]] = None
    enabled: Optional[bool] = None
    remark: Optional[str] = None


@router.get("/warehouses")
def list_warehouses(db=Depends(get_db), user=Depends(current_user)):
    rows = db.scalars(select(Warehouse).order_by(Warehouse.code)).all()
    return {"rows": [_warehouse_out(w) for w in rows]}


@router.post("/warehouses")
def create_warehouse(body: WarehouseIn, db=Depends(get_db), user=Depends(current_user)):
    try:
        wh = inv.create_warehouse(db, body.model_dump())
        log(db, user, "inventory.warehouse.create", wh.code, wh.name)
        db.commit()
    except inv.InventoryError as e:
        db.rollback()
        raise HTTPException(400, str(e))
    db.refresh(wh)
    return _warehouse_out(wh)


@router.put("/warehouses/{wh_id}")
def update_warehouse(wh_id: int, body: WarehousePatch, db=Depends(get_db), user=Depends(current_user)):
    wh = db.get(Warehouse, wh_id)
    if not wh:
        raise HTTPException(404, "仓库不存在")
    try:
        inv.update_warehouse(db, wh, body.model_dump(exclude_unset=True))
        log(db, user, "inventory.warehouse.update", wh.code, wh.name)
        db.commit()
    except inv.InventoryError as e:
        db.rollback()
        raise HTTPException(400, str(e))
    db.refresh(wh)
    return _warehouse_out(wh)


# ------------------------------------------------------------------ 库存单据
class EntryLineIn(BaseModel):
    item_id: Optional[int] = None
    qty: Optional[float] = None
    amount: Optional[float] = None
    unit_cost: Optional[float] = None
    lot_code: str = ""
    note: str = ""


class EntryIn(BaseModel):
    purpose: str
    vdate: str
    warehouse_id: Optional[int] = None
    from_warehouse_id: Optional[int] = None
    to_warehouse_id: Optional[int] = None
    offset_account_id: Optional[int] = None
    note: str = ""
    lines: list[EntryLineIn] = Field(default_factory=list)


class EntryPatch(BaseModel):
    purpose: Optional[str] = None
    vdate: Optional[str] = None
    warehouse_id: Optional[int] = None
    from_warehouse_id: Optional[int] = None
    to_warehouse_id: Optional[int] = None
    offset_account_id: Optional[int] = None
    note: Optional[str] = None
    lines: Optional[list[EntryLineIn]] = None


def _entry_payload(body) -> dict:
    data = body.model_dump(exclude_unset=True)
    if "lines" in data and data["lines"] is not None:
        data["lines"] = [dict(l) for l in data["lines"]]
    return data


@router.get("/entries")
def list_entries(status: str | None = None, purpose: str | None = None, period: str | None = None,
                 q: str | None = None, page: int = 1, size: int = 50,
                 db=Depends(get_db), user=Depends(current_user)):
    stmt = select(StockEntry)
    if status:
        stmt = stmt.where(StockEntry.status == status)
    if purpose:
        stmt = stmt.where(StockEntry.purpose == purpose)
    if period:
        stmt = stmt.where(StockEntry.period == period)
    if q:
        stmt = stmt.where(StockEntry.doc_no.like(f"%{q}%"))
    total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = db.scalars(
        stmt.order_by(StockEntry.vdate.desc(), StockEntry.id.desc()).offset((page - 1) * size).limit(size)
    ).all()
    return {"total": total, "page": page, "size": size, "rows": [_entry_out(db, e, with_lines=True) for e in rows]}


@router.get("/entries/{entry_id}")
def get_entry(entry_id: int, db=Depends(get_db), user=Depends(current_user)):
    e = db.get(StockEntry, entry_id)
    if not e:
        raise HTTPException(404, "库存单不存在")
    return _entry_out(db, e)


@router.post("/entries")
def create_entry(body: EntryIn, db=Depends(get_db), user=Depends(current_user)):
    if body.purpose in inv.TRADE_PURPOSES:
        raise HTTPException(400, f"「{inv.PURPOSES.get(body.purpose, body.purpose)}」请从购销管理模块创建，不能直接新建库存单")
    try:
        entry = inv.create_entry(db, _entry_payload(body), user)
        log(db, user, "inventory.entry.create", entry.doc_no, inv.PURPOSES.get(entry.purpose, entry.purpose))
        db.commit()
    except inv.InventoryError as e:
        db.rollback()
        raise HTTPException(400, str(e))
    db.refresh(entry)
    return _entry_out(db, entry)


@router.put("/entries/{entry_id}")
def update_entry(entry_id: int, body: EntryPatch, db=Depends(get_db), user=Depends(current_user)):
    entry = db.get(StockEntry, entry_id)
    if not entry:
        raise HTTPException(404, "库存单不存在")
    if entry.purpose in inv.TRADE_PURPOSES:
        raise HTTPException(400, "购销业务产生的库存单请在购销管理中操作对应业务单据")
    try:
        inv.update_entry(db, entry, _entry_payload(body))
        log(db, user, "inventory.entry.update", entry.doc_no, "")
        db.commit()
    except inv.InventoryError as e:
        db.rollback()
        raise HTTPException(400, str(e))
    db.refresh(entry)
    return _entry_out(db, entry)


@router.delete("/entries/{entry_id}")
def delete_entry(entry_id: int, db=Depends(get_db), user=Depends(current_user)):
    entry = db.get(StockEntry, entry_id)
    if not entry:
        raise HTTPException(404, "库存单不存在")
    if entry.purpose in inv.TRADE_PURPOSES:
        raise HTTPException(400, "购销业务产生的库存单请在购销管理中操作对应业务单据")
    doc_no = entry.doc_no
    try:
        inv.delete_draft(db, entry)
        log(db, user, "inventory.entry.delete", doc_no, "")
        db.commit()
    except inv.InventoryError as e:
        db.rollback()
        raise HTTPException(400, str(e))
    return {"ok": True}


@router.post("/entries/{entry_id}/submit")
def submit_entry(entry_id: int, db=Depends(get_db), user=Depends(current_user)):
    entry = db.get(StockEntry, entry_id)
    if not entry:
        raise HTTPException(404, "库存单不存在")
    if entry.purpose in inv.TRADE_PURPOSES:
        raise HTTPException(400, "购销业务产生的库存单请在购销管理中提交对应业务单据")
    try:
        inv.submit_entry(db, entry, user)
        log(db, user, "inventory.entry.submit", entry.doc_no,
            f"{inv.PURPOSES.get(entry.purpose, entry.purpose)}，凭证 ID {entry.voucher_id or '-'}")
        db.commit()
    except inv.InventoryError as e:
        db.rollback()
        raise HTTPException(400, str(e))
    db.refresh(entry)
    return _entry_out(db, entry)


@router.post("/entries/{entry_id}/cancel")
def cancel_entry(entry_id: int, db=Depends(get_db), user=Depends(current_user)):
    entry = db.get(StockEntry, entry_id)
    if not entry:
        raise HTTPException(404, "库存单不存在")
    if entry.purpose in inv.TRADE_PURPOSES:
        raise HTTPException(400, "购销业务产生的库存单请在购销管理中取消对应业务单据")
    try:
        inv.cancel_entry(db, entry, user)
        log(db, user, "inventory.entry.cancel", entry.doc_no, "")
        db.commit()
    except inv.InventoryError as e:
        db.rollback()
        raise HTTPException(400, str(e))
    db.refresh(entry)
    return _entry_out(db, entry)


# ------------------------------------------------------------------ 报表
@router.get("/ledger")
def stock_ledger(item_id: int, warehouse_id: int, period_from: str, period_to: str,
                 db=Depends(get_db), user=Depends(current_user)):
    try:
        rep = inv.ledger_report(db, item_id, warehouse_id, period_from, period_to)
    except inv.InventoryError as e:
        raise HTTPException(400, str(e))
    return {
        "item": rep["item"],
        "warehouse": rep["warehouse"],
        "period_from": rep["period_from"],
        "period_to": rep["period_to"],
        "opening_qty": inv.from_qty_milli(rep["opening_qty_milli"]),
        "opening_amount": from_cents(rep["opening_amount_cents"]),
        "in_qty": inv.from_qty_milli(rep["in_qty_milli"]),
        "in_amount": from_cents(rep["in_amount_cents"]),
        "out_qty": inv.from_qty_milli(rep["out_qty_milli"]),
        "out_amount": from_cents(rep["out_amount_cents"]),
        "closing_qty": inv.from_qty_milli(rep["closing_qty_milli"]),
        "closing_amount": from_cents(rep["closing_amount_cents"]),
        "rows": [
            {
                "id": r["id"],
                "vdate": r["vdate"],
                "period": r["period"],
                "doc_no": r["doc_no"],
                "entry_status": r["entry_status"],
                "purpose": r["purpose"],
                "purpose_label": r["purpose_label"],
                "direction": r["direction"],
                "is_reversal": r["is_reversal"],
                "lot_code": r.get("lot_code", ""),
                "qty": inv.from_qty_milli(r["qty_milli"]),
                "unit_cost": inv.from_unit_cost(r["unit_cost"]),
                "amount": from_cents(r["amount_cents"]),
                "qty_after": inv.from_qty_milli(r["qty_after_milli"]),
                "amount_after": from_cents(r["amount_after_cents"]),
            }
            for r in rep["rows"]
        ],
    }


@router.get("/lots")
def stock_lots(item_id: int, warehouse_id: Optional[int] = None,
               db=Depends(get_db), user=Depends(current_user)):
    """个别计价存货的批次结存（用于出库/调拨选择批次）。"""
    try:
        rep = inv.lots_balance(db, item_id, warehouse_id)
    except inv.InventoryError as e:
        raise HTTPException(400, str(e))
    return {
        "item_id": item_id,
        "rows": [
            {
                "warehouse_id": r["warehouse_id"],
                "warehouse_name": r["warehouse_name"],
                "lot_code": r["lot_code"],
                "qty": inv.from_qty_milli(r["qty_milli"]),
                "amount": from_cents(r["amount_cents"]),
                "unit_cost": inv.from_unit_cost(r["unit_cost"]),
            }
            for r in rep["rows"]
        ],
    }


@router.get("/balances")
def stock_balances(period: str = Query(...), db=Depends(get_db), user=Depends(current_user)):
    try:
        rep = inv.balances(db, _period_or_400(period))
    except inv.InventoryError as e:
        raise HTTPException(400, str(e))
    return {
        "period": rep["period"],
        "total_qty": inv.from_qty_milli(rep["total_qty_milli"]),
        "total_amount": from_cents(rep["total_amount_cents"]),
        "rows": [
            {
                "item_id": r["item_id"],
                "item_code": r["item_code"],
                "item_name": r["item_name"],
                "uom": r["uom"],
                "warehouse_id": r["warehouse_id"],
                "warehouse_name": r["warehouse_name"],
                "qty": inv.from_qty_milli(r["qty_milli"]),
                "unit_cost": inv.from_unit_cost(r["unit_cost"]),
                "amount": from_cents(r["amount_cents"]),
            }
            for r in rep["rows"]
        ],
    }


@router.get("/reconcile")
def stock_reconcile(period: str = Query(...), db=Depends(get_db), user=Depends(current_user)):
    try:
        rep = inv.reconcile(db, _period_or_400(period))
    except inv.InventoryError as e:
        raise HTTPException(400, str(e))
    return {
        "period": rep["period"],
        "ok": rep["ok"],
        "total_stock": from_cents(rep["total_stock_cents"]),
        "total_ledger": from_cents(rep["total_ledger_cents"]),
        "diff": from_cents(rep["diff_cents"]),
        "rows": [
            {
                "account_id": r["account_id"],
                "code": r["code"],
                "name": r["name"],
                "stock_amount": from_cents(r["stock_amount_cents"]),
                "ledger_amount": from_cents(r["ledger_amount_cents"]),
                "diff": from_cents(r["diff_cents"]),
            }
            for r in rep["rows"]
        ],
    }