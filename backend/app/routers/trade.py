"""购销域 HTTP 接口（P3）：订单、采购入库/销售发货、发票、收付款、退货。

接口金额单位为元；数量为元单位；引擎内部使用分与 ×1000 数量。
"""
from __future__ import annotations

from datetime import date
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select

from .. import inventory as inv
from .. import tax_policy
from .. import trade as tr
from ..api import api_access_guard, log
from ..auth import current_user
from ..db import get_db
from ..models import Account, Company, Partner, Voucher
from ..models_inventory import Item, StockEntry, StockEntryLine, Warehouse
from ..models_trade import (
    TradeInvoice,
    TradeInvoiceLine,
    TradeOrder,
    TradePayment,
    TradeRedInvoice,
    TradeRedInvoiceLine,
    TradeReturn,
)
from ..util import from_cents

router = APIRouter(prefix="/api/trade", dependencies=[Depends(api_access_guard)])

TAX_RATES = [
    {"value": 0, "label": "0%"},
    {"value": 100, "label": "1%"},
    {"value": 300, "label": "3%"},
    {"value": 500, "label": "5%"},
    {"value": 600, "label": "6%"},
    {"value": 900, "label": "9%"},
    {"value": 1300, "label": "13%"},
]
PURPOSE_LABEL = inv.PURPOSES
STATUS_LABELS = tr.STATUS_LABELS


# ------------------------------------------------------------------ 输出
def _voucher_brief(db, vid) -> dict:
    v = db.get(Voucher, vid) if vid else None
    return {
        "voucher_id": vid or None,
        "voucher_no": f"{v.word}-{v.seq:04d}" if v else "",
        "voucher_status": v.status if v else "",
    }


def _partner_brief(db, pid) -> dict:
    p = db.get(Partner, pid) if pid else None
    return {"partner_id": pid, "partner_name": p.name if p else "", "partner_code": p.code if p else ""}


def _item_brief(item: Item | None) -> dict:
    if not item:
        return {"item_code": "", "item_name": "", "uom": ""}
    return {"item_code": item.code, "item_name": item.name, "uom": item.uom}


def _order_out(db, order: TradeOrder) -> dict:
    done = tr._order_done_qty(db, order)
    items = {i.id: i for i in db.scalars(select(Item).where(Item.id.in_([l.item_id for l in order.lines] or [0]))).all()}
    lines = []
    totals = {"net": 0, "tax": 0, "gross": 0}
    for l in order.lines:
        it = items.get(l.item_id)
        net = tr._line_net(l.unit_price, l.qty)
        tax = tr._line_tax(net, l.tax_rate)
        dq = done.get(l.id, 0)
        lines.append({
            "id": l.id, "line_no": l.line_no, "item_id": l.item_id,
            "item_code": it.code if it else "", "item_name": it.name if it else "",
            "uom": it.uom if it else "",
            "qty": inv.from_qty_milli(l.qty), "unit_price": from_cents(l.unit_price),
            "tax_rate": l.tax_rate, "amount": from_cents(net), "tax_amount": from_cents(tax),
            "gross_amount": from_cents(net + tax),
            "done_qty": inv.from_qty_milli(dq), "remain_qty": inv.from_qty_milli(l.qty - dq),
            "note": l.note,
        })
        totals["net"] += net
        totals["tax"] += tax
        totals["gross"] += net + tax
    return {
        "id": order.id, "kind": order.kind, "doc_no": order.doc_no,
        **_partner_brief(db, order.partner_id),
        "vdate": order.vdate.isoformat(), "period": order.period,
        "status": order.status, "status_label": STATUS_LABELS.get(order.status, order.status),
        "note": order.note, "maker": order.maker,
        "created_at": order.created_at.isoformat() if order.created_at else "",
        "submitted_at": order.submitted_at.isoformat() if order.submitted_at else "",
        "cancelled_at": order.cancelled_at.isoformat() if order.cancelled_at else "",
        "lines": lines,
        "totals": {k: from_cents(v) for k, v in totals.items()},
    }


def _entry_out(db, entry: StockEntry) -> dict:
    kind = tr.PURCHASE if entry.purpose in ("purchase_in", "purchase_return") else tr.SALES
    items = {i.id: i for i in db.scalars(select(Item).where(Item.id.in_([l.item_id for l in entry.lines] or [0]))).all()}
    invoiced = tr._entry_invoiced_qty(db, entry) if entry.purpose in ("purchase_in", "sales_out") else {}
    returned = tr._entry_returned_qty(db, entry) if entry.purpose in ("purchase_in", "sales_out") else {}
    wh_id = entry.to_warehouse_id if entry.purpose in ("purchase_in", "sales_return", "other_in", "stocktake") else entry.from_warehouse_id
    wh = db.get(Warehouse, wh_id) if wh_id else None
    lines = []
    totals = {"qty": 0, "net": 0, "tax": 0, "gross": 0, "cost": 0}
    for l in entry.lines:
        it = items.get(l.item_id)
        net = tr._line_net(l.unit_price, l.qty) if l.unit_price else (int(l.amount or 0) if entry.purpose == "sales_return" else 0)
        tax = tr._line_tax(net, l.tax_rate) if l.tax_rate else 0
        cost = int(l.amount) if l.amount is not None else None
        lines.append({
            "id": l.id, "line_no": l.line_no, "item_id": l.item_id,
            "item_code": it.code if it else "", "item_name": it.name if it else "",
            "uom": it.uom if it else "",
            "qty": inv.from_qty_milli(l.qty),
            "unit_price": from_cents(l.unit_price),
            "tax_rate": l.tax_rate,
            "amount": from_cents(net), "tax_amount": from_cents(tax),
            "gross_amount": from_cents(net + tax),
            "cost_amount": from_cents(cost) if cost is not None else None,
            "lot_code": l.lot_code or "",
            "source_line_id": l.source_line_id or 0,
            "invoiced_qty": inv.from_qty_milli(invoiced.get(l.id, 0)),
            "returned_qty": inv.from_qty_milli(returned.get(l.id, 0)),
            "note": l.note,
        })
        totals["qty"] += l.qty
        totals["net"] += net
        totals["tax"] += tax
        totals["gross"] += net + tax
        totals["cost"] += int(cost or 0)
    order_no = ""
    if entry.source_doc_type in ("purchase_order", "sales_order") and entry.source_doc_id:
        o = db.get(TradeOrder, entry.source_doc_id)
        order_no = o.doc_no if o else ""
    return {
        "id": entry.id, "doc_no": entry.doc_no, "purpose": entry.purpose,
        "purpose_label": PURPOSE_LABEL.get(entry.purpose, entry.purpose), "kind": kind,
        **_partner_brief(db, entry.partner_id),
        "warehouse_id": wh_id, "warehouse_name": wh.name if wh else "",
        "vdate": entry.vdate.isoformat(), "period": entry.period,
        "status": entry.status, "status_label": STATUS_LABELS.get(entry.status, entry.status),
        "source_doc_type": entry.source_doc_type, "source_doc_id": entry.source_doc_id,
        "order_doc_no": order_no,
        "note": entry.note, "maker": entry.maker,
        **_voucher_brief(db, entry.voucher_id),
        "created_at": entry.created_at.isoformat() if entry.created_at else "",
        "submitted_at": entry.submitted_at.isoformat() if entry.submitted_at else "",
        "cancelled_at": entry.cancelled_at.isoformat() if entry.cancelled_at else "",
        "lines": lines,
        "totals": {
            "qty": inv.from_qty_milli(totals["qty"]),
            "net_amount": from_cents(totals["net"]),
            "tax_amount": from_cents(totals["tax"]),
            "gross_amount": from_cents(totals["gross"]),
            "cost_amount": from_cents(totals["cost"]),
        },
    }


def _payment_status(total: int, paid: int) -> str:
    if total <= 0:
        return ""
    if paid <= 0:
        return "unpaid"
    return "paid" if paid >= total else "partial"


PAYMENT_STATUS_LABEL = {"unpaid": "未结", "partial": "部分结清", "paid": "已结清", "": "—"}


def _invoice_out(db, invoice: TradeInvoice) -> dict:
    items = {i.id: i for i in db.scalars(select(Item).where(Item.id.in_([l.item_id for l in invoice.lines] or [0]))).all()}
    ref_entry = db.get(StockEntry, invoice.ref_entry_id) if invoice.ref_entry_id else None
    wh = db.get(Warehouse, invoice.warehouse_id) if invoice.warehouse_id else None
    lines = []
    totals = {"net": 0, "tax": 0, "gross": 0}
    for l in invoice.lines:
        it = items.get(l.item_id)
        lines.append({
            "id": l.id, "line_no": l.line_no, "item_id": l.item_id,
            "item_code": it.code if it else "", "item_name": it.name if it else "",
            "uom": it.uom if it else "",
            "qty": inv.from_qty_milli(l.qty), "unit_price": from_cents(l.unit_price),
            "tax_rate": l.tax_rate,
            "amount": from_cents(l.amount), "tax_amount": from_cents(l.tax_amount),
            "gross_amount": from_cents(l.amount + l.tax_amount),
            "cost_amount": from_cents(l.cost_amount),
            "lot_code": l.lot_code or "", "source_line_id": l.source_line_id or 0,
            "note": l.note,
        })
        totals["net"] += l.amount
        totals["tax"] += l.tax_amount
        totals["gross"] += l.amount + l.tax_amount
    paid = tr._invoice_paid(db, invoice) if invoice.status == "submitted" else 0
    gross = sum(l.amount + l.tax_amount for l in invoice.lines)
    pstat = _payment_status(gross, paid) if invoice.status == "submitted" else ""
    return {
        "id": invoice.id, "kind": invoice.kind, "doc_no": invoice.doc_no,
        **_partner_brief(db, invoice.partner_id),
        "vdate": invoice.vdate.isoformat(), "period": invoice.period,
        "status": invoice.status, "status_label": STATUS_LABELS.get(invoice.status, invoice.status),
        "ref_entry_id": invoice.ref_entry_id,
        "ref_entry_doc_no": ref_entry.doc_no if ref_entry else "",
        "warehouse_id": invoice.warehouse_id, "warehouse_name": wh.name if wh else "",
        "auto_entry": bool(invoice.auto_entry),
        "note": invoice.note, "maker": invoice.maker,
        **_voucher_brief(db, invoice.voucher_id),
        "paid_amount": from_cents(paid), "unpaid_amount": from_cents(max(0, gross - paid)),
        "payment_status": pstat, "payment_status_label": PAYMENT_STATUS_LABEL.get(pstat, "—"),
        "created_at": invoice.created_at.isoformat() if invoice.created_at else "",
        "submitted_at": invoice.submitted_at.isoformat() if invoice.submitted_at else "",
        "cancelled_at": invoice.cancelled_at.isoformat() if invoice.cancelled_at else "",
        "red_remaining_lines": tr.red_invoice_remaining_lines(db, invoice) if invoice.status == "submitted" else [],
        "lines": lines,
        "totals": {k: from_cents(v) for k, v in totals.items()},
    }


def _red_invoice_out(db, red: TradeRedInvoice) -> dict:
    inv_doc = db.get(TradeInvoice, red.original_invoice_id) if red.original_invoice_id else None
    items = {i.id: i for i in db.scalars(select(Item).where(Item.id.in_([l.item_id for l in red.lines] or [0]))).all()}
    lines = []
    totals = {"net": 0, "tax": 0, "gross": 0}
    for l in red.lines:
        it = items.get(l.item_id)
        lines.append({
            "id": l.id, "line_no": l.line_no, "item_id": l.item_id,
            "item_code": it.code if it else "", "item_name": it.name if it else "",
            "uom": it.uom if it else "",
            "tax_rate": l.tax_rate,
            "amount": from_cents(l.amount), "tax_amount": from_cents(l.tax_amount),
            "gross_amount": from_cents(l.amount + l.tax_amount),
            "source_line_id": l.source_line_id or 0,
            "note": l.note,
        })
        totals["net"] += l.amount
        totals["tax"] += l.tax_amount
        totals["gross"] += l.amount + l.tax_amount
    return {
        "id": red.id, "kind": red.kind, "doc_no": red.doc_no,
        **_partner_brief(db, red.partner_id),
        "original_invoice_id": red.original_invoice_id,
        "original_invoice_doc_no": inv_doc.doc_no if inv_doc else "",
        "vdate": red.vdate.isoformat(), "period": red.period,
        "status": red.status, "status_label": STATUS_LABELS.get(red.status, red.status),
        "note": red.note, "maker": red.maker,
        **_voucher_brief(db, red.voucher_id),
        "created_at": red.created_at.isoformat() if red.created_at else "",
        "submitted_at": red.submitted_at.isoformat() if red.submitted_at else "",
        "cancelled_at": red.cancelled_at.isoformat() if red.cancelled_at else "",
        "lines": lines,
        "totals": {k: from_cents(v) for k, v in totals.items()},
    }


def _payment_out(db, p: TradePayment) -> dict:
    inv_doc = db.get(TradeInvoice, p.invoice_id) if p.invoice_id else None
    acc = db.get(Account, p.account_id) if p.account_id else None
    return {
        "id": p.id, "kind": p.kind, "doc_no": p.doc_no,
        **_partner_brief(db, p.partner_id),
        "invoice_id": p.invoice_id, "invoice_doc_no": inv_doc.doc_no if inv_doc else "",
        "account_id": p.account_id, "account_name": f"{acc.code} {acc.name}" if acc else "",
        "amount": from_cents(p.amount),
        "vdate": p.vdate.isoformat(), "period": p.period,
        "status": p.status, "status_label": STATUS_LABELS.get(p.status, p.status),
        "note": p.note, "maker": p.maker,
        **_voucher_brief(db, p.voucher_id),
        "created_at": p.created_at.isoformat() if p.created_at else "",
        "submitted_at": p.submitted_at.isoformat() if p.submitted_at else "",
        "cancelled_at": p.cancelled_at.isoformat() if p.cancelled_at else "",
    }


def _return_out(db, r: TradeReturn) -> dict:
    items = {i.id: i for i in db.scalars(select(Item).where(Item.id.in_([l.item_id for l in r.lines] or [0]))).all()}
    ref_entry = db.get(StockEntry, r.ref_entry_id) if r.ref_entry_id else None
    rentry = db.get(StockEntry, r.stock_entry_id) if r.stock_entry_id else None
    lines = []
    totals = {"net": 0, "tax": 0, "gross": 0, "cost": 0}
    for l in r.lines:
        it = items.get(l.item_id)
        lines.append({
            "id": l.id, "line_no": l.line_no, "item_id": l.item_id,
            "item_code": it.code if it else "", "item_name": it.name if it else "",
            "uom": it.uom if it else "",
            "qty": inv.from_qty_milli(l.qty), "unit_price": from_cents(l.unit_price),
            "tax_rate": l.tax_rate,
            "amount": from_cents(l.amount), "tax_amount": from_cents(l.tax_amount),
            "gross_amount": from_cents(l.amount + l.tax_amount),
            "cost_amount": from_cents(l.cost_amount),
            "lot_code": l.lot_code or "", "source_line_id": l.source_line_id or 0,
            "note": l.note,
        })
        totals["net"] += l.amount
        totals["tax"] += l.tax_amount
        totals["gross"] += l.amount + l.tax_amount
        totals["cost"] += l.cost_amount
    return {
        "id": r.id, "kind": r.kind, "doc_no": r.doc_no,
        **_partner_brief(db, r.partner_id),
        "ref_entry_id": r.ref_entry_id,
        "ref_entry_doc_no": ref_entry.doc_no if ref_entry else "",
        "stock_entry_id": r.stock_entry_id,
        "stock_entry_doc_no": rentry.doc_no if rentry else "",
        "vdate": r.vdate.isoformat(), "period": r.period,
        "status": r.status, "status_label": STATUS_LABELS.get(r.status, r.status),
        "note": r.note, "maker": r.maker,
        **_voucher_brief(db, r.voucher_id),
        "stock_voucher_id": rentry.voucher_id if rentry else None,
        "stock_voucher_no": _voucher_brief(db, rentry.voucher_id)["voucher_no"] if rentry else "",
        "stock_voucher_status": _voucher_brief(db, rentry.voucher_id)["voucher_status"] if rentry else "",
        "created_at": r.created_at.isoformat() if r.created_at else "",
        "submitted_at": r.submitted_at.isoformat() if r.submitted_at else "",
        "cancelled_at": r.cancelled_at.isoformat() if r.cancelled_at else "",
        "lines": lines,
        "totals": {k: from_cents(v) for k, v in totals.items()},
    }


# ------------------------------------------------------------------ 元数据
@router.get("/meta")
def trade_meta(db=Depends(get_db), user=Depends(current_user)):
    company = db.scalar(select(Company).limit(1))
    taxpayer = tr._taxpayer_type(db, date.today())
    periods = tax_policy.list_taxpayer_periods(db)
    threshold = tax_policy.small_scale_monthly_threshold(db)
    partners = db.scalars(select(Partner).where(Partner.enabled == True).order_by(Partner.ptype, Partner.name)).all()  # noqa: E712
    items = db.scalars(select(Item).where(Item.enabled == True).order_by(Item.code)).all()  # noqa: E712
    warehouses = db.scalars(select(Warehouse).where(Warehouse.enabled == True).order_by(Warehouse.code)).all()  # noqa: E712
    accounts = db.scalars(
        select(Account).where(Account.is_leaf.is_(True), Account.enabled.is_(True), Account.cat == "asset", Account.direction == "dr")
        .order_by(Account.code)
    ).all()
    return {
        "company": {
            "name": company.name if company else "",
            "taxpayer_type": taxpayer,
            "taxpayer_type_label": "一般纳税人" if taxpayer == "general" else "小规模纳税人",
        },
        "taxpayer_type": taxpayer,
        "tax_rates": TAX_RATES,
        "default_tax_rate": 1300 if taxpayer == "general" else 300,
        "small_scale_monthly_threshold": from_cents(threshold),
        "taxpayer_periods": [
            {
                "id": p.id,
                "taxpayer_type": p.taxpayer_type,
                "taxpayer_type_label": tax_policy.TAXPAYER_TYPES.get(p.taxpayer_type, p.taxpayer_type),
                "effective_from": p.effective_from.isoformat(),
                "effective_to": p.effective_to.isoformat() if p.effective_to else None,
                "note": p.note,
            }
            for p in periods
        ],
        "partners": [
            {"id": p.id, "ptype": p.ptype, "code": p.code, "name": p.name, "tax_rate": p.tax_rate}
            for p in partners
        ],
        "items": [
            {
                "id": i.id, "code": i.code, "name": i.name, "spec": i.spec, "uom": i.uom,
                "tax_rate": i.tax_rate, "valuation_method": i.valuation_method,
                "is_lot": i.valuation_method in inv.LOT_METHODS,
            }
            for i in items
        ],
        "warehouses": [{"id": w.id, "code": w.code, "name": w.name} for w in warehouses],
        "accounts": [{"id": a.id, "code": a.code, "name": a.name} for a in accounts],
    }


# ------------------------------------------------------------------ 订单
class LineIn(BaseModel):
    item_id: Optional[int] = None
    qty: Optional[float] = None
    unit_price: Optional[float] = None
    tax_rate: Optional[int] = None
    lot_code: str = ""
    source_line_id: Optional[int] = None
    note: str = ""


class OrderIn(BaseModel):
    vdate: str
    partner_id: int
    note: str = ""
    lines: list[LineIn] = Field(default_factory=list)


class OrderPatch(BaseModel):
    vdate: Optional[str] = None
    partner_id: Optional[int] = None
    note: Optional[str] = None
    lines: Optional[list[LineIn]] = None


def _lines_payload(lines) -> list[dict]:
    return [l.model_dump() for l in (lines or [])]


def _order_merge_data(order: TradeOrder, body: OrderPatch) -> dict:
    data = body.model_dump(exclude_unset=True)
    out = {
        "vdate": data.get("vdate") or order.vdate.isoformat(),
        "partner_id": data.get("partner_id") if data.get("partner_id") is not None else order.partner_id,
        "note": data.get("note") if "note" in data else order.note,
        "lines": data.get("lines") if data.get("lines") is not None else [
            {
                "item_id": l.item_id, "qty": inv.from_qty_milli(l.qty),
                "unit_price": from_cents(l.unit_price), "tax_rate": l.tax_rate, "note": l.note,
            }
            for l in order.lines
        ],
    }
    return out


@router.get("/orders")
def list_orders(kind: Optional[str] = None, status: Optional[str] = None, q: Optional[str] = None,
                db=Depends(get_db), user=Depends(current_user)):
    stmt = select(TradeOrder)
    if kind:
        stmt = stmt.where(TradeOrder.kind == kind)
    if status:
        stmt = stmt.where(TradeOrder.status == status)
    if q:
        stmt = stmt.where(or_(TradeOrder.doc_no.like(f"%{q}%"), TradeOrder.note.like(f"%{q}%")))
    rows = db.scalars(stmt.order_by(TradeOrder.vdate.desc(), TradeOrder.id.desc()).limit(200)).all()
    return {"rows": [_order_out(db, o) for o in rows]}


@router.post("/orders")
def create_order(body: OrderIn, kind: Literal["purchase", "sales"] = "purchase",
                 db=Depends(get_db), user=Depends(current_user)):
    try:
        order = tr.create_order(db, kind, body.model_dump(), user)
        log(db, user, "trade.order.create", order.doc_no, kind)
        db.commit()
    except (tr.TradeError, inv.InventoryError) as e:
        db.rollback()
        raise HTTPException(400, str(e))
    db.refresh(order)
    return _order_out(db, order)


@router.put("/orders/{oid}")
def update_order(oid: int, body: OrderPatch, db=Depends(get_db), user=Depends(current_user)):
    order = db.get(TradeOrder, oid)
    if not order:
        raise HTTPException(404, "订单不存在")
    try:
        tr.update_order(db, order, _order_merge_data(order, body), user)
        log(db, user, "trade.order.update", order.doc_no, "")
        db.commit()
    except (tr.TradeError, inv.InventoryError) as e:
        db.rollback()
        raise HTTPException(400, str(e))
    db.refresh(order)
    return _order_out(db, order)


@router.delete("/orders/{oid}")
def delete_order(oid: int, db=Depends(get_db), user=Depends(current_user)):
    order = db.get(TradeOrder, oid)
    if not order:
        raise HTTPException(404, "订单不存在")
    doc_no = order.doc_no
    try:
        tr.delete_order(db, order)
        log(db, user, "trade.order.delete", doc_no, "")
        db.commit()
    except (tr.TradeError, inv.InventoryError) as e:
        db.rollback()
        raise HTTPException(400, str(e))
    return {"ok": True}


@router.post("/orders/{oid}/submit")
def submit_order(oid: int, db=Depends(get_db), user=Depends(current_user)):
    order = db.get(TradeOrder, oid)
    if not order:
        raise HTTPException(404, "订单不存在")
    try:
        tr.submit_order(db, order, user)
        log(db, user, "trade.order.submit", order.doc_no, "")
        db.commit()
    except (tr.TradeError, inv.InventoryError) as e:
        db.rollback()
        raise HTTPException(400, str(e))
    db.refresh(order)
    return _order_out(db, order)


@router.post("/orders/{oid}/cancel")
def cancel_order(oid: int, db=Depends(get_db), user=Depends(current_user)):
    order = db.get(TradeOrder, oid)
    if not order:
        raise HTTPException(404, "订单不存在")
    try:
        tr.cancel_order(db, order, user)
        log(db, user, "trade.order.cancel", order.doc_no, "")
        db.commit()
    except (tr.TradeError, inv.InventoryError) as e:
        db.rollback()
        raise HTTPException(400, str(e))
    db.refresh(order)
    return _order_out(db, order)


class PushIn(BaseModel):
    warehouse_id: Optional[int] = None
    vdate: Optional[str] = None
    lot_codes: dict[str, str] = Field(default_factory=dict)


@router.post("/orders/{oid}/push")
def push_order(oid: int, body: PushIn | None = None, db=Depends(get_db), user=Depends(current_user)):
    order = db.get(TradeOrder, oid)
    if not order:
        raise HTTPException(404, "订单不存在")
    body = body or PushIn()
    try:
        entry = tr.push_order(db, order, user, body.model_dump())
        log(db, user, "trade.order.push", order.doc_no, entry.doc_no)
        db.commit()
    except (tr.TradeError, inv.InventoryError) as e:
        db.rollback()
        raise HTTPException(400, str(e))
    db.refresh(entry)
    return _entry_out(db, entry)


# ------------------------------------------------------------------ 采购入库 / 销售发货
class EntryIn(BaseModel):
    purpose: Literal["purchase_in", "sales_out"] = "purchase_in"
    vdate: str
    partner_id: int
    warehouse_id: int
    order_id: Optional[int] = None
    note: str = ""
    lines: list[LineIn] = Field(default_factory=list)


class EntryPatch(BaseModel):
    vdate: Optional[str] = None
    partner_id: Optional[int] = None
    warehouse_id: Optional[int] = None
    note: Optional[str] = None
    lines: Optional[list[LineIn]] = None


@router.get("/entries")
def list_entries(purpose: Optional[str] = None, status: Optional[str] = None, q: Optional[str] = None,
                 period: Optional[str] = None, db=Depends(get_db), user=Depends(current_user)):
    stmt = select(StockEntry).where(StockEntry.purpose.in_(("purchase_in", "sales_out")))
    if purpose:
        stmt = stmt.where(StockEntry.purpose == purpose)
    if status:
        stmt = stmt.where(StockEntry.status == status)
    if period:
        stmt = stmt.where(StockEntry.period == period)
    if q:
        stmt = stmt.where(StockEntry.doc_no.like(f"%{q}%"))
    rows = db.scalars(stmt.order_by(StockEntry.vdate.desc(), StockEntry.id.desc()).limit(200)).all()
    return {"rows": [_entry_out(db, e) for e in rows]}


@router.get("/entries/{eid}")
def get_entry(eid: int, db=Depends(get_db), user=Depends(current_user)):
    entry = db.get(StockEntry, eid)
    if not entry or entry.purpose not in ("purchase_in", "sales_out"):
        raise HTTPException(404, "单据不存在")
    return _entry_out(db, entry)


@router.post("/entries")
def create_entry(body: EntryIn, db=Depends(get_db), user=Depends(current_user)):
    try:
        entry = tr.create_stock_doc(db, body.purpose, body.model_dump(), user)
        log(db, user, "trade.entry.create", entry.doc_no, body.purpose)
        db.commit()
    except (tr.TradeError, inv.InventoryError) as e:
        db.rollback()
        raise HTTPException(400, str(e))
    db.refresh(entry)
    return _entry_out(db, entry)


def _entry_merge_data(entry: StockEntry, body: EntryPatch) -> dict:
    data = body.model_dump(exclude_unset=True)
    return {
        "purpose": entry.purpose,
        "vdate": data.get("vdate") or entry.vdate.isoformat(),
        "partner_id": data.get("partner_id") if data.get("partner_id") is not None else entry.partner_id,
        "warehouse_id": data.get("warehouse_id") if data.get("warehouse_id") is not None else (
            entry.to_warehouse_id if entry.purpose == "purchase_in" else entry.from_warehouse_id
        ),
        "note": data.get("note") if "note" in data else entry.note,
        "lines": data.get("lines") if data.get("lines") is not None else [
            {
                "item_id": l.item_id, "qty": inv.from_qty_milli(l.qty),
                "unit_price": from_cents(l.unit_price), "tax_rate": l.tax_rate,
                "lot_code": l.lot_code or "", "source_line_id": l.source_line_id or None,
                "note": l.note,
            }
            for l in entry.lines
        ],
    }


@router.put("/entries/{eid}")
def update_entry(eid: int, body: EntryPatch, db=Depends(get_db), user=Depends(current_user)):
    entry = db.get(StockEntry, eid)
    if not entry or entry.purpose not in ("purchase_in", "sales_out"):
        raise HTTPException(404, "单据不存在")
    try:
        tr.update_stock_doc(db, entry, _entry_merge_data(entry, body), user)
        log(db, user, "trade.entry.update", entry.doc_no, "")
        db.commit()
    except (tr.TradeError, inv.InventoryError) as e:
        db.rollback()
        raise HTTPException(400, str(e))
    db.refresh(entry)
    return _entry_out(db, entry)


@router.delete("/entries/{eid}")
def delete_entry(eid: int, db=Depends(get_db), user=Depends(current_user)):
    entry = db.get(StockEntry, eid)
    if not entry or entry.purpose not in ("purchase_in", "sales_out"):
        raise HTTPException(404, "单据不存在")
    doc_no = entry.doc_no
    try:
        tr.delete_stock_doc(db, entry)
        log(db, user, "trade.entry.delete", doc_no, "")
        db.commit()
    except (tr.TradeError, inv.InventoryError) as e:
        db.rollback()
        raise HTTPException(400, str(e))
    return {"ok": True}


@router.post("/entries/{eid}/submit")
def submit_entry(eid: int, db=Depends(get_db), user=Depends(current_user)):
    entry = db.get(StockEntry, eid)
    if not entry or entry.purpose not in ("purchase_in", "sales_out"):
        raise HTTPException(404, "单据不存在")
    try:
        tr.submit_stock_doc(db, entry, user)
        log(db, user, "trade.entry.submit", entry.doc_no, f"凭证 ID {entry.voucher_id or '-'}")
        db.commit()
    except (tr.TradeError, inv.InventoryError) as e:
        db.rollback()
        raise HTTPException(400, str(e))
    db.refresh(entry)
    return _entry_out(db, entry)


@router.post("/entries/{eid}/cancel")
def cancel_entry(eid: int, db=Depends(get_db), user=Depends(current_user)):
    entry = db.get(StockEntry, eid)
    if not entry or entry.purpose not in ("purchase_in", "sales_out"):
        raise HTTPException(404, "单据不存在")
    try:
        tr.cancel_stock_doc(db, entry, user)
        log(db, user, "trade.entry.cancel", entry.doc_no, "")
        db.commit()
    except (tr.TradeError, inv.InventoryError) as e:
        db.rollback()
        raise HTTPException(400, str(e))
    db.refresh(entry)
    return _entry_out(db, entry)


class EntryActionIn(BaseModel):
    vdate: Optional[str] = None
    note: str = ""


@router.post("/entries/{eid}/invoice")
def entry_to_invoice(eid: int, body: EntryActionIn | None = None, db=Depends(get_db), user=Depends(current_user)):
    entry = db.get(StockEntry, eid)
    if not entry or entry.purpose not in ("purchase_in", "sales_out"):
        raise HTTPException(404, "单据不存在")
    body = body or EntryActionIn()
    try:
        invoice = tr.invoice_from_entry(db, entry, user, body.model_dump())
        log(db, user, "trade.invoice.from_entry", invoice.doc_no, entry.doc_no)
        db.commit()
    except (tr.TradeError, inv.InventoryError) as e:
        db.rollback()
        raise HTTPException(400, str(e))
    db.refresh(invoice)
    return _invoice_out(db, invoice)


@router.post("/entries/{eid}/return")
def entry_to_return(eid: int, body: EntryActionIn | None = None, db=Depends(get_db), user=Depends(current_user)):
    entry = db.get(StockEntry, eid)
    if not entry or entry.purpose not in ("purchase_in", "sales_out"):
        raise HTTPException(404, "单据不存在")
    body = body or EntryActionIn()
    try:
        ret = tr.return_from_entry(db, entry, user, body.model_dump())
        log(db, user, "trade.return.from_entry", ret.doc_no, entry.doc_no)
        db.commit()
    except (tr.TradeError, inv.InventoryError) as e:
        db.rollback()
        raise HTTPException(400, str(e))
    db.refresh(ret)
    return _return_out(db, ret)


# ------------------------------------------------------------------ 发票
class InvoiceIn(BaseModel):
    kind: Literal["purchase", "sales"]
    vdate: str
    partner_id: Optional[int] = None
    ref_entry_id: Optional[int] = None
    warehouse_id: Optional[int] = None
    note: str = ""
    lines: list[LineIn] = Field(default_factory=list)


class InvoicePatch(BaseModel):
    vdate: Optional[str] = None
    partner_id: Optional[int] = None
    warehouse_id: Optional[int] = None
    note: Optional[str] = None
    lines: Optional[list[LineIn]] = None


def _invoice_merge_data(invoice: TradeInvoice, body: InvoicePatch) -> dict:
    data = body.model_dump(exclude_unset=True)
    return {
        "vdate": data.get("vdate") or invoice.vdate.isoformat(),
        "partner_id": data.get("partner_id") if data.get("partner_id") is not None else invoice.partner_id,
        "ref_entry_id": invoice.ref_entry_id,
        "warehouse_id": data.get("warehouse_id") if data.get("warehouse_id") is not None else invoice.warehouse_id,
        "note": data.get("note") if "note" in data else invoice.note,
        "lines": data.get("lines") if data.get("lines") is not None else [
            {
                "item_id": l.item_id, "qty": inv.from_qty_milli(l.qty),
                "unit_price": from_cents(l.unit_price), "tax_rate": l.tax_rate,
                "lot_code": l.lot_code or "", "source_line_id": l.source_line_id or None,
                "note": l.note,
            }
            for l in invoice.lines
        ],
    }


@router.get("/invoices")
def list_invoices(kind: Optional[str] = None, status: Optional[str] = None, q: Optional[str] = None,
                  period: Optional[str] = None, db=Depends(get_db), user=Depends(current_user)):
    stmt = select(TradeInvoice)
    if kind:
        stmt = stmt.where(TradeInvoice.kind == kind)
    if status:
        stmt = stmt.where(TradeInvoice.status == status)
    if period:
        stmt = stmt.where(TradeInvoice.period == period)
    if q:
        stmt = stmt.where(TradeInvoice.doc_no.like(f"%{q}%"))
    rows = db.scalars(stmt.order_by(TradeInvoice.vdate.desc(), TradeInvoice.id.desc()).limit(200)).all()
    return {"rows": [_invoice_out(db, i) for i in rows]}


@router.get("/invoices/{iid}")
def get_invoice(iid: int, db=Depends(get_db), user=Depends(current_user)):
    invoice = db.get(TradeInvoice, iid)
    if not invoice:
        raise HTTPException(404, "发票不存在")
    return _invoice_out(db, invoice)


@router.post("/invoices")
def create_invoice(body: InvoiceIn, db=Depends(get_db), user=Depends(current_user)):
    try:
        invoice = tr.create_invoice(db, body.kind, body.model_dump(), user)
        log(db, user, "trade.invoice.create", invoice.doc_no, body.kind)
        db.commit()
    except (tr.TradeError, inv.InventoryError) as e:
        db.rollback()
        raise HTTPException(400, str(e))
    db.refresh(invoice)
    return _invoice_out(db, invoice)


@router.put("/invoices/{iid}")
def update_invoice(iid: int, body: InvoicePatch, db=Depends(get_db), user=Depends(current_user)):
    invoice = db.get(TradeInvoice, iid)
    if not invoice:
        raise HTTPException(404, "发票不存在")
    try:
        tr.update_invoice(db, invoice, _invoice_merge_data(invoice, body), user)
        log(db, user, "trade.invoice.update", invoice.doc_no, "")
        db.commit()
    except (tr.TradeError, inv.InventoryError) as e:
        db.rollback()
        raise HTTPException(400, str(e))
    db.refresh(invoice)
    return _invoice_out(db, invoice)


@router.delete("/invoices/{iid}")
def delete_invoice(iid: int, db=Depends(get_db), user=Depends(current_user)):
    invoice = db.get(TradeInvoice, iid)
    if not invoice:
        raise HTTPException(404, "发票不存在")
    doc_no = invoice.doc_no
    try:
        tr.delete_invoice(db, invoice)
        log(db, user, "trade.invoice.delete", doc_no, "")
        db.commit()
    except (tr.TradeError, inv.InventoryError) as e:
        db.rollback()
        raise HTTPException(400, str(e))
    return {"ok": True}


@router.post("/invoices/{iid}/submit")
def submit_invoice(iid: int, db=Depends(get_db), user=Depends(current_user)):
    invoice = db.get(TradeInvoice, iid)
    if not invoice:
        raise HTTPException(404, "发票不存在")
    try:
        tr.submit_invoice(db, invoice, user)
        log(db, user, "trade.invoice.submit", invoice.doc_no, f"凭证 ID {invoice.voucher_id or '-'}")
        db.commit()
    except (tr.TradeError, inv.InventoryError) as e:
        db.rollback()
        raise HTTPException(400, str(e))
    db.refresh(invoice)
    return _invoice_out(db, invoice)


@router.post("/invoices/{iid}/cancel")
def cancel_invoice(iid: int, db=Depends(get_db), user=Depends(current_user)):
    invoice = db.get(TradeInvoice, iid)
    if not invoice:
        raise HTTPException(404, "发票不存在")
    try:
        tr.cancel_invoice(db, invoice, user)
        log(db, user, "trade.invoice.cancel", invoice.doc_no, "")
        db.commit()
    except (tr.TradeError, inv.InventoryError) as e:
        db.rollback()
        raise HTTPException(400, str(e))
    db.refresh(invoice)
    return _invoice_out(db, invoice)


# ------------------------------------------------------------------ 收付款
class PaymentIn(BaseModel):
    kind: Literal["purchase", "sales"]
    vdate: str
    partner_id: Optional[int] = None
    invoice_id: Optional[int] = None
    account_id: int
    amount: float
    note: str = ""


class PaymentPatch(BaseModel):
    vdate: Optional[str] = None
    partner_id: Optional[int] = None
    invoice_id: Optional[int] = None
    account_id: Optional[int] = None
    amount: Optional[float] = None
    note: Optional[str] = None


def _payment_merge_data(p: TradePayment, body: PaymentPatch) -> dict:
    data = body.model_dump(exclude_unset=True)
    return {
        "vdate": data.get("vdate") or p.vdate.isoformat(),
        "partner_id": data.get("partner_id") if data.get("partner_id") is not None else p.partner_id,
        "invoice_id": data.get("invoice_id") if "invoice_id" in data else p.invoice_id,
        "account_id": data.get("account_id") if data.get("account_id") is not None else p.account_id,
        "amount": data.get("amount") if data.get("amount") is not None else from_cents(p.amount),
        "note": data.get("note") if "note" in data else p.note,
    }


@router.get("/payments")
def list_payments(kind: Optional[str] = None, status: Optional[str] = None, q: Optional[str] = None,
                  db=Depends(get_db), user=Depends(current_user)):
    stmt = select(TradePayment)
    if kind:
        stmt = stmt.where(TradePayment.kind == kind)
    if status:
        stmt = stmt.where(TradePayment.status == status)
    if q:
        stmt = stmt.where(TradePayment.doc_no.like(f"%{q}%"))
    rows = db.scalars(stmt.order_by(TradePayment.vdate.desc(), TradePayment.id.desc()).limit(200)).all()
    return {"rows": [_payment_out(db, p) for p in rows]}


@router.post("/payments")
def create_payment(body: PaymentIn, db=Depends(get_db), user=Depends(current_user)):
    try:
        p = tr.create_payment(db, body.kind, body.model_dump(), user)
        log(db, user, "trade.payment.create", p.doc_no, body.kind)
        db.commit()
    except (tr.TradeError, inv.InventoryError) as e:
        db.rollback()
        raise HTTPException(400, str(e))
    db.refresh(p)
    return _payment_out(db, p)


@router.put("/payments/{pid}")
def update_payment(pid: int, body: PaymentPatch, db=Depends(get_db), user=Depends(current_user)):
    p = db.get(TradePayment, pid)
    if not p:
        raise HTTPException(404, "收付款单不存在")
    try:
        tr.update_payment(db, p, _payment_merge_data(p, body), user)
        log(db, user, "trade.payment.update", p.doc_no, "")
        db.commit()
    except (tr.TradeError, inv.InventoryError) as e:
        db.rollback()
        raise HTTPException(400, str(e))
    db.refresh(p)
    return _payment_out(db, p)


@router.delete("/payments/{pid}")
def delete_payment(pid: int, db=Depends(get_db), user=Depends(current_user)):
    p = db.get(TradePayment, pid)
    if not p:
        raise HTTPException(404, "收付款单不存在")
    doc_no = p.doc_no
    try:
        tr.delete_payment(db, p)
        log(db, user, "trade.payment.delete", doc_no, "")
        db.commit()
    except (tr.TradeError, inv.InventoryError) as e:
        db.rollback()
        raise HTTPException(400, str(e))
    return {"ok": True}


@router.post("/payments/{pid}/submit")
def submit_payment(pid: int, db=Depends(get_db), user=Depends(current_user)):
    p = db.get(TradePayment, pid)
    if not p:
        raise HTTPException(404, "收付款单不存在")
    try:
        tr.submit_payment(db, p, user)
        log(db, user, "trade.payment.submit", p.doc_no, f"凭证 ID {p.voucher_id or '-'}")
        db.commit()
    except (tr.TradeError, inv.InventoryError) as e:
        db.rollback()
        raise HTTPException(400, str(e))
    db.refresh(p)
    return _payment_out(db, p)


@router.post("/payments/{pid}/cancel")
def cancel_payment(pid: int, db=Depends(get_db), user=Depends(current_user)):
    p = db.get(TradePayment, pid)
    if not p:
        raise HTTPException(404, "收付款单不存在")
    try:
        tr.cancel_payment(db, p, user)
        log(db, user, "trade.payment.cancel", p.doc_no, "")
        db.commit()
    except (tr.TradeError, inv.InventoryError) as e:
        db.rollback()
        raise HTTPException(400, str(e))
    db.refresh(p)
    return _payment_out(db, p)


# ------------------------------------------------------------------ 退货
class ReturnIn(BaseModel):
    kind: Literal["purchase", "sales"]
    vdate: str
    ref_entry_id: int
    note: str = ""
    lines: list[LineIn] = Field(default_factory=list)


class ReturnPatch(BaseModel):
    vdate: Optional[str] = None
    note: Optional[str] = None
    lines: Optional[list[LineIn]] = None


def _return_merge_data(r: TradeReturn, body: ReturnPatch) -> dict:
    data = body.model_dump(exclude_unset=True)
    return {
        "vdate": data.get("vdate") or r.vdate.isoformat(),
        "ref_entry_id": r.ref_entry_id,
        "note": data.get("note") if "note" in data else r.note,
        "lines": data.get("lines") if data.get("lines") is not None else [
            {
                "source_line_id": l.source_line_id, "qty": inv.from_qty_milli(l.qty), "note": l.note,
            }
            for l in r.lines
        ],
    }


@router.get("/returns")
def list_returns(kind: Optional[str] = None, status: Optional[str] = None, q: Optional[str] = None,
                 db=Depends(get_db), user=Depends(current_user)):
    stmt = select(TradeReturn)
    if kind:
        stmt = stmt.where(TradeReturn.kind == kind)
    if status:
        stmt = stmt.where(TradeReturn.status == status)
    if q:
        stmt = stmt.where(TradeReturn.doc_no.like(f"%{q}%"))
    rows = db.scalars(stmt.order_by(TradeReturn.vdate.desc(), TradeReturn.id.desc()).limit(200)).all()
    return {"rows": [_return_out(db, r) for r in rows]}


@router.post("/returns")
def create_return(body: ReturnIn, db=Depends(get_db), user=Depends(current_user)):
    try:
        ret = tr.create_return(db, body.kind, body.model_dump(), user)
        log(db, user, "trade.return.create", ret.doc_no, body.kind)
        db.commit()
    except (tr.TradeError, inv.InventoryError) as e:
        db.rollback()
        raise HTTPException(400, str(e))
    db.refresh(ret)
    return _return_out(db, ret)


@router.put("/returns/{rid}")
def update_return(rid: int, body: ReturnPatch, db=Depends(get_db), user=Depends(current_user)):
    ret = db.get(TradeReturn, rid)
    if not ret:
        raise HTTPException(404, "退货单不存在")
    try:
        tr.update_return(db, ret, _return_merge_data(ret, body), user)
        log(db, user, "trade.return.update", ret.doc_no, "")
        db.commit()
    except (tr.TradeError, inv.InventoryError) as e:
        db.rollback()
        raise HTTPException(400, str(e))
    db.refresh(ret)
    return _return_out(db, ret)


@router.delete("/returns/{rid}")
def delete_return(rid: int, db=Depends(get_db), user=Depends(current_user)):
    ret = db.get(TradeReturn, rid)
    if not ret:
        raise HTTPException(404, "退货单不存在")
    doc_no = ret.doc_no
    try:
        tr.delete_return(db, ret)
        log(db, user, "trade.return.delete", doc_no, "")
        db.commit()
    except (tr.TradeError, inv.InventoryError) as e:
        db.rollback()
        raise HTTPException(400, str(e))
    return {"ok": True}


@router.post("/returns/{rid}/submit")
def submit_return(rid: int, db=Depends(get_db), user=Depends(current_user)):
    ret = db.get(TradeReturn, rid)
    if not ret:
        raise HTTPException(404, "退货单不存在")
    try:
        tr.submit_return(db, ret, user)
        log(db, user, "trade.return.submit", ret.doc_no, f"凭证 ID {ret.voucher_id or '-'}")
        db.commit()
    except (tr.TradeError, inv.InventoryError) as e:
        db.rollback()
        raise HTTPException(400, str(e))
    db.refresh(ret)
    return _return_out(db, ret)


@router.post("/returns/{rid}/cancel")
def cancel_return(rid: int, db=Depends(get_db), user=Depends(current_user)):
    ret = db.get(TradeReturn, rid)
    if not ret:
        raise HTTPException(404, "退货单不存在")
    try:
        tr.cancel_return(db, ret, user)
        log(db, user, "trade.return.cancel", ret.doc_no, "")
        db.commit()
    except (tr.TradeError, inv.InventoryError) as e:
        db.rollback()
        raise HTTPException(400, str(e))
    db.refresh(ret)
    return _return_out(db, ret)


# ------------------------------------------------------------------ 红字发票（P5）
class RedLineIn(BaseModel):
    source_line_id: int
    amount: float
    note: str = ""


class RedInvoiceIn(BaseModel):
    kind: Literal["purchase", "sales"]
    vdate: str
    original_invoice_id: int
    note: str = ""
    lines: list[RedLineIn] = Field(default_factory=list)


class RedInvoicePatch(BaseModel):
    vdate: Optional[str] = None
    note: Optional[str] = None
    lines: Optional[list[RedLineIn]] = None


class RedFromInvoiceIn(BaseModel):
    vdate: Optional[str] = None
    note: str = ""


def _red_merge_data(red: TradeRedInvoice, body: RedInvoicePatch) -> dict:
    data = body.model_dump(exclude_unset=True)
    out = {"vdate": data.get("vdate") or red.vdate.isoformat()}
    if "note" in data:
        out["note"] = data.get("note") or ""
    if data.get("lines") is not None:
        out["lines"] = data["lines"]
    else:
        out["lines"] = [
            {"source_line_id": l.source_line_id, "amount": from_cents(l.amount), "note": l.note}
            for l in red.lines
        ]
    return out


@router.get("/red-invoices")
def list_red_invoices(kind: Optional[str] = None, status: Optional[str] = None, q: Optional[str] = None,
                      period: Optional[str] = None, db=Depends(get_db), user=Depends(current_user)):
    stmt = select(TradeRedInvoice)
    if kind:
        stmt = stmt.where(TradeRedInvoice.kind == kind)
    if status:
        stmt = stmt.where(TradeRedInvoice.status == status)
    if period:
        stmt = stmt.where(TradeRedInvoice.period == period)
    if q:
        stmt = stmt.where(TradeRedInvoice.doc_no.like(f"%{q}%"))
    rows = db.scalars(stmt.order_by(TradeRedInvoice.vdate.desc(), TradeRedInvoice.id.desc()).limit(200)).all()
    return {"rows": [_red_invoice_out(db, r) for r in rows]}


@router.get("/red-invoices/{rid}")
def get_red_invoice(rid: int, db=Depends(get_db), user=Depends(current_user)):
    red = db.get(TradeRedInvoice, rid)
    if not red:
        raise HTTPException(404, "红字发票不存在")
    return _red_invoice_out(db, red)


@router.post("/red-invoices")
def create_red_invoice(body: RedInvoiceIn, db=Depends(get_db), user=Depends(current_user)):
    try:
        red = tr.create_red_invoice(db, body.kind, body.model_dump(), user)
        log(db, user, "trade.red_invoice.create", red.doc_no, body.kind)
        db.commit()
    except (tr.TradeError, inv.InventoryError) as e:
        db.rollback()
        raise HTTPException(400, str(e))
    db.refresh(red)
    return _red_invoice_out(db, red)


@router.put("/red-invoices/{rid}")
def update_red_invoice(rid: int, body: RedInvoicePatch, db=Depends(get_db), user=Depends(current_user)):
    red = db.get(TradeRedInvoice, rid)
    if not red:
        raise HTTPException(404, "红字发票不存在")
    try:
        tr.update_red_invoice(db, red, _red_merge_data(red, body), user)
        log(db, user, "trade.red_invoice.update", red.doc_no, "")
        db.commit()
    except (tr.TradeError, inv.InventoryError) as e:
        db.rollback()
        raise HTTPException(400, str(e))
    db.refresh(red)
    return _red_invoice_out(db, red)


@router.delete("/red-invoices/{rid}")
def delete_red_invoice(rid: int, db=Depends(get_db), user=Depends(current_user)):
    red = db.get(TradeRedInvoice, rid)
    if not red:
        raise HTTPException(404, "红字发票不存在")
    doc_no = red.doc_no
    try:
        tr.delete_red_invoice(db, red)
        log(db, user, "trade.red_invoice.delete", doc_no, "")
        db.commit()
    except (tr.TradeError, inv.InventoryError) as e:
        db.rollback()
        raise HTTPException(400, str(e))
    return {"ok": True}


@router.post("/red-invoices/{rid}/submit")
def submit_red_invoice(rid: int, db=Depends(get_db), user=Depends(current_user)):
    red = db.get(TradeRedInvoice, rid)
    if not red:
        raise HTTPException(404, "红字发票不存在")
    try:
        tr.submit_red_invoice(db, red, user)
        log(db, user, "trade.red_invoice.submit", red.doc_no, f"凭证 ID {red.voucher_id or '-'}")
        db.commit()
    except (tr.TradeError, inv.InventoryError) as e:
        db.rollback()
        raise HTTPException(400, str(e))
    db.refresh(red)
    return _red_invoice_out(db, red)


@router.post("/red-invoices/{rid}/cancel")
def cancel_red_invoice(rid: int, db=Depends(get_db), user=Depends(current_user)):
    red = db.get(TradeRedInvoice, rid)
    if not red:
        raise HTTPException(404, "红字发票不存在")
    try:
        tr.cancel_red_invoice(db, red, user)
        log(db, user, "trade.red_invoice.cancel", red.doc_no, "")
        db.commit()
    except (tr.TradeError, inv.InventoryError) as e:
        db.rollback()
        raise HTTPException(400, str(e))
    db.refresh(red)
    return _red_invoice_out(db, red)


@router.post("/invoices/{iid}/red-invoice")
def invoice_to_red(iid: int, body: RedFromInvoiceIn | None = None, db=Depends(get_db), user=Depends(current_user)):
    invoice = db.get(TradeInvoice, iid)
    if not invoice:
        raise HTTPException(404, "发票不存在")
    body = body or RedFromInvoiceIn()
    try:
        red = tr.red_invoice_from_invoice(db, invoice, user, body.model_dump())
        log(db, user, "trade.red_invoice.from_invoice", red.doc_no, invoice.doc_no)
        db.commit()
    except (tr.TradeError, inv.InventoryError) as e:
        db.rollback()
        raise HTTPException(400, str(e))
    db.refresh(red)
    return _red_invoice_out(db, red)