"""制造域 HTTP 接口（P4）：BOM、生产工单、生产领料、费用归集、完工入库。

接口金额单位为元；数量为元单位；内部使用分与 ×1000 数量。
"""
from __future__ import annotations

from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import or_, select

from .. import inventory as inv
from .. import manufacturing as mfg
from ..api import api_access_guard, log
from ..auth import current_user
from ..db import get_db
from ..models import Account, Voucher
from ..models_inventory import Item, StockEntry, StockLedgerEntry, Warehouse
from ..models_manufacturing import Bom, MfgCostEntry, WorkOrder
from ..util import from_cents

router = APIRouter(prefix="/api/manufacturing", dependencies=[Depends(api_access_guard)])


# ------------------------------------------------------------------ 输出
def _item_brief(item: Item | None) -> dict:
    if not item:
        return {"item_code": "", "item_name": "", "uom": ""}
    return {"item_code": item.code, "item_name": item.name, "uom": item.uom}


def _voucher_brief(db, vid) -> dict:
    v = db.get(Voucher, vid) if vid else None
    return {
        "voucher_id": vid or None,
        "voucher_no": f"{v.word}-{v.seq:04d}" if v else "",
        "voucher_status": v.status if v else "",
    }


def _bom_out(db, bom: Bom) -> dict:
    items = {i.id: i for i in db.scalars(select(Item).where(Item.id.in_([bom.item_id] + [l.item_id for l in bom.lines] or [0]))).all()}
    product = items.get(bom.item_id)
    lines = []
    for l in bom.lines:
        it = items.get(l.item_id)
        lines.append({
            "id": l.id, "line_no": l.line_no, "item_id": l.item_id,
            "item_code": it.code if it else "", "item_name": it.name if it else "",
            "uom": it.uom if it else "",
            "qty": inv.from_qty_milli(l.qty),
            "loss_rate": l.loss_rate,
            "note": l.note,
        })
    used = bool(db.scalar(select(WorkOrder.id).where(WorkOrder.bom_id == bom.id).limit(1)))
    return {
        "id": bom.id, "doc_no": bom.doc_no,
        "item_id": bom.item_id,
        "item_code": product.code if product else "",
        "item_name": product.name if product else "",
        "uom": product.uom if product else "",
        "qty": inv.from_qty_milli(bom.qty),
        "version": bom.version,
        "enabled": bom.enabled,
        "referenced": used,
        "note": bom.note, "maker": bom.maker,
        "created_at": bom.created_at.isoformat() if bom.created_at else "",
        "updated_at": bom.updated_at.isoformat() if bom.updated_at else "",
        "lines": lines,
    }


def _wh_brief(db, wid) -> dict:
    wh = db.get(Warehouse, wid) if wid else None
    return {"warehouse_id": wid, "warehouse_name": wh.name if wh else "", "warehouse_code": wh.code if wh else ""}


def _wo_out(db, wo: WorkOrder) -> dict:
    product = db.get(Item, wo.item_id)
    bom = db.get(Bom, wo.bom_id)
    stats = mfg.work_order_stats(db, wo)
    materials = []
    for r in stats["material_rows"]:
        materials.append({
            "item_id": r["item_id"],
            "item_code": r["item_code"],
            "item_name": r["item_name"],
            "uom": r["uom"],
            "required_qty": inv.from_qty_milli(r["required_qty"]),
            "issued_qty": inv.from_qty_milli(r["issued_qty"]),
            "variance_qty": inv.from_qty_milli(r["variance_qty"]),
            "issued_cost": from_cents(r["issued_cost_cents"]),
            "note": r["note"],
        })
    return {
        "id": wo.id, "doc_no": wo.doc_no,
        "item_id": wo.item_id,
        "item_code": product.code if product else "",
        "item_name": product.name if product else "",
        "uom": product.uom if product else "",
        "bom_id": wo.bom_id, "bom_doc_no": bom.doc_no if bom else "",
        "qty": inv.from_qty_milli(wo.qty),
        "vdate": wo.vdate.isoformat(), "period": wo.period,
        "material_warehouse_id": wo.material_warehouse_id,
        "wip_warehouse_id": wo.wip_warehouse_id,
        "finished_warehouse_id": wo.finished_warehouse_id,
        "material_warehouse_name": (db.get(Warehouse, wo.material_warehouse_id).name if db.get(Warehouse, wo.material_warehouse_id) else ""),
        "wip_warehouse_name": (db.get(Warehouse, wo.wip_warehouse_id).name if db.get(Warehouse, wo.wip_warehouse_id) else ""),
        "finished_warehouse_name": (db.get(Warehouse, wo.finished_warehouse_id).name if db.get(Warehouse, wo.finished_warehouse_id) else ""),
        "status": wo.status,
        "status_label": mfg.WO_STATUS_LABELS.get(wo.status, wo.status),
        "note": wo.note, "maker": wo.maker,
        "created_at": wo.created_at.isoformat() if wo.created_at else "",
        "started_at": wo.started_at.isoformat() if wo.started_at else "",
        "completed_at": wo.completed_at.isoformat() if wo.completed_at else "",
        "cancelled_at": wo.cancelled_at.isoformat() if wo.cancelled_at else "",
        "materials": materials,
        "summary": {
            "completed_qty": inv.from_qty_milli(stats["completed_qty"]),
            "remaining_qty": inv.from_qty_milli(stats["remaining_qty"]),
            "material_cost": from_cents(stats["material_cost"]),
            "labor_cost": from_cents(stats["labor_cost"]),
            "overhead_cost": from_cents(stats["overhead_cost"]),
            "accumulated_cost": from_cents(stats["accumulated_cost"]),
            "transferred_cost": from_cents(stats["transferred_cost"]),
            "wip_cost": from_cents(stats["wip_cost"]),
        },
    }


def _mfg_entry_out(db, entry: StockEntry) -> dict:
    wo = None
    if entry.source_doc_type == "work_order" and entry.source_doc_id:
        wo = db.get(WorkOrder, entry.source_doc_id)
    items = {i.id: i for i in db.scalars(select(Item).where(Item.id.in_([l.item_id for l in entry.lines] or [0]))).all()}
    sle_rows = db.scalars(
        select(StockLedgerEntry).where(
            StockLedgerEntry.stock_entry_id == entry.id,
            StockLedgerEntry.is_reversal.is_(False),
        ).order_by(StockLedgerEntry.id)
    ).all()
    by_line: dict[int, list[StockLedgerEntry]] = {}
    for r in sle_rows:
        by_line.setdefault(r.line_id, []).append(r)

    lines = []
    totals = {"qty": 0, "cost": 0, "material_cost": 0, "transfer_cost": 0}
    for l in entry.lines:
        it = items.get(l.item_id)
        rows = by_line.get(l.id, [])
        direction = "in" if l.qty > 0 else "out"
        cost = 0
        if entry.purpose == "material_issue":
            out_row = next((r for r in rows if r.direction == "out"), None)
            if out_row:
                cost = -int(out_row.amount or 0)
        elif direction == "in":
            in_row = next((r for r in rows if r.direction == "in"), None)
            cost = int(in_row.amount or 0) if in_row else int(l.amount or 0)
        else:
            out_row = next((r for r in rows if r.direction == "out"), None)
            if out_row:
                cost = -int(out_row.amount or 0)
            if wo and l.item_id == wo.item_id:
                direction = "in"
        lines.append({
            "id": l.id, "line_no": l.line_no, "item_id": l.item_id,
            "item_code": it.code if it else "", "item_name": it.name if it else "",
            "uom": it.uom if it else "",
            "qty": inv.from_qty_milli(abs(l.qty)),
            "direction": direction,
            "cost_amount": from_cents(cost),
            "lot_code": l.lot_code or "",
            "note": l.note,
        })
        totals["qty"] += abs(l.qty)
        totals["cost"] += cost
        if entry.purpose == "material_issue":
            totals["material_cost"] += cost
        elif direction == "in":
            totals["transfer_cost"] += cost
        else:
            totals["material_cost"] += cost
    return {
        "id": entry.id, "doc_no": entry.doc_no,
        "purpose": entry.purpose,
        "purpose_label": inv.PURPOSES.get(entry.purpose, entry.purpose),
        "work_order_id": wo.id if wo else None,
        "work_order_doc_no": wo.doc_no if wo else "",
        "product_item_id": wo.item_id if wo else None,
        "product_name": (db.get(Item, wo.item_id).name if wo and db.get(Item, wo.item_id) else ""),
        "from_warehouse_id": entry.from_warehouse_id,
        "from_warehouse_name": (db.get(Warehouse, entry.from_warehouse_id).name if entry.from_warehouse_id and db.get(Warehouse, entry.from_warehouse_id) else ""),
        "to_warehouse_id": entry.to_warehouse_id,
        "to_warehouse_name": (db.get(Warehouse, entry.to_warehouse_id).name if entry.to_warehouse_id and db.get(Warehouse, entry.to_warehouse_id) else ""),
        "vdate": entry.vdate.isoformat(), "period": entry.period,
        "status": entry.status,
        "status_label": {"draft": "草稿", "submitted": "已提交", "cancelled": "已取消"}.get(entry.status, entry.status),
        "note": entry.note, "maker": entry.maker,
        **_voucher_brief(db, entry.voucher_id),
        "created_at": entry.created_at.isoformat() if entry.created_at else "",
        "submitted_at": entry.submitted_at.isoformat() if entry.submitted_at else "",
        "cancelled_at": entry.cancelled_at.isoformat() if entry.cancelled_at else "",
        "lines": lines,
        "totals": {
            "qty": inv.from_qty_milli(totals["qty"]),
            "cost_amount": from_cents(totals["cost"]),
            "material_cost": from_cents(totals["material_cost"]),
            "transfer_cost": from_cents(totals["transfer_cost"]),
        },
    }


def _cost_out(db, cost: MfgCostEntry) -> dict:
    wo = db.get(WorkOrder, cost.work_order_id)
    acc = db.get(Account, cost.credit_account_id)
    return {
        "id": cost.id, "doc_no": cost.doc_no,
        "work_order_id": cost.work_order_id,
        "work_order_doc_no": wo.doc_no if wo else "",
        "product_name": (db.get(Item, wo.item_id).name if wo and db.get(Item, wo.item_id) else ""),
        "vdate": cost.vdate.isoformat(), "period": cost.period,
        "cost_type": cost.cost_type,
        "cost_type_label": mfg.COST_TYPE_LABELS.get(cost.cost_type, cost.cost_type),
        "amount": from_cents(cost.amount),
        "credit_account_id": cost.credit_account_id,
        "credit_account_name": f"{acc.code} {acc.name}" if acc else "",
        "status": cost.status,
        "status_label": {"draft": "草稿", "submitted": "已提交", "cancelled": "已取消"}.get(cost.status, cost.status),
        "note": cost.note, "maker": cost.maker,
        **_voucher_brief(db, cost.voucher_id),
        "created_at": cost.created_at.isoformat() if cost.created_at else "",
        "submitted_at": cost.submitted_at.isoformat() if cost.submitted_at else "",
        "cancelled_at": cost.cancelled_at.isoformat() if cost.cancelled_at else "",
    }


# ------------------------------------------------------------------ 元数据
@router.get("/meta")
def mfg_meta(db=Depends(get_db), user=Depends(current_user)):
    items = db.scalars(select(Item).where(Item.enabled == True).order_by(Item.code)).all()  # noqa: E712
    warehouses = db.scalars(select(Warehouse).where(Warehouse.enabled == True).order_by(Warehouse.code)).all()  # noqa: E712
    accounts = db.scalars(
        select(Account).where(Account.is_leaf.is_(True), Account.enabled.is_(True)).order_by(Account.code)
    ).all()
    acc_by_code = {a.code: a for a in accounts}
    labor_acc = acc_by_code.get("2211.01")
    overhead_acc = acc_by_code.get("1002.01") or acc_by_code.get("1002")

    def _wh(w: Warehouse) -> dict:
        return {"id": w.id, "code": w.code, "name": w.name, "kind": w.kind,
                "kind_label": inv.WAREHOUSE_KINDS.get(w.kind, w.kind)}

    return {
        "items": [
            {
                "id": i.id, "code": i.code, "name": i.name, "spec": i.spec, "uom": i.uom,
                "category": i.category, "valuation_method": i.valuation_method,
                "is_lot": i.valuation_method in inv.LOT_METHODS,
            }
            for i in items
        ],
        "warehouses": [_wh(w) for w in warehouses],
        "normal_warehouses": [_wh(w) for w in warehouses if w.kind == "normal"],
        "wip_warehouses": [_wh(w) for w in warehouses if w.kind == "wip"],
        "accounts": [
            {"id": a.id, "code": a.code, "name": a.name, "cat": a.cat, "direction": a.direction}
            for a in accounts
        ],
        "default_labor_credit_id": labor_acc.id if labor_acc else None,
        "default_overhead_credit_id": overhead_acc.id if overhead_acc else None,
    }


# ------------------------------------------------------------------ BOM
class BomLineIn(BaseModel):
    item_id: Optional[int] = None
    qty: Optional[float] = None
    loss_rate: int = 0
    note: str = ""


class BomIn(BaseModel):
    item_id: int
    qty: float = 1
    version: str = "V1.0"
    enabled: bool = True
    note: str = ""
    lines: list[BomLineIn] = Field(default_factory=list)


class BomPatch(BaseModel):
    item_id: Optional[int] = None
    qty: Optional[float] = None
    version: Optional[str] = None
    enabled: Optional[bool] = None
    note: Optional[str] = None
    lines: Optional[list[BomLineIn]] = None


@router.get("/boms")
def list_boms(q: Optional[str] = None, db=Depends(get_db), user=Depends(current_user)):
    stmt = select(Bom)
    if q:
        stmt = stmt.where(or_(Bom.doc_no.like(f"%{q}%"), Bom.note.like(f"%{q}%")))
    rows = db.scalars(stmt.order_by(Bom.id.desc()).limit(200)).all()
    return {"rows": [_bom_out(db, b) for b in rows]}


@router.get("/boms/{bid}")
def get_bom(bid: int, db=Depends(get_db), user=Depends(current_user)):
    bom = db.get(Bom, bid)
    if not bom:
        raise HTTPException(404, "BOM 不存在")
    return _bom_out(db, bom)


@router.post("/boms")
def create_bom(body: BomIn, db=Depends(get_db), user=Depends(current_user)):
    try:
        bom = mfg.create_bom(db, body.model_dump(), user)
        log(db, user, "mfg.bom.create", bom.doc_no, "")
        db.commit()
    except (mfg.MfgError, inv.InventoryError) as e:
        db.rollback()
        raise HTTPException(400, str(e))
    db.refresh(bom)
    return _bom_out(db, bom)


@router.put("/boms/{bid}")
def update_bom(bid: int, body: BomPatch, db=Depends(get_db), user=Depends(current_user)):
    bom = db.get(Bom, bid)
    if not bom:
        raise HTTPException(404, "BOM 不存在")
    try:
        mfg.update_bom(db, bom, body.model_dump(exclude_unset=True), user)
        log(db, user, "mfg.bom.update", bom.doc_no, "")
        db.commit()
    except (mfg.MfgError, inv.InventoryError) as e:
        db.rollback()
        raise HTTPException(400, str(e))
    db.refresh(bom)
    return _bom_out(db, bom)


@router.delete("/boms/{bid}")
def delete_bom(bid: int, db=Depends(get_db), user=Depends(current_user)):
    bom = db.get(Bom, bid)
    if not bom:
        raise HTTPException(404, "BOM 不存在")
    doc_no = bom.doc_no
    try:
        mfg.delete_bom(db, bom)
        log(db, user, "mfg.bom.delete", doc_no, "")
        db.commit()
    except (mfg.MfgError, inv.InventoryError) as e:
        db.rollback()
        raise HTTPException(400, str(e))
    return {"ok": True}


# ------------------------------------------------------------------ 生产工单
class WorkOrderIn(BaseModel):
    item_id: int
    bom_id: int
    qty: float
    vdate: str
    material_warehouse_id: int
    wip_warehouse_id: int
    finished_warehouse_id: int
    note: str = ""


class WorkOrderPatch(BaseModel):
    item_id: Optional[int] = None
    bom_id: Optional[int] = None
    qty: Optional[float] = None
    vdate: Optional[str] = None
    material_warehouse_id: Optional[int] = None
    wip_warehouse_id: Optional[int] = None
    finished_warehouse_id: Optional[int] = None
    note: Optional[str] = None


@router.get("/orders")
def list_orders(status: Optional[str] = None, q: Optional[str] = None,
                db=Depends(get_db), user=Depends(current_user)):
    stmt = select(WorkOrder)
    if status:
        stmt = stmt.where(WorkOrder.status == status)
    if q:
        stmt = stmt.where(or_(WorkOrder.doc_no.like(f"%{q}%"), WorkOrder.note.like(f"%{q}%")))
    rows = db.scalars(stmt.order_by(WorkOrder.vdate.desc(), WorkOrder.id.desc()).limit(200)).all()
    return {"rows": [_wo_out(db, w) for w in rows]}


@router.get("/orders/{oid}")
def get_order(oid: int, db=Depends(get_db), user=Depends(current_user)):
    wo = db.get(WorkOrder, oid)
    if not wo:
        raise HTTPException(404, "生产工单不存在")
    return _wo_out(db, wo)


@router.post("/orders")
def create_order(body: WorkOrderIn, db=Depends(get_db), user=Depends(current_user)):
    try:
        wo = mfg.create_work_order(db, body.model_dump(), user)
        log(db, user, "mfg.order.create", wo.doc_no, "")
        db.commit()
    except (mfg.MfgError, inv.InventoryError) as e:
        db.rollback()
        raise HTTPException(400, str(e))
    db.refresh(wo)
    return _wo_out(db, wo)


@router.put("/orders/{oid}")
def update_order(oid: int, body: WorkOrderPatch, db=Depends(get_db), user=Depends(current_user)):
    wo = db.get(WorkOrder, oid)
    if not wo:
        raise HTTPException(404, "生产工单不存在")
    try:
        mfg.update_work_order(db, wo, body.model_dump(exclude_unset=True), user)
        log(db, user, "mfg.order.update", wo.doc_no, "")
        db.commit()
    except (mfg.MfgError, inv.InventoryError) as e:
        db.rollback()
        raise HTTPException(400, str(e))
    db.refresh(wo)
    return _wo_out(db, wo)


@router.delete("/orders/{oid}")
def delete_order(oid: int, db=Depends(get_db), user=Depends(current_user)):
    wo = db.get(WorkOrder, oid)
    if not wo:
        raise HTTPException(404, "生产工单不存在")
    doc_no = wo.doc_no
    try:
        mfg.delete_work_order(db, wo)
        log(db, user, "mfg.order.delete", doc_no, "")
        db.commit()
    except (mfg.MfgError, inv.InventoryError) as e:
        db.rollback()
        raise HTTPException(400, str(e))
    return {"ok": True}


@router.post("/orders/{oid}/submit")
def submit_order(oid: int, db=Depends(get_db), user=Depends(current_user)):
    wo = db.get(WorkOrder, oid)
    if not wo:
        raise HTTPException(404, "生产工单不存在")
    try:
        mfg.submit_work_order(db, wo, user)
        log(db, user, "mfg.order.submit", wo.doc_no, "")
        db.commit()
    except (mfg.MfgError, inv.InventoryError) as e:
        db.rollback()
        raise HTTPException(400, str(e))
    db.refresh(wo)
    return _wo_out(db, wo)


@router.post("/orders/{oid}/cancel")
def cancel_order(oid: int, db=Depends(get_db), user=Depends(current_user)):
    wo = db.get(WorkOrder, oid)
    if not wo:
        raise HTTPException(404, "生产工单不存在")
    try:
        mfg.cancel_work_order(db, wo, user)
        log(db, user, "mfg.order.cancel", wo.doc_no, "")
        db.commit()
    except (mfg.MfgError, inv.InventoryError) as e:
        db.rollback()
        raise HTTPException(400, str(e))
    db.refresh(wo)
    return _wo_out(db, wo)


class IssueLineIn(BaseModel):
    item_id: Optional[int] = None
    qty: Optional[float] = None
    lot_code: str = ""
    note: str = ""


class MaterialIssueIn(BaseModel):
    vdate: str
    note: str = ""
    lines: list[IssueLineIn] = Field(default_factory=list)


@router.post("/orders/{oid}/material-issue")
def create_material_issue(oid: int, body: MaterialIssueIn, db=Depends(get_db), user=Depends(current_user)):
    wo = db.get(WorkOrder, oid)
    if not wo:
        raise HTTPException(404, "生产工单不存在")
    try:
        entry = mfg.create_material_issue(db, wo, body.model_dump(), user)
        log(db, user, "mfg.material_issue.create", entry.doc_no, wo.doc_no)
        db.commit()
    except (mfg.MfgError, inv.InventoryError) as e:
        db.rollback()
        raise HTTPException(400, str(e))
    db.refresh(entry)
    return _mfg_entry_out(db, entry)


class FinishIn(BaseModel):
    vdate: str
    qty: float
    lot_code: str = ""
    note: str = ""


@router.post("/orders/{oid}/finish")
def finish_order(oid: int, body: FinishIn, db=Depends(get_db), user=Depends(current_user)):
    wo = db.get(WorkOrder, oid)
    if not wo:
        raise HTTPException(404, "生产工单不存在")
    try:
        entry = mfg.create_finished_receipt(db, wo, body.model_dump(), user)
        log(db, user, "mfg.finished_in.create", entry.doc_no, wo.doc_no)
        db.commit()
    except (mfg.MfgError, inv.InventoryError) as e:
        db.rollback()
        raise HTTPException(400, str(e))
    db.refresh(entry)
    return _mfg_entry_out(db, entry)


# ------------------------------------------------------------------ 生产领料 / 完工入库单
@router.get("/entries")
def list_entries(purpose: Optional[str] = None, status: Optional[str] = None,
                 period: Optional[str] = None, work_order_id: Optional[int] = None,
                 q: Optional[str] = None, db=Depends(get_db), user=Depends(current_user)):
    stmt = select(StockEntry).where(StockEntry.purpose.in_(("material_issue", "finished_in")))
    if purpose:
        stmt = stmt.where(StockEntry.purpose == purpose)
    if status:
        stmt = stmt.where(StockEntry.status == status)
    if period:
        stmt = stmt.where(StockEntry.period == period)
    if work_order_id:
        stmt = stmt.where(StockEntry.source_doc_type == "work_order", StockEntry.source_doc_id == work_order_id)
    if q:
        stmt = stmt.where(StockEntry.doc_no.like(f"%{q}%"))
    rows = db.scalars(stmt.order_by(StockEntry.vdate.desc(), StockEntry.id.desc()).limit(200)).all()
    return {"rows": [_mfg_entry_out(db, e) for e in rows]}


@router.get("/entries/{eid}")
def get_entry(eid: int, db=Depends(get_db), user=Depends(current_user)):
    entry = db.get(StockEntry, eid)
    if not entry or entry.purpose not in ("material_issue", "finished_in"):
        raise HTTPException(404, "单据不存在")
    return _mfg_entry_out(db, entry)


class EntryPatch(BaseModel):
    vdate: Optional[str] = None
    note: Optional[str] = None
    lines: Optional[list[IssueLineIn]] = None


@router.put("/entries/{eid}")
def update_entry(eid: int, body: EntryPatch, db=Depends(get_db), user=Depends(current_user)):
    entry = db.get(StockEntry, eid)
    if not entry or entry.purpose != "material_issue":
        raise HTTPException(404, "生产领料单不存在")
    try:
        data = body.model_dump(exclude_unset=True)
        if "lines" in data and data["lines"] is not None:
            data["lines"] = [dict(x) for x in data["lines"]]
        mfg.update_material_issue(db, entry, data, user)
        log(db, user, "mfg.material_issue.update", entry.doc_no, "")
        db.commit()
    except (mfg.MfgError, inv.InventoryError) as e:
        db.rollback()
        raise HTTPException(400, str(e))
    db.refresh(entry)
    return _mfg_entry_out(db, entry)


@router.delete("/entries/{eid}")
def delete_entry(eid: int, db=Depends(get_db), user=Depends(current_user)):
    entry = db.get(StockEntry, eid)
    if not entry or entry.purpose not in ("material_issue", "finished_in"):
        raise HTTPException(404, "单据不存在")
    doc_no = entry.doc_no
    try:
        if entry.purpose == "material_issue":
            if entry.status != "draft":
                raise inv.InventoryError("只有草稿状态的生产领料单可以删除")
            inv.delete_draft(db, entry)
        else:
            raise inv.InventoryError("完工入库单创建即提交，请使用取消操作")
        log(db, user, "mfg.entry.delete", doc_no, "")
        db.commit()
    except (mfg.MfgError, inv.InventoryError) as e:
        db.rollback()
        raise HTTPException(400, str(e))
    return {"ok": True}


@router.post("/entries/{eid}/submit")
def submit_entry(eid: int, db=Depends(get_db), user=Depends(current_user)):
    entry = db.get(StockEntry, eid)
    if not entry or entry.purpose != "material_issue":
        raise HTTPException(404, "生产领料单不存在")
    try:
        mfg.submit_material_issue(db, entry, user)
        log(db, user, "mfg.material_issue.submit", entry.doc_no, f"凭证 ID {entry.voucher_id or '-'}")
        db.commit()
    except (mfg.MfgError, inv.InventoryError) as e:
        db.rollback()
        raise HTTPException(400, str(e))
    db.refresh(entry)
    return _mfg_entry_out(db, entry)


@router.post("/entries/{eid}/cancel")
def cancel_entry(eid: int, db=Depends(get_db), user=Depends(current_user)):
    entry = db.get(StockEntry, eid)
    if not entry or entry.purpose not in ("material_issue", "finished_in"):
        raise HTTPException(404, "单据不存在")
    try:
        if entry.purpose == "material_issue":
            mfg.cancel_material_issue(db, entry, user)
        else:
            mfg.cancel_finished_receipt(db, entry, user)
        log(db, user, "mfg.entry.cancel", entry.doc_no, "")
        db.commit()
    except (mfg.MfgError, inv.InventoryError) as e:
        db.rollback()
        raise HTTPException(400, str(e))
    db.refresh(entry)
    return _mfg_entry_out(db, entry)


# ------------------------------------------------------------------ 费用归集
class CostIn(BaseModel):
    work_order_id: int
    vdate: str
    cost_type: Literal["labor", "overhead"] = "labor"
    amount: float
    credit_account_id: int
    note: str = ""


class CostPatch(BaseModel):
    vdate: Optional[str] = None
    cost_type: Optional[Literal["labor", "overhead"]] = None
    amount: Optional[float] = None
    credit_account_id: Optional[int] = None
    note: Optional[str] = None


@router.get("/costs")
def list_costs(work_order_id: Optional[int] = None, status: Optional[str] = None,
               period: Optional[str] = None, q: Optional[str] = None,
               db=Depends(get_db), user=Depends(current_user)):
    stmt = select(MfgCostEntry)
    if work_order_id:
        stmt = stmt.where(MfgCostEntry.work_order_id == work_order_id)
    if status:
        stmt = stmt.where(MfgCostEntry.status == status)
    if period:
        stmt = stmt.where(MfgCostEntry.period == period)
    if q:
        stmt = stmt.where(or_(MfgCostEntry.doc_no.like(f"%{q}%"), MfgCostEntry.note.like(f"%{q}%")))
    rows = db.scalars(stmt.order_by(MfgCostEntry.vdate.desc(), MfgCostEntry.id.desc()).limit(200)).all()
    return {"rows": [_cost_out(db, c) for c in rows]}


@router.post("/costs")
def create_cost(body: CostIn, db=Depends(get_db), user=Depends(current_user)):
    try:
        cost = mfg.create_cost_entry(db, body.model_dump(), user)
        log(db, user, "mfg.cost.create", cost.doc_no, "")
        db.commit()
    except (mfg.MfgError, inv.InventoryError) as e:
        db.rollback()
        raise HTTPException(400, str(e))
    db.refresh(cost)
    return _cost_out(db, cost)


@router.put("/costs/{cid}")
def update_cost(cid: int, body: CostPatch, db=Depends(get_db), user=Depends(current_user)):
    cost = db.get(MfgCostEntry, cid)
    if not cost:
        raise HTTPException(404, "费用归集单不存在")
    try:
        mfg.update_cost_entry(db, cost, body.model_dump(exclude_unset=True), user)
        log(db, user, "mfg.cost.update", cost.doc_no, "")
        db.commit()
    except (mfg.MfgError, inv.InventoryError) as e:
        db.rollback()
        raise HTTPException(400, str(e))
    db.refresh(cost)
    return _cost_out(db, cost)


@router.delete("/costs/{cid}")
def delete_cost(cid: int, db=Depends(get_db), user=Depends(current_user)):
    cost = db.get(MfgCostEntry, cid)
    if not cost:
        raise HTTPException(404, "费用归集单不存在")
    doc_no = cost.doc_no
    try:
        mfg.delete_cost_entry(db, cost)
        log(db, user, "mfg.cost.delete", doc_no, "")
        db.commit()
    except (mfg.MfgError, inv.InventoryError) as e:
        db.rollback()
        raise HTTPException(400, str(e))
    return {"ok": True}


@router.post("/costs/{cid}/submit")
def submit_cost(cid: int, db=Depends(get_db), user=Depends(current_user)):
    cost = db.get(MfgCostEntry, cid)
    if not cost:
        raise HTTPException(404, "费用归集单不存在")
    try:
        mfg.submit_cost_entry(db, cost, user)
        log(db, user, "mfg.cost.submit", cost.doc_no, f"凭证 ID {cost.voucher_id or '-'}")
        db.commit()
    except (mfg.MfgError, inv.InventoryError) as e:
        db.rollback()
        raise HTTPException(400, str(e))
    db.refresh(cost)
    return _cost_out(db, cost)


@router.post("/costs/{cid}/cancel")
def cancel_cost(cid: int, db=Depends(get_db), user=Depends(current_user)):
    cost = db.get(MfgCostEntry, cid)
    if not cost:
        raise HTTPException(404, "费用归集单不存在")
    try:
        mfg.cancel_cost_entry(db, cost, user)
        log(db, user, "mfg.cost.cancel", cost.doc_no, "")
        db.commit()
    except (mfg.MfgError, inv.InventoryError) as e:
        db.rollback()
        raise HTTPException(400, str(e))
    db.refresh(cost)
    return _cost_out(db, cost)