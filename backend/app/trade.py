"""购销引擎（P3）：采购链 / 销售链。

业务口径（见 docs/architecture/architecture.md）：
- 采购：订单（选填）→ 采购入库（货到票未到挂暂估应付）→ 采购发票（冲暂估、进项税、应付）
  → 付款单（借应付 / 贷银行）；退货以采购退货单红冲（冲应付 + 进项转出 + 冲存货）。
- 销售：订单（选填）→ 销售发货（动库存并结转成本：借主营业务成本 / 贷存货）
  → 销售发票（应收 + 收入 + 销项税）→ 收款单；支持「开票即出库」合并模式；
  退货以销售退货单红冲（红冲收入/销项/应收 + 回库冲成本）。
- 一般纳税人：采购成本按不含税入账，进项税进 2221.01.01；销售销项税进 2221.01.02。
- 小规模纳税人：进项税不可抵扣，采购成本按价税合计入账；销售按征收率计税，进 2221.18 简易计税。
- 金额整数「分」；数量整数 ×1000；不含税单价为「分」。
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import calc
from . import inventory as inv
from . import tax_policy
from .models import Account, Company, Partner, Period, Settle, Voucher, VoucherLine
from .models_inventory import Item, StockEntry, StockEntryLine, StockLedgerEntry, Warehouse
from .models_trade import (
    TradeInvoice,
    TradeInvoiceLine,
    TradeOrder,
    TradeOrderLine,
    TradePayment,
    TradeRedInvoice,
    TradeRedInvoiceLine,
    TradeReturn,
    TradeReturnLine,
)
from .util import from_cents, period_of, to_cents

PURCHASE = "purchase"
SALES = "sales"
KINDS = (PURCHASE, SALES)
DOC_STATUSES = ("draft", "submitted", "cancelled")
STATUS_LABELS = {"draft": "草稿", "submitted": "已提交", "cancelled": "已取消"}
PURPOSE_BY_KIND = {PURCHASE: "purchase_in", SALES: "sales_out"}
RETURN_PURPOSE_BY_KIND = {PURCHASE: "purchase_return", SALES: "sales_return"}
PREFIX = {
    "order": {PURCHASE: "PO", SALES: "SO"},
    "invoice": {PURCHASE: "PI", SALES: "SI"},
    "payment": {PURCHASE: "PP", SALES: "SR"},
    "return": {PURCHASE: "PRT", SALES: "SRT"},
}
SOURCE_DOC_BY_KIND = {PURCHASE: "purchase_invoice", SALES: "sales_invoice"}
PAYMENT_SOURCE_DOC = {PURCHASE: "purchase_payment", SALES: "sales_payment"}


class TradeError(ValueError):
    """购销业务校验错误（路由层转为 HTTP 400）。"""


# 业务侧上限：与库存域 SQLite 64 位整数保护配套，避免极值订单落库/下推时溢出。
MAX_UNIT_PRICE_CENTS = 100_000_000_000  # 不含税单价上限：10 亿元
MAX_UNIT_PRICE_TEXT = "1,000,000,000.00"


def _check_line_amount(value: int, idx: int) -> None:
    if abs(int(value)) > inv.MAX_AMOUNT_CENTS:
        raise TradeError(f"第 {idx} 行金额超出系统支持范围（单行不能超过 {inv.MAX_AMOUNT_TEXT} 元）")


# ------------------------------------------------------------------ 基础工具
def _round_div(numerator, denominator) -> int:
    if not denominator:
        return 0
    return int((Decimal(int(numerator)) / Decimal(int(denominator))).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _line_net(unit_price: int, qty_milli: int) -> int:
    """不含税金额 = 不含税单价（分） × 数量（×1000） / 1000。"""
    return int((Decimal(int(unit_price)) * Decimal(int(qty_milli)) / Decimal(1000)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _line_tax(net: int, tax_rate: int) -> int:
    return int((Decimal(int(net)) * Decimal(int(tax_rate)) / Decimal(10000)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _taxpayer_type(db: Session, on_date: date | None = None) -> str:
    """按业务日期取纳税人身份（P5：纳税人身份生效期间优先，无记录回退 company.taxpayer_type）。"""
    return tax_policy.effective_taxpayer_type(db, on_date)


def _parse_date(value) -> date:
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if isinstance(value, datetime):
        return value.date()
    try:
        return date.fromisoformat(str(value or "")[:10])
    except Exception:
        raise TradeError(f"业务日期格式不正确：{value}（应为 YYYY-MM-DD）")


def _require_period(db: Session, period: str, *, need_open: bool = True) -> Period:
    p = db.scalar(select(Period).where(Period.code == period))
    if not p:
        raise TradeError(f"会计期间 {period} 不存在，请先在期间管理中开启")
    if need_open and p.status == "closed":
        raise TradeError(f"期间 {period} 已结账，不能新增或修改单据")
    return p


def _require_partner(db: Session, partner_id, ptype: str) -> Partner:
    if not partner_id:
        raise TradeError("请选择往来单位")
    p = db.get(Partner, partner_id)
    if not p:
        raise TradeError("往来单位不存在")
    if not p.enabled:
        raise TradeError(f"往来单位「{p.name}」已停用")
    if p.ptype != ptype:
        raise TradeError(
            f"往来单位「{p.name}」是{'客户' if p.ptype == 'customer' else '供应商'}，"
            f"当前单据需要{'客户' if ptype == 'customer' else '供应商'}"
        )
    return p


def _require_item(db: Session, item_id, idx: int = 0) -> Item:
    item = db.get(Item, item_id) if item_id else None
    if not item:
        raise TradeError(f"第 {idx} 行存货不存在" if idx else "存货不存在")
    if not item.enabled:
        raise TradeError(f"第 {idx} 行存货「{item.code} {item.name}」已停用" if idx else f"存货「{item.name}」已停用")
    return item


def _require_warehouse(db: Session, warehouse_id) -> Warehouse:
    if not warehouse_id:
        raise TradeError("请选择仓库")
    wh = db.get(Warehouse, warehouse_id)
    if not wh:
        raise TradeError("仓库不存在")
    if not wh.enabled:
        raise TradeError(f"仓库「{wh.name}」已停用")
    return wh


def _acc_by_code(db: Session, code: str, label: str) -> Account:
    acc = db.scalar(select(Account).where(Account.code == code))
    if not acc:
        raise TradeError(f"缺少科目 {code}（{label}），请先在科目表中维护")
    if not acc.enabled:
        raise TradeError(f"科目「{acc.code} {acc.name}」已停用")
    if not acc.is_leaf:
        raise TradeError(f"科目「{acc.code} {acc.name}」不是末级科目")
    return acc


def _leaf_account(db: Session, account_id, label: str) -> Account:
    if not account_id:
        raise TradeError(f"{label}不能为空")
    acc = db.get(Account, account_id)
    if not acc:
        raise TradeError(f"{label}不存在")
    if not acc.enabled:
        raise TradeError(f"{label}「{acc.code} {acc.name}」已停用")
    if not acc.is_leaf:
        raise TradeError(f"{label}「{acc.code} {acc.name}」是上级科目，请选明细科目")
    return acc


def _item_income_account(db: Session, item: Item) -> Account:
    if item.income_account_id:
        return _leaf_account(db, item.income_account_id, f"存货「{item.code}」的收入科目")
    return _acc_by_code(db, "5001.01", "主营业务收入")


def _item_inventory_account(db: Session, item: Item) -> Account:
    return inv._require_inventory_account(db, item.inventory_account_id, f"存货「{item.code}」的存货科目")


def _gen_doc_no(db: Session, model, prefix: str, period: str) -> str:
    base = f"{prefix}-{period.replace('-', '')}-"
    seq = int(db.scalar(select(func.count()).select_from(model).where(model.period == period)) or 0) + 1
    while True:
        doc_no = f"{base}{seq:04d}"
        if not db.scalar(select(model.id).where(model.doc_no == doc_no)):
            return doc_no
        seq += 1


def _qty_text(milli: int) -> str:
    return f"{inv.from_qty_milli(milli):g}"


def _parse_qty(raw, idx: int) -> int:
    try:
        qty = inv.to_qty_milli(raw.get("qty"))
    except inv.InventoryError as e:
        raise TradeError(f"第 {idx} 行：{e}")
    if qty <= 0:
        raise TradeError(f"第 {idx} 行数量必须大于 0")
    return qty


def _parse_price(raw, idx: int, *, default=None, required: bool = True) -> int:
    val = raw.get("unit_price") if raw.get("unit_price") is not None else default
    if val is None:
        if required:
            raise TradeError(f"第 {idx} 行请填写不含税单价")
        return 0
    try:
        cents = to_cents(val)
    except (InvalidOperation, ValueError, OverflowError):
        raise TradeError(f"第 {idx} 行单价格式不正确")
    if cents < 0:
        raise TradeError(f"第 {idx} 行单价不能为负数")
    if cents > MAX_UNIT_PRICE_CENTS:
        raise TradeError(f"第 {idx} 行单价超出系统支持范围（不能超过 {MAX_UNIT_PRICE_TEXT} 元）")
    return cents


def _parse_tax_rate(raw, idx: int, default=None) -> int:
    val = raw.get("tax_rate") if raw.get("tax_rate") is not None else default
    if val is None:
        val = 0
    try:
        rate = int(val)
    except (TypeError, ValueError):
        raise TradeError(f"第 {idx} 行税率格式不正确")
    if rate < 0 or rate > 10000:
        raise TradeError(f"第 {idx} 行税率必须在 0~10000 万分比之间")
    return rate


def _parse_lot(item: Item, raw, idx: int) -> str:
    lot = (raw.get("lot_code") or "").strip()[:60]
    if item.valuation_method in inv.LOT_METHODS and not lot:
        raise TradeError(f"第 {idx} 行存货「{item.code}」采用个别计价，必须填写批次号")
    if item.valuation_method not in inv.LOT_METHODS:
        lot = ""
    return lot


# ------------------------------------------------------------------ 凭证工具
def _vline(account_id, *, debit=0, credit=0, summary="", aux_type="", aux_name="", tax_rate=0) -> dict:
    return {
        "account_id": account_id,
        "debit": int(debit or 0),
        "credit": int(credit or 0),
        "summary": summary[:200],
        "aux_type": aux_type or "",
        "aux_name": aux_name or "",
        "tax_rate": int(tax_rate or 0),
    }


def _add_signed(lines: list, account_id, amount: int, *, positive_debit: bool = True,
                summary: str = "", aux_type="", aux_name="", tax_rate=0):
    """按带符号金额追加分录：正数走上选方向，负数自动反向。"""
    amount = int(amount or 0)
    if amount == 0:
        return
    debit_side = positive_debit if amount > 0 else (not positive_debit)
    amt = abs(amount)
    lines.append(
        _vline(
            account_id,
            debit=amt if debit_side else 0,
            credit=0 if debit_side else amt,
            summary=summary,
            aux_type=aux_type,
            aux_name=aux_name,
            tax_rate=tax_rate,
        )
    )


def _create_trade_voucher(db: Session, *, period: str, vdate: date, note: str,
                          source_doc_type: str, source_doc_id: int,
                          lines: list[dict], user: dict) -> Voucher | None:
    clean = [x for x in lines if x["debit"] or x["credit"]]
    if not clean:
        return None
    payload = [{"account_id": x["account_id"], "debit": x["debit"], "credit": x["credit"]} for x in clean]
    ok, msg = calc.validate_voucher_lines(payload)
    if not ok:
        raise TradeError(f"生成凭证失败：{msg}")
    v = Voucher(
        period=period,
        vdate=vdate,
        word="记",
        seq=inv._next_voucher_seq(db, period, "记"),
        status="draft",
        note=note[:200],
        maker=(user or {}).get("username", ""),
        source="trade",
        source_doc_type=source_doc_type,
        source_doc_id=source_doc_id,
    )
    db.add(v)
    db.flush()
    inv._write_voucher_lines(v, clean)
    db.flush()
    return v


def _void_voucher_if_draft(db: Session, v: Voucher | None, label: str = "关联凭证"):
    if not v:
        return
    if v.status in ("audited", "posted"):
        raise TradeError(f"{label} {v.word}-{v.seq:04d} 已审核/已记账，请先在凭证页反审核后再操作")
    if v.status == "draft":
        v.status = "void"
        db.flush()


# ------------------------------------------------------------------ 订单
def _prepare_order_lines(db: Session, raw_lines: list[dict]) -> list[dict]:
    if not raw_lines:
        raise TradeError("订单至少需要一行明细")
    out = []
    for idx, raw in enumerate(raw_lines, 1):
        item = _require_item(db, raw.get("item_id"), idx)
        qty = _parse_qty(raw, idx)
        unit_price = _parse_price(raw, idx)
        tax_rate = _parse_tax_rate(raw, idx, default=item.tax_rate)
        net = _line_net(unit_price, qty)
        tax = _line_tax(net, tax_rate)
        _check_line_amount(net + tax, idx)
        out.append({
            "line_no": idx, "item_id": item.id, "qty": qty, "unit_price": unit_price,
            "tax_rate": tax_rate, "note": (raw.get("note") or "")[:200],
        })
    return out


def _apply_order(db: Session, order: TradeOrder, kind: str, data: dict, user: dict):
    if kind not in KINDS:
        raise TradeError("未知订单类型")
    vdate = _parse_date(data.get("vdate"))
    period = period_of(vdate)
    _require_period(db, period, need_open=True)
    partner = _require_partner(db, data.get("partner_id"), "supplier" if kind == PURCHASE else "customer")
    prepared = _prepare_order_lines(db, data.get("lines") or [])
    order.kind = kind
    order.partner_id = partner.id
    order.vdate = vdate
    order.period = period
    order.note = (data.get("note") or "")[:200]
    if not order.maker:
        order.maker = (user or {}).get("username", "")
    order.lines.clear()
    db.flush()
    for l in prepared:
        order.lines.append(TradeOrderLine(**l))
    db.flush()


def create_order(db: Session, kind: str, data: dict, user: dict) -> TradeOrder:
    order = TradeOrder(kind=kind, doc_no="", status="draft", maker=(user or {}).get("username", ""))
    _apply_order(db, order, kind, data, user)
    order.doc_no = _gen_doc_no(db, TradeOrder, PREFIX["order"][kind], order.period)
    db.add(order)
    db.flush()
    return order


def update_order(db: Session, order: TradeOrder, data: dict, user: dict) -> TradeOrder:
    if order.status != "draft":
        raise TradeError("只有草稿状态的订单可以修改")
    _apply_order(db, order, order.kind, data, user)
    return order


def delete_order(db: Session, order: TradeOrder):
    if order.status != "draft":
        raise TradeError("只有草稿状态的订单可以删除")
    db.delete(order)
    db.flush()


def submit_order(db: Session, order: TradeOrder, user: dict) -> TradeOrder:
    if order.status != "draft":
        raise TradeError("只有草稿状态的订单可以提交")
    _require_period(db, order.period, need_open=True)
    if not order.lines:
        raise TradeError("订单没有明细行，不能提交")
    order.status = "submitted"
    order.submitted_at = datetime.now()
    db.flush()
    return order


def cancel_order(db: Session, order: TradeOrder, user: dict) -> TradeOrder:
    if order.status == "cancelled":
        raise TradeError("订单已取消")
    _require_period(db, order.period, need_open=True)
    if order.status == "submitted":
        src_type = "purchase_order" if order.kind == PURCHASE else "sales_order"
        used = db.scalar(
            select(func.count()).select_from(StockEntry).where(
                StockEntry.source_doc_type == src_type,
                StockEntry.source_doc_id == order.id,
                StockEntry.status.in_(("draft", "submitted")),
            )
        ) or 0
        if used:
            raise TradeError("订单已有入库/发货单，不能取消")
    order.status = "cancelled"
    order.cancelled_at = datetime.now()
    db.flush()
    return order


def _order_done_qty(db: Session, order: TradeOrder) -> dict[int, int]:
    """已提交下游库存单的累计数量（按订单行 ID）。"""
    src_type = "purchase_order" if order.kind == PURCHASE else "sales_order"
    rows = db.execute(
        select(StockEntryLine.source_line_id, func.coalesce(func.sum(StockEntryLine.qty), 0))
        .join(StockEntry, StockEntry.id == StockEntryLine.entry_id)
        .where(
            StockEntry.source_doc_type == src_type,
            StockEntry.source_doc_id == order.id,
            StockEntry.status == "submitted",
        )
        .group_by(StockEntryLine.source_line_id)
    ).all()
    return {int(k or 0): int(v or 0) for k, v in rows}


def push_order(db: Session, order: TradeOrder, user: dict, data: dict | None = None) -> StockEntry:
    """订单下推生成草稿采购入库单 / 销售发货单（带出未完成数量）。"""
    data = data or {}
    if order.status != "submitted":
        raise TradeError("只有已提交的订单可以下推生成入库/发货单")
    done = _order_done_qty(db, order)
    raw_lines = []
    for l in order.lines:
        remain = l.qty - done.get(l.id, 0)
        if remain <= 0:
            continue
        raw_lines.append({
            "item_id": l.item_id,
            "qty": inv.from_qty_milli(remain),
            "unit_price": from_cents(l.unit_price),
            "tax_rate": l.tax_rate,
            "lot_code": (data.get("lot_codes") or {}).get(str(l.id), ""),
            "source_line_id": l.id,
            "note": l.note,
        })
    if not raw_lines:
        raise TradeError("订单已全部入库/发货，没有可下推的数量")
    vdate = data.get("vdate") or order.vdate.isoformat()
    purpose = PURPOSE_BY_KIND[order.kind]
    return create_stock_doc(
        db,
        purpose,
        {
            "vdate": vdate,
            "warehouse_id": data.get("warehouse_id"),
            "partner_id": order.partner_id,
            "order_id": order.id,
            "note": f"由订单 {order.doc_no} 下推",
            "lines": raw_lines,
        },
        user,
    )


# ------------------------------------------------------------------ 采购入库 / 销售发货（库存单）
def _prepare_stock_doc_lines(db: Session, purpose: str, raw_lines: list[dict], on_date: date | None = None) -> list[dict]:
    if not raw_lines:
        raise TradeError(f"{inv.PURPOSES[purpose]}单至少需要一行明细")
    taxpayer = _taxpayer_type(db, on_date)
    out = []
    for idx, raw in enumerate(raw_lines, 1):
        item = _require_item(db, raw.get("item_id"), idx)
        qty = _parse_qty(raw, idx)
        unit_price = _parse_price(raw, idx)
        tax_rate = _parse_tax_rate(raw, idx, default=item.tax_rate)
        lot = _parse_lot(item, raw, idx)
        net = _line_net(unit_price, qty)
        tax = _line_tax(net, tax_rate)
        _check_line_amount(net + tax, idx)
        amount = None
        if purpose == "purchase_in":
            amount = net if taxpayer == "general" else net + tax
            if amount <= 0:
                raise TradeError(f"第 {idx} 行入库成本必须大于 0（单价为 0 时请检查）")
        elif purpose == "sales_return":
            if raw.get("amount") is None:
                raise TradeError(f"第 {idx} 行缺少退货成本金额")
            try:
                amount = to_cents(raw.get("amount"))
            except (InvalidOperation, ValueError, OverflowError):
                raise TradeError(f"第 {idx} 行退货成本金额格式不正确")
            if amount <= 0:
                raise TradeError(f"第 {idx} 行退货成本必须大于 0")
        if amount is not None:
            _check_line_amount(amount, idx)
        out.append({
            "item_id": item.id,
            "qty": qty,
            "amount": amount,
            "unit_price": unit_price,
            "tax_rate": tax_rate,
            "lot_code": lot,
            "source_line_id": int(raw.get("source_line_id") or 0),
            "note": (raw.get("note") or "")[:200],
        })
    return out


def _stock_doc_raw_lines(prepared: list[dict]) -> list[dict]:
    return [
        {
            "item_id": x["item_id"],
            "qty": inv.from_qty_milli(x["qty"]),
            "amount": from_cents(x["amount"]) if x["amount"] is not None else None,
            "lot_code": x["lot_code"],
            "unit_price": x["unit_price"],
            "tax_rate": x["tax_rate"],
            "source_line_id": x["source_line_id"],
            "note": x["note"],
        }
        for x in prepared
    ]


def _stock_doc_offset_account(db: Session, purpose: str) -> Account:
    if purpose == "purchase_in":
        return _acc_by_code(db, "2202", "应付账款")
    if purpose == "sales_out":
        return _acc_by_code(db, "5401", "主营业务成本")
    if purpose == "purchase_return":
        return _acc_by_code(db, "2202", "应付账款")
    if purpose == "sales_return":
        return _acc_by_code(db, "5401", "主营业务成本")
    raise TradeError(f"未知购销库存单据类型：{purpose}")


def create_stock_doc(db: Session, purpose: str, data: dict, user: dict) -> StockEntry:
    if purpose not in inv.TRADE_PURPOSES:
        raise TradeError(f"未知购销库存单据类型：{purpose}")
    if purpose in ("purchase_in", "purchase_return"):
        partner = _require_partner(db, data.get("partner_id"), "supplier")
    else:
        partner = _require_partner(db, data.get("partner_id"), "customer")
    vdate = _parse_date(data.get("vdate"))
    period = period_of(vdate)
    _require_period(db, period, need_open=True)
    wh = _require_warehouse(db, data.get("warehouse_id"))

    # 四种购销库存单据的仓库方向：入库类用 warehouse_id 作为入库仓，出库类作为出库仓
    src_type, src_id = "", 0
    order_id = data.get("order_id") or data.get("source_doc_id") or 0
    if order_id and (data.get("order_id") is not None or data.get("source_doc_type")):
        order = db.get(TradeOrder, int(order_id))
        expected_kind = PURCHASE if purpose in ("purchase_in", "purchase_return") else SALES
        expected_type = "purchase_order" if expected_kind == PURCHASE else "sales_order"
        if data.get("order_id") is not None:
            if not order or order.kind != expected_kind:
                raise TradeError("来源订单不存在或类型不匹配")
            if order.status != "submitted":
                raise TradeError("来源订单尚未提交")
            src_type, src_id = expected_type, order.id
        else:
            src_type, src_id = (data.get("source_doc_type") or ""), int(order_id)
    elif data.get("source_doc_type"):
        src_type, src_id = data["source_doc_type"], int(data.get("source_doc_id") or 0)

    offset = _stock_doc_offset_account(db, purpose)
    prepared = _prepare_stock_doc_lines(db, purpose, data.get("lines") or [], vdate)
    payload = {
        "purpose": purpose,
        "vdate": vdate.isoformat(),
        "warehouse_id": wh.id,
        "offset_account_id": offset.id,
        "partner_id": partner.id,
        "source_doc_type": src_type,
        "source_doc_id": src_id,
        "note": (data.get("note") or "")[:200],
        "lines": _stock_doc_raw_lines(prepared),
    }
    return inv.create_entry(db, payload, user, internal=True)


def update_stock_doc(db: Session, entry: StockEntry, data: dict, user: dict) -> StockEntry:
    if entry.status != "draft":
        raise TradeError("只有草稿状态的单据可以修改")
    if entry.purpose not in inv.TRADE_PURPOSES:
        raise TradeError("单据类型不正确")
    purpose = data.get("purpose") or entry.purpose
    if purpose != entry.purpose:
        raise TradeError("不能修改单据类型")
    vdate = _parse_date(data.get("vdate") if data.get("vdate") is not None else entry.vdate.isoformat())
    if period_of(vdate) != entry.period:
        raise TradeError("单据日期不能跨期间修改，请取消后重新创建")
    partner_id = data.get("partner_id") if data.get("partner_id") is not None else entry.partner_id
    if purpose in ("purchase_in", "purchase_return"):
        partner = _require_partner(db, partner_id, "supplier")
    else:
        partner = _require_partner(db, partner_id, "customer")
    wh_id = data.get("warehouse_id")
    if wh_id is None:
        wh_id = entry.to_warehouse_id if purpose in ("purchase_in", "sales_return") else entry.from_warehouse_id
    wh = _require_warehouse(db, wh_id)
    offset = _stock_doc_offset_account(db, purpose)
    prepared = _prepare_stock_doc_lines(db, purpose, data.get("lines") or [], vdate)
    payload = {
        "purpose": purpose,
        "vdate": vdate.isoformat(),
        "warehouse_id": wh.id,
        "offset_account_id": offset.id,
        "partner_id": partner.id,
        "note": data.get("note") if "note" in data and data.get("note") is not None else entry.note,
        "lines": _stock_doc_raw_lines(prepared),
    }
    return inv.update_entry(db, entry, payload, internal=True)


def _entry_invoiced_qty(db: Session, entry: StockEntry) -> dict[int, int]:
    kind = PURCHASE if entry.purpose == "purchase_in" else SALES
    rows = db.execute(
        select(TradeInvoiceLine.source_line_id, func.coalesce(func.sum(TradeInvoiceLine.qty), 0))
        .join(TradeInvoice, TradeInvoice.id == TradeInvoiceLine.invoice_id)
        .where(
            TradeInvoice.kind == kind,
            TradeInvoice.ref_entry_id == entry.id,
            TradeInvoice.status == "submitted",
        )
        .group_by(TradeInvoiceLine.source_line_id)
    ).all()
    return {int(k or 0): int(v or 0) for k, v in rows}


def _entry_returned_qty(db: Session, entry: StockEntry) -> dict[int, int]:
    kind = PURCHASE if entry.purpose == "purchase_in" else SALES
    rows = db.execute(
        select(TradeReturnLine.source_line_id, func.coalesce(func.sum(TradeReturnLine.qty), 0))
        .join(TradeReturn, TradeReturn.id == TradeReturnLine.return_id)
        .where(
            TradeReturn.kind == kind,
            TradeReturn.ref_entry_id == entry.id,
            TradeReturn.status == "submitted",
        )
        .group_by(TradeReturnLine.source_line_id)
    ).all()
    return {int(k or 0): int(v or 0) for k, v in rows}


def submit_stock_doc(db: Session, entry: StockEntry, user: dict) -> StockEntry:
    if entry.purpose not in inv.TRADE_PURPOSES:
        raise TradeError("非购销库存单据")
    _require_period(db, entry.period, need_open=True)
    inv.submit_entry(db, entry, user)
    return entry


def cancel_stock_doc(db: Session, entry: StockEntry, user: dict) -> StockEntry:
    if entry.status != "submitted":
        raise TradeError("只有已提交的单据可以取消")
    _require_period(db, entry.period, need_open=True)
    if entry.purpose in ("purchase_in", "sales_out"):
        invoiced = _entry_invoiced_qty(db, entry)
        if any(v > 0 for v in invoiced.values()):
            raise TradeError("该单据已开票，请先取消或红冲对应发票/退货单后再取消")
        returned = _entry_returned_qty(db, entry)
        if any(v > 0 for v in returned.values()):
            raise TradeError("该单据已有退货，请先取消退货单")
    inv.cancel_entry(db, entry, user)
    return entry


def delete_stock_doc(db: Session, entry: StockEntry):
    if entry.status != "draft":
        raise TradeError("只有草稿状态的单据可以删除")
    inv.delete_draft(db, entry)


# ------------------------------------------------------------------ 发票
def _prepare_invoice_lines_from_entry(db: Session, kind: str, entry: StockEntry, raw_lines: list[dict]) -> list[dict]:
    if not raw_lines:
        raise TradeError("发票至少需要一行明细")
    if entry.purpose != PURPOSE_BY_KIND[kind]:
        raise TradeError("来源单据类型与发票类型不匹配")
    if entry.status != "submitted":
        raise TradeError("只能对已提交的入库单/发货单开票")
    prior = _entry_invoiced_qty(db, entry)
    used: dict[int, int] = {}
    out = []
    for idx, raw in enumerate(raw_lines, 1):
        item = _require_item(db, raw.get("item_id"), idx)
        qty = _parse_qty(raw, idx)
        src_id = int(raw.get("source_line_id") or 0)
        eline = next((l for l in entry.lines if l.id == src_id), None) if src_id else None
        if eline is None:
            cands = [l for l in entry.lines if l.item_id == item.id]
            lot_raw = (raw.get("lot_code") or "").strip()
            if lot_raw:
                cands = [l for l in cands if (l.lot_code or "") == lot_raw]
            eline = next(
                (l for l in cands if l.qty - prior.get(l.id, 0) - used.get(l.id, 0) >= qty),
                None,
            )
            if eline is None:
                raise TradeError(f"第 {idx} 行没有足够可开票数量（请选择来源行或减少数量）")
        if eline.item_id != item.id:
            raise TradeError(f"第 {idx} 行存货与来源入库/发货行不一致")
        already = prior.get(eline.id, 0) + used.get(eline.id, 0)
        remain = eline.qty - already
        if qty > remain:
            raise TradeError(f"第 {idx} 行开票数量 {_qty_text(qty)} 超过剩余可开票数量 {_qty_text(remain)}")
        used[eline.id] = used.get(eline.id, 0) + qty
        unit_price = _parse_price(raw, idx, default=eline.unit_price)
        tax_rate = _parse_tax_rate(raw, idx, default=eline.tax_rate)
        lot = (eline.lot_code or "").strip()
        if item.valuation_method not in inv.LOT_METHODS:
            lot = ""
        net = _line_net(unit_price, qty)
        tax = _line_tax(net, tax_rate)
        _check_line_amount(net + tax, idx)
        out.append({
            "line_no": idx,
            "item_id": item.id,
            "qty": qty,
            "unit_price": unit_price,
            "tax_rate": tax_rate,
            "amount": net,
            "tax_amount": tax,
            "cost_amount": 0,
            "lot_code": lot,
            "source_line_id": eline.id,
            "note": (raw.get("note") or "")[:200],
        })
    return out


def _prepare_combined_invoice_lines(db: Session, raw_lines: list[dict]) -> list[dict]:
    if not raw_lines:
        raise TradeError("发票至少需要一行明细")
    out = []
    for idx, raw in enumerate(raw_lines, 1):
        item = _require_item(db, raw.get("item_id"), idx)
        qty = _parse_qty(raw, idx)
        unit_price = _parse_price(raw, idx)
        tax_rate = _parse_tax_rate(raw, idx, default=item.tax_rate)
        lot = _parse_lot(item, raw, idx)
        net = _line_net(unit_price, qty)
        tax = _line_tax(net, tax_rate)
        _check_line_amount(net + tax, idx)
        out.append({
            "line_no": idx,
            "item_id": item.id,
            "qty": qty,
            "unit_price": unit_price,
            "tax_rate": tax_rate,
            "amount": net,
            "tax_amount": tax,
            "cost_amount": 0,
            "lot_code": lot,
            "source_line_id": 0,
            "note": (raw.get("note") or "")[:200],
        })
    return out


def _apply_invoice(db: Session, invoice: TradeInvoice, kind: str, data: dict, user: dict):
    if kind not in KINDS:
        raise TradeError("未知发票类型")
    vdate = _parse_date(data.get("vdate"))
    period = period_of(vdate)
    _require_period(db, period, need_open=True)

    ref_entry_id = data.get("ref_entry_id") if "ref_entry_id" in data else invoice.ref_entry_id
    entry = None
    if ref_entry_id:
        entry = db.get(StockEntry, int(ref_entry_id))
        if not entry:
            raise TradeError("关联入库单/发货单不存在")
        if entry.purpose != PURPOSE_BY_KIND[kind]:
            raise TradeError("关联单据类型与发票类型不匹配")
        partner = _require_partner(db, entry.partner_id, "supplier" if kind == PURCHASE else "customer")
        if data.get("partner_id") and int(data["partner_id"]) != partner.id:
            raise TradeError("发票往来单位必须与来源单据一致")
        warehouse_id = entry.to_warehouse_id if kind == PURCHASE else entry.from_warehouse_id
        prepared = _prepare_invoice_lines_from_entry(db, kind, entry, data.get("lines") or [])
        auto_entry = False
    else:
        partner = _require_partner(db, data.get("partner_id"), "supplier" if kind == PURCHASE else "customer")
        wh_id = data.get("warehouse_id") if "warehouse_id" in data else invoice.warehouse_id
        wh = _require_warehouse(db, wh_id)
        warehouse_id = wh.id
        prepared = _prepare_combined_invoice_lines(db, data.get("lines") or [])
        auto_entry = True

    invoice.kind = kind
    invoice.partner_id = partner.id
    invoice.vdate = vdate
    invoice.period = period
    invoice.ref_entry_id = entry.id if entry else None
    invoice.warehouse_id = warehouse_id
    invoice.auto_entry = auto_entry
    invoice.note = (data.get("note") or "")[:200]
    if not invoice.maker:
        invoice.maker = (user or {}).get("username", "")
    invoice.lines.clear()
    db.flush()
    for l in prepared:
        invoice.lines.append(TradeInvoiceLine(**l))
    db.flush()


def create_invoice(db: Session, kind: str, data: dict, user: dict) -> TradeInvoice:
    invoice = TradeInvoice(kind=kind, doc_no="", status="draft", maker=(user or {}).get("username", ""))
    _apply_invoice(db, invoice, kind, data, user)
    invoice.doc_no = _gen_doc_no(db, TradeInvoice, PREFIX["invoice"][kind], invoice.period)
    db.add(invoice)
    db.flush()
    return invoice


def update_invoice(db: Session, invoice: TradeInvoice, data: dict, user: dict) -> TradeInvoice:
    if invoice.status != "draft":
        raise TradeError("只有草稿状态的发票可以修改")
    _apply_invoice(db, invoice, invoice.kind, data, user)
    return invoice


def delete_invoice(db: Session, invoice: TradeInvoice):
    if invoice.status != "draft":
        raise TradeError("只有草稿状态的发票可以删除")
    db.delete(invoice)
    db.flush()


def invoice_from_entry(db: Session, entry: StockEntry, user: dict, data: dict | None = None) -> TradeInvoice:
    """入库单 / 发货单下推生成草稿发票（带出未开票数量）。"""
    data = data or {}
    if entry.purpose not in ("purchase_in", "sales_out"):
        raise TradeError("该单据不能下推发票")
    if entry.status != "submitted":
        raise TradeError("只有已提交的入库单/发货单可以下推发票")
    kind = PURCHASE if entry.purpose == "purchase_in" else SALES
    prior = _entry_invoiced_qty(db, entry)
    raw_lines = []
    for l in entry.lines:
        remain = l.qty - prior.get(l.id, 0)
        if remain <= 0:
            continue
        raw_lines.append({
            "item_id": l.item_id,
            "qty": inv.from_qty_milli(remain),
            "unit_price": from_cents(l.unit_price),
            "tax_rate": l.tax_rate,
            "lot_code": l.lot_code or "",
            "source_line_id": l.id,
            "note": l.note,
        })
    if not raw_lines:
        raise TradeError("该单据已全部开票，没有可下推的数量")
    return create_invoice(
        db,
        kind,
        {
            "vdate": data.get("vdate") or entry.vdate.isoformat(),
            "ref_entry_id": entry.id,
            "partner_id": entry.partner_id,
            "note": data.get("note") or f"由 {entry.doc_no} 下推",
            "lines": raw_lines,
        },
        user,
    )


def _validate_invoice_quantities(db: Session, invoice: TradeInvoice, entry: StockEntry):
    prior = _entry_invoiced_qty(db, entry)
    used: dict[int, int] = {}
    line_map = {l.id: l for l in entry.lines}
    for idx, il in enumerate(invoice.lines, 1):
        el = line_map.get(il.source_line_id)
        if not el:
            raise TradeError(f"第 {idx} 行未关联到有效的来源单据行，请重新下推发票或选择来源行")
        if el.item_id != il.item_id:
            raise TradeError(f"第 {idx} 行存货与来源行不一致")
        already = prior.get(el.id, 0) + used.get(el.id, 0)
        if il.qty + already > el.qty:
            raise TradeError(f"第 {idx} 行开票数量超过剩余可开票数量（剩余 {_qty_text(el.qty - already)}）")
        used[el.id] = used.get(el.id, 0) + il.qty


def _invoice_submit_purchase(db: Session, invoice: TradeInvoice, entry: StockEntry, partner: Partner, user: dict):
    taxpayer = _taxpayer_type(db, invoice.vdate)
    prior_qty = _entry_invoiced_qty(db, entry)
    prior_cost_rows = db.execute(
        select(TradeInvoiceLine.source_line_id, func.coalesce(func.sum(TradeInvoiceLine.cost_amount), 0))
        .join(TradeInvoice, TradeInvoice.id == TradeInvoiceLine.invoice_id)
        .where(
            TradeInvoice.kind == PURCHASE,
            TradeInvoice.ref_entry_id == entry.id,
            TradeInvoice.status == "submitted",
        )
        .group_by(TradeInvoiceLine.source_line_id)
    ).all()
    prior_cost = {int(k or 0): int(v or 0) for k, v in prior_cost_rows}
    line_map = {l.id: l for l in entry.lines}
    rem_qty_map = {el.id: el.qty - prior_qty.get(el.id, 0) for el in entry.lines}
    rem_cost_map = {el.id: int(el.amount or 0) - prior_cost.get(el.id, 0) for el in entry.lines}
    used_cost: dict[int, int] = {}

    prov_total = 0
    tax_by_rate: dict[int, int] = defaultdict(int)
    net_total = 0
    tax_total = 0
    gross_total = 0
    for il in invoice.lines:
        el = line_map[il.source_line_id]
        el_total = int(el.amount or 0)
        # 逐行按剩余暂估成本计算，最后一行取尽余额，避免分次开票的舍入尾差
        if il.qty >= rem_qty_map[el.id]:
            cost = rem_cost_map[el.id]
        else:
            cost = min(rem_cost_map[el.id], _round_div(el_total * il.qty, el.qty))
        cost = max(0, int(cost))
        il.cost_amount = cost
        rem_qty_map[el.id] -= il.qty
        rem_cost_map[el.id] -= cost
        used_cost[el.id] = used_cost.get(el.id, 0) + cost
        prov_total += cost

        net_total += il.amount
        gross_total += il.amount + il.tax_amount
        if taxpayer == "general":
            tax_total += il.tax_amount
            if il.tax_amount > 0:
                tax_by_rate[il.tax_rate] += il.tax_amount

    # 发票价税合计与暂估入库成本的差额，计入「材料成本差异」而不是直接改存货科目，
    # 保证存货明细账（库存流水）与总账存货科目始终可勾稽。
    price_diff = (net_total - prov_total) if taxpayer == "general" else (gross_total - prov_total)
    lines: list[dict] = []
    ap = _acc_by_code(db, "2202", "应付账款")
    summary = f"采购发票 {invoice.doc_no} {partner.name}"
    _add_signed(lines, ap.id, prov_total, positive_debit=True,
                summary=f"冲回暂估应付 {partner.name}", aux_type="supplier", aux_name=partner.name)
    if price_diff:
        variance = _acc_by_code(db, "1404", "材料成本差异")
        _add_signed(lines, variance.id, price_diff, positive_debit=True, summary=f"{summary} 采购价差调整")
    if taxpayer == "general":
        input_acc = _acc_by_code(db, "2221.01.01", "进项税额")
        for rate, amt in sorted(tax_by_rate.items()):
            if amt:
                lines.append(_vline(input_acc.id, debit=amt, summary=f"{summary} 进项税额",
                                    tax_rate=rate))
    _add_signed(lines, ap.id, gross_total, positive_debit=False,
                summary=summary, aux_type="supplier", aux_name=partner.name)

    v = _create_trade_voucher(
        db,
        period=invoice.period,
        vdate=invoice.vdate,
        note=f"采购发票 {invoice.doc_no} {partner.name}",
        source_doc_type="purchase_invoice",
        source_doc_id=invoice.id,
        lines=lines,
        user=user,
    )
    invoice.voucher_id = v.id if v else None


def _invoice_submit_sales(db: Session, invoice: TradeInvoice, entry: StockEntry, partner: Partner, user: dict):
    taxpayer = _taxpayer_type(db, invoice.vdate)
    gross_total = 0
    net_by_income: dict[int, int] = defaultdict(int)
    tax_by_rate: dict[int, int] = defaultdict(int)
    for il in invoice.lines:
        item = db.get(Item, il.item_id)
        gross_total += il.amount + il.tax_amount
        inc_acc = _item_income_account(db, item)
        net_by_income[inc_acc.id] += il.amount
        if il.tax_amount > 0:
            tax_by_rate[il.tax_rate] += il.tax_amount

    lines: list[dict] = []
    ar = _acc_by_code(db, "1122", "应收账款")
    summary = f"销售发票 {invoice.doc_no} {partner.name}"
    _add_signed(lines, ar.id, gross_total, positive_debit=True,
                summary=summary, aux_type="customer", aux_name=partner.name)
    for acc_id, amt in net_by_income.items():
        if amt:
            lines.append(_vline(acc_id, credit=amt, summary=f"{summary} 销售收入"))
    if tax_by_rate:
        if taxpayer == "general":
            tax_acc = _acc_by_code(db, "2221.01.02", "销项税额")
            label = "销项税额"
        else:
            tax_acc = _acc_by_code(db, "2221.18", "简易计税")
            label = "简易计税"
        for rate, amt in sorted(tax_by_rate.items()):
            if amt:
                lines.append(_vline(tax_acc.id, credit=amt, summary=f"{summary} {label}", tax_rate=rate))

    v = _create_trade_voucher(
        db,
        period=invoice.period,
        vdate=invoice.vdate,
        note=f"销售发票 {invoice.doc_no} {partner.name}",
        source_doc_type="sales_invoice",
        source_doc_id=invoice.id,
        lines=lines,
        user=user,
    )
    invoice.voucher_id = v.id if v else None


def submit_invoice(db: Session, invoice: TradeInvoice, user: dict) -> TradeInvoice:
    db.flush()
    if invoice.status != "draft":
        raise TradeError("只有草稿状态的发票可以提交")
    _require_period(db, invoice.period, need_open=True)
    if not invoice.lines:
        raise TradeError("发票没有明细行，不能提交")
    kind = invoice.kind
    if kind not in KINDS:
        raise TradeError("未知发票类型")

    # 合并模式：先自动生成并提交入库单 / 发货单
    if not invoice.ref_entry_id:
        if not invoice.warehouse_id:
            raise TradeError("合并开票模式需要选择仓库")
        purpose = PURPOSE_BY_KIND[kind]
        raw_lines = [
            {
                "item_id": l.item_id,
                "qty": inv.from_qty_milli(l.qty),
                "unit_price": from_cents(l.unit_price),
                "tax_rate": l.tax_rate,
                "lot_code": l.lot_code or "",
                "note": l.note,
            }
            for l in invoice.lines
        ]
        entry = create_stock_doc(
            db,
            purpose,
            {
                "vdate": invoice.vdate.isoformat(),
                "warehouse_id": invoice.warehouse_id,
                "partner_id": invoice.partner_id,
                "note": f"发票 {invoice.doc_no} 自动生成",
                "lines": raw_lines,
            },
            user,
        )
        inv.submit_entry(db, entry, user)
        invoice.ref_entry_id = entry.id
        invoice.auto_entry = True
        db.flush()
        for il, el in zip(invoice.lines, entry.lines):
            il.source_line_id = el.id
            if el.lot_code:
                il.lot_code = el.lot_code
        db.flush()

    entry = db.get(StockEntry, invoice.ref_entry_id)
    if not entry or entry.purpose != PURPOSE_BY_KIND[kind]:
        raise TradeError("关联入库单/发货单不存在或类型不匹配")
    if entry.status != "submitted":
        raise TradeError("关联入库单/发货单尚未提交")
    partner = _require_partner(db, invoice.partner_id, "supplier" if kind == PURCHASE else "customer")
    if entry.partner_id != partner.id:
        raise TradeError("发票往来单位与来源单据不一致")
    _validate_invoice_quantities(db, invoice, entry)

    if kind == PURCHASE:
        _invoice_submit_purchase(db, invoice, entry, partner, user)
    else:
        _invoice_submit_sales(db, invoice, entry, partner, user)

    invoice.status = "submitted"
    invoice.submitted_at = datetime.now()
    db.flush()
    return invoice


def cancel_invoice(db: Session, invoice: TradeInvoice, user: dict) -> TradeInvoice:
    if invoice.status != "submitted":
        raise TradeError("只有已提交的发票可以取消")
    _require_period(db, invoice.period, need_open=True)
    own_v = db.get(Voucher, invoice.voucher_id) if invoice.voucher_id else None
    if own_v and own_v.status in ("audited", "posted"):
        raise TradeError(f"发票凭证 {own_v.word}-{own_v.seq:04d} 已审核/已记账，请先反审核后再取消发票")
    pay_used = db.scalar(
        select(func.count()).select_from(TradePayment).where(
            TradePayment.invoice_id == invoice.id,
            TradePayment.kind == invoice.kind,
            TradePayment.status == "submitted",
        )
    ) or 0
    if pay_used:
        raise TradeError("该发票已有收付款记录，请先取消收付款单后再取消发票")
    red_used = db.scalar(
        select(func.count()).select_from(TradeRedInvoice).where(
            TradeRedInvoice.original_invoice_id == invoice.id,
            TradeRedInvoice.status == "submitted",
        )
    ) or 0
    if red_used:
        raise TradeError("该发票已有红字发票，请先取消红字发票后再取消发票")

    entry = db.get(StockEntry, invoice.ref_entry_id) if invoice.ref_entry_id else None
    if invoice.auto_entry and entry and entry.status == "submitted":
        # 自动生成的库存单：检查是否有退货引用
        kind = invoice.kind
        ret_used = db.scalar(
            select(func.count()).select_from(TradeReturn).where(
                TradeReturn.kind == kind,
                TradeReturn.ref_entry_id == entry.id,
                TradeReturn.status == "submitted",
            )
        ) or 0
        if ret_used:
            raise TradeError("该发票对应的退货单仍有效，请先取消退货单")
        ev = db.get(Voucher, entry.voucher_id) if entry.voucher_id else None
        if ev and ev.status in ("audited", "posted"):
            raise TradeError(f"库存凭证 {ev.word}-{ev.seq:04d} 已审核/已记账，请先反审核后再取消发票")
        _void_voucher_if_draft(db, own_v, "发票凭证")
        inv.cancel_entry(db, entry, user)
    else:
        _void_voucher_if_draft(db, own_v, "发票凭证")

    invoice.status = "cancelled"
    invoice.cancelled_at = datetime.now()
    db.flush()
    return invoice


# ------------------------------------------------------------------ 收付款
def _invoice_total(invoice: TradeInvoice) -> int:
    return sum(l.amount + l.tax_amount for l in invoice.lines)


def _invoice_paid(db: Session, invoice: TradeInvoice) -> int:
    total = db.scalar(
        select(func.coalesce(func.sum(TradePayment.amount), 0)).where(
            TradePayment.invoice_id == invoice.id,
            TradePayment.kind == invoice.kind,
            TradePayment.status == "submitted",
        )
    )
    return int(total or 0)


def _unpaid(db: Session, invoice: TradeInvoice) -> int:
    return max(0, _invoice_total(invoice) - _invoice_paid(db, invoice))


# ------------------------------------------------------------------ 往来核销统一（P5）
def _find_voucher_line(db: Session, voucher_id, account_code: str, partner_name: str, side: str):
    """在指定凭证中查找往来科目且方向匹配的分录行，返回 (line, amount_cents)。"""
    rows = db.scalars(
        select(VoucherLine)
        .join(Account, Account.id == VoucherLine.account_id)
        .where(VoucherLine.voucher_id == voucher_id, Account.code == account_code)
        .order_by(VoucherLine.line_no)
    ).all()
    for l in rows:
        if partner_name is not None and (l.aux_name or "") != partner_name:
            continue
        if side == "debit" and int(l.debit or 0) > 0:
            return l, int(l.debit)
        if side == "credit" and int(l.credit or 0) > 0:
            return l, int(l.credit)
    return None, 0


def _settle_invoice_voucher(db: Session, *, kind: str, invoice_voucher_id, pay_voucher_id, amount: int,
                            settle_date, partner: Partner, note: str) -> Settle | None:
    """把收付款/红字发票凭证的往来行与原发票挂账行自动核销（生成非 FIFO 的往来核销单）。

    已通过手工/FIFO 核销的部分不重复核销；超额部分不生成核销单（形成预收/预付余额）。
    """
    if not invoice_voucher_id or not pay_voucher_id or amount <= 0:
        return None
    if kind == PURCHASE:
        account_code = "2202"
        open_line, open_amt = _find_voucher_line(db, invoice_voucher_id, account_code, partner.name, "credit")
        pay_line, _ = _find_voucher_line(db, pay_voucher_id, account_code, partner.name, "debit")
    else:
        account_code = "1122"
        open_line, open_amt = _find_voucher_line(db, invoice_voucher_id, account_code, partner.name, "debit")
        pay_line, _ = _find_voucher_line(db, pay_voucher_id, account_code, partner.name, "credit")
    if not open_line or not pay_line:
        return None
    already = int(
        db.scalar(select(func.coalesce(func.sum(Settle.amount), 0)).where(Settle.open_line_id == open_line.id)) or 0
    )
    avail = max(open_amt - already, 0)
    amt = min(int(amount), avail)
    if amt <= 0:
        return None
    s = Settle(
        partner_id=partner.id,
        account_code=account_code,
        open_line_id=open_line.id,
        pay_line_id=pay_line.id,
        amount=amt,
        settle_date=settle_date,
        is_auto=False,
        note=note[:120],
    )
    db.add(s)
    db.flush()
    return s


def _delete_pay_settles(db: Session, voucher_id) -> int:
    if not voucher_id:
        return 0
    line_ids = list(
        db.scalars(
            select(VoucherLine.id)
            .join(Account, Account.id == VoucherLine.account_id)
            .where(VoucherLine.voucher_id == voucher_id, Account.code.in_(("1122", "2202")))
        ).all()
    )
    if not line_ids:
        return 0
    count = 0
    for s in db.scalars(select(Settle).where(Settle.pay_line_id.in_(line_ids))).all():
        db.delete(s)
        count += 1
    db.flush()
    return count


def _apply_payment(db: Session, payment: TradePayment, kind: str, data: dict, user: dict):
    if kind not in KINDS:
        raise TradeError("未知收付款类型")
    vdate = _parse_date(data.get("vdate"))
    period = period_of(vdate)
    _require_period(db, period, need_open=True)
    invoice_id = data.get("invoice_id") if "invoice_id" in data else payment.invoice_id
    invoice = None
    if invoice_id:
        invoice = db.get(TradeInvoice, int(invoice_id))
        if not invoice:
            raise TradeError("关联发票不存在")
        if invoice.kind != kind:
            raise TradeError("收付款类型与发票类型不匹配")
        if invoice.status != "submitted":
            raise TradeError("只能对已提交的发票核销收付款")
        partner = _require_partner(db, invoice.partner_id, "supplier" if kind == PURCHASE else "customer")
        if data.get("partner_id") and int(data["partner_id"]) != partner.id:
            raise TradeError("收付款单位必须与发票一致")
    else:
        partner = _require_partner(db, data.get("partner_id"), "supplier" if kind == PURCHASE else "customer")
    account = _leaf_account(db, data.get("account_id"), "结算科目")
    if account.cat != "asset" or account.direction != "dr":
        raise TradeError(f"结算科目「{account.code} {account.name}」必须是资产类科目（银行存款/库存现金等）")
    amount = to_cents(data.get("amount"))
    if amount <= 0:
        raise TradeError("金额必须大于 0")
    if invoice is not None:
        unpaid = _unpaid(db, invoice)
        if amount > unpaid:
            raise TradeError(f"本次金额 {from_cents(amount):,.2f} 超过发票未结金额 {from_cents(unpaid):,.2f}")

    payment.kind = kind
    payment.partner_id = partner.id
    payment.invoice_id = invoice.id if invoice else None
    payment.account_id = account.id
    payment.amount = amount
    payment.vdate = vdate
    payment.period = period
    payment.note = (data.get("note") or "")[:200]
    if not payment.maker:
        payment.maker = (user or {}).get("username", "")
    db.flush()


def create_payment(db: Session, kind: str, data: dict, user: dict) -> TradePayment:
    payment = TradePayment(kind=kind, doc_no="", status="draft", maker=(user or {}).get("username", ""))
    _apply_payment(db, payment, kind, data, user)
    payment.doc_no = _gen_doc_no(db, TradePayment, PREFIX["payment"][kind], payment.period)
    db.add(payment)
    db.flush()
    return payment


def update_payment(db: Session, payment: TradePayment, data: dict, user: dict) -> TradePayment:
    if payment.status != "draft":
        raise TradeError("只有草稿状态的收付款单可以修改")
    _apply_payment(db, payment, payment.kind, data, user)
    return payment


def delete_payment(db: Session, payment: TradePayment):
    if payment.status != "draft":
        raise TradeError("只有草稿状态的收付款单可以删除")
    db.delete(payment)
    db.flush()


def submit_payment(db: Session, payment: TradePayment, user: dict) -> TradePayment:
    if payment.status != "draft":
        raise TradeError("只有草稿状态的收付款单可以提交")
    _require_period(db, payment.period, need_open=True)
    kind = payment.kind
    partner = _require_partner(db, payment.partner_id, "supplier" if kind == PURCHASE else "customer")
    account = _leaf_account(db, payment.account_id, "结算科目")
    if account.cat != "asset" or account.direction != "dr":
        raise TradeError("结算科目必须是资产类科目")
    if payment.amount <= 0:
        raise TradeError("金额必须大于 0")
    if payment.invoice_id:
        invoice = db.get(TradeInvoice, payment.invoice_id)
        if not invoice or invoice.status != "submitted" or invoice.kind != kind:
            raise TradeError("关联发票无效或已取消")
        unpaid = _unpaid(db, invoice)
        if payment.amount > unpaid:
            raise TradeError(f"本次金额 {from_cents(payment.amount):,.2f} 超过发票未结金额 {from_cents(unpaid):,.2f}")
    lines: list[dict] = []
    if kind == PURCHASE:
        ap = _acc_by_code(db, "2202", "应付账款")
        lines.append(_vline(ap.id, debit=payment.amount,
                            summary=f"支付货款 {partner.name} {payment.doc_no}",
                            aux_type="supplier", aux_name=partner.name))
        lines.append(_vline(account.id, credit=payment.amount, summary=f"付款 {payment.doc_no}"))
    else:
        ar = _acc_by_code(db, "1122", "应收账款")
        lines.append(_vline(account.id, debit=payment.amount, summary=f"收到货款 {payment.doc_no}"))
        lines.append(_vline(ar.id, credit=payment.amount,
                            summary=f"收到货款 {partner.name} {payment.doc_no}",
                            aux_type="customer", aux_name=partner.name))
    v = _create_trade_voucher(
        db,
        period=payment.period,
        vdate=payment.vdate,
        note=f"{'付款单' if kind == PURCHASE else '收款单'} {payment.doc_no} {partner.name}",
        source_doc_type=PAYMENT_SOURCE_DOC[kind],
        source_doc_id=payment.id,
        lines=lines,
        user=user,
    )
    payment.voucher_id = v.id if v else None
    payment.status = "submitted"
    payment.submitted_at = datetime.now()
    db.flush()
    if payment.invoice_id and payment.voucher_id:
        invoice = db.get(TradeInvoice, payment.invoice_id)
        if invoice and invoice.voucher_id:
            _settle_invoice_voucher(
                db,
                kind=kind,
                invoice_voucher_id=invoice.voucher_id,
                pay_voucher_id=payment.voucher_id,
                amount=payment.amount,
                settle_date=payment.vdate,
                partner=partner,
                note=f"收付款单 {payment.doc_no}",
            )
    return payment


def cancel_payment(db: Session, payment: TradePayment, user: dict) -> TradePayment:
    if payment.status != "submitted":
        raise TradeError("只有已提交的收付款单可以取消")
    _require_period(db, payment.period, need_open=True)
    v = db.get(Voucher, payment.voucher_id) if payment.voucher_id else None
    _void_voucher_if_draft(db, v, "收付款凭证")
    _delete_pay_settles(db, payment.voucher_id)
    payment.status = "cancelled"
    payment.cancelled_at = datetime.now()
    db.flush()
    return payment


# ------------------------------------------------------------------ 退货
def _submitted_return_qty(db: Session, kind: str, entry_id: int) -> dict[int, int]:
    rows = db.execute(
        select(TradeReturnLine.source_line_id, func.coalesce(func.sum(TradeReturnLine.qty), 0))
        .join(TradeReturn, TradeReturn.id == TradeReturnLine.return_id)
        .where(
            TradeReturn.kind == kind,
            TradeReturn.ref_entry_id == entry_id,
            TradeReturn.status == "submitted",
        )
        .group_by(TradeReturnLine.source_line_id)
    ).all()
    return {int(k or 0): int(v or 0) for k, v in rows}


def _submitted_return_cost(db: Session, kind: str, entry_id: int) -> dict[int, int]:
    rows = db.execute(
        select(TradeReturnLine.source_line_id, func.coalesce(func.sum(TradeReturnLine.cost_amount), 0))
        .join(TradeReturn, TradeReturn.id == TradeReturnLine.return_id)
        .where(
            TradeReturn.kind == kind,
            TradeReturn.ref_entry_id == entry_id,
            TradeReturn.status == "submitted",
        )
        .group_by(TradeReturnLine.source_line_id)
    ).all()
    return {int(k or 0): int(v or 0) for k, v in rows}


def _ledger_line_costs(db: Session, entry_id: int) -> dict[int, int]:
    """某库存单各行在库存流水中的成本（正数，分）。"""
    rows = db.scalars(
        select(StockLedgerEntry).where(
            StockLedgerEntry.stock_entry_id == entry_id,
            StockLedgerEntry.is_reversal.is_(False),
        )
    ).all()
    out: dict[int, int] = defaultdict(int)
    for r in rows:
        if r.direction == "in":
            out[int(r.line_id or 0)] += int(r.amount or 0)
        else:
            out[int(r.line_id or 0)] += -int(r.amount or 0)
    return out


def _apply_return(db: Session, ret: TradeReturn, kind: str, data: dict, user: dict):
    if kind not in KINDS:
        raise TradeError("未知退货类型")
    vdate = _parse_date(data.get("vdate"))
    period = period_of(vdate)
    _require_period(db, period, need_open=True)
    ref_entry_id = data.get("ref_entry_id")
    if not ref_entry_id:
        raise TradeError("请选择原入库单/发货单")
    entry = db.get(StockEntry, int(ref_entry_id))
    expected = PURPOSE_BY_KIND[kind]
    if not entry or entry.purpose != expected:
        raise TradeError("原单据不存在或类型不匹配")
    if entry.status != "submitted":
        raise TradeError("只能对已提交的入库单/发货单办理退货")
    partner = _require_partner(db, entry.partner_id, "supplier" if kind == PURCHASE else "customer")
    raw_lines = data.get("lines") or []
    if not raw_lines:
        raise TradeError("退货单至少需要一行明细")
    invoiced = _entry_invoiced_qty(db, entry)
    returned = _submitted_return_qty(db, kind, entry.id)
    line_map = {l.id: l for l in entry.lines}
    used_qty: dict[int, int] = {}
    prepared = []
    for idx, raw in enumerate(raw_lines, 1):
        src_id = int(raw.get("source_line_id") or 0)
        el = line_map.get(src_id)
        if not el:
            raise TradeError(f"第 {idx} 行请选择原单据明细行")
        qty = _parse_qty(raw, idx)
        used = used_qty.get(el.id, 0) + returned.get(el.id, 0)
        if qty + used > el.qty:
            raise TradeError(f"第 {idx} 行退货数量超过原单数量（剩余可退 {_qty_text(el.qty - used)}）")
        if qty + used > invoiced.get(el.id, 0):
            raise TradeError(
                f"第 {idx} 行退货数量超过已开票数量（已开票 {_qty_text(invoiced.get(el.id, 0))}，"
                f"已退 {_qty_text(returned.get(el.id, 0))}），请先确认发票"
            )
        used_qty[el.id] = used_qty.get(el.id, 0) + qty
        item = _require_item(db, el.item_id, idx)
        lot = (el.lot_code or "").strip()
        if item.valuation_method not in inv.LOT_METHODS:
            lot = ""
        unit_price = int(el.unit_price or 0)
        tax_rate = int(el.tax_rate or 0)
        net = _line_net(unit_price, qty)
        tax = _line_tax(net, tax_rate)
        prepared.append({
            "line_no": idx,
            "item_id": el.item_id,
            "qty": qty,
            "unit_price": unit_price,
            "tax_rate": tax_rate,
            "amount": net,
            "tax_amount": tax,
            "cost_amount": 0,
            "lot_code": lot,
            "source_line_id": el.id,
            "note": (raw.get("note") or "")[:200],
        })
    ret.kind = kind
    ret.partner_id = partner.id
    ret.ref_entry_id = entry.id
    ret.vdate = vdate
    ret.period = period
    ret.note = (data.get("note") or "")[:200]
    if not ret.maker:
        ret.maker = (user or {}).get("username", "")
    ret.lines.clear()
    db.flush()
    for l in prepared:
        ret.lines.append(TradeReturnLine(**l))
    db.flush()


def create_return(db: Session, kind: str, data: dict, user: dict) -> TradeReturn:
    ret = TradeReturn(kind=kind, doc_no="", status="draft", maker=(user or {}).get("username", ""))
    _apply_return(db, ret, kind, data, user)
    ret.doc_no = _gen_doc_no(db, TradeReturn, PREFIX["return"][kind], ret.period)
    db.add(ret)
    db.flush()
    return ret


def update_return(db: Session, ret: TradeReturn, data: dict, user: dict) -> TradeReturn:
    if ret.status != "draft":
        raise TradeError("只有草稿状态的退货单可以修改")
    _apply_return(db, ret, ret.kind, data, user)
    return ret


def delete_return(db: Session, ret: TradeReturn):
    if ret.status != "draft":
        raise TradeError("只有草稿状态的退货单可以删除")
    db.delete(ret)
    db.flush()


def return_from_entry(db: Session, entry: StockEntry, user: dict, data: dict | None = None) -> TradeReturn:
    """入库单/发货单下推草稿退货单（带出未退且已开票数量）。"""
    data = data or {}
    if entry.purpose not in ("purchase_in", "sales_out"):
        raise TradeError("该单据不能下推退货单")
    if entry.status != "submitted":
        raise TradeError("只有已提交的单据可以下推退货单")
    kind = PURCHASE if entry.purpose == "purchase_in" else SALES
    invoiced = _entry_invoiced_qty(db, entry)
    returned = _submitted_return_qty(db, kind, entry.id)
    raw_lines = []
    for l in entry.lines:
        cap = min(l.qty, invoiced.get(l.id, 0)) - returned.get(l.id, 0)
        if cap <= 0:
            continue
        raw_lines.append({"source_line_id": l.id, "qty": inv.from_qty_milli(cap), "note": l.note})
    if not raw_lines:
        raise TradeError("没有可退货的数量（需已开票且未退完）")
    return create_return(
        db,
        kind,
        {
            "vdate": data.get("vdate") or entry.vdate.isoformat(),
            "ref_entry_id": entry.id,
            "note": data.get("note") or f"由 {entry.doc_no} 下推",
            "lines": raw_lines,
        },
        user,
    )


def _return_submit_purchase(db: Session, ret: TradeReturn, entry: StockEntry, partner: Partner, user: dict):
    taxpayer = _taxpayer_type(db, ret.vdate)
    raw_lines = [
        {
            "item_id": l.item_id,
            "qty": inv.from_qty_milli(l.qty),
            "lot_code": l.lot_code or "",
            "unit_price": from_cents(l.unit_price),
            "tax_rate": l.tax_rate,
            "note": l.note,
        }
        for l in ret.lines
    ]
    rentry = create_stock_doc(
        db,
        "purchase_return",
        {
            "vdate": ret.vdate.isoformat(),
            "warehouse_id": entry.to_warehouse_id,
            "partner_id": partner.id,
            "note": f"采购退货 {ret.doc_no}",
            "lines": raw_lines,
        },
        user,
    )
    inv.submit_entry(db, rentry, user)
    ret.stock_entry_id = rentry.id
    db.flush()
    if len(rentry.lines) != len(ret.lines):
        raise TradeError("退货单明细与库存单行数不一致")
    costs = _ledger_line_costs(db, rentry.id)
    for rl, el in zip(ret.lines, rentry.lines):
        rl.cost_amount = int(costs.get(el.id, 0))
    db.flush()

    total_cost = sum(int(rl.cost_amount) for rl in ret.lines)
    total_net = sum(int(rl.amount) for rl in ret.lines)
    lines: list[dict] = []
    ap = _acc_by_code(db, "2202", "应付账款")
    if taxpayer == "general":
        by_rate: dict[int, int] = defaultdict(int)
        total_tax = 0
        for rl in ret.lines:
            if rl.tax_amount > 0:
                by_rate[rl.tax_rate] += rl.tax_amount
                total_tax += rl.tax_amount
        gross = total_net + total_tax
        _add_signed(lines, ap.id, gross - total_cost, positive_debit=True,
                    summary=f"采购退货冲减应付 {partner.name} {ret.doc_no}",
                    aux_type="supplier", aux_name=partner.name)
        # 进项税额转出（贷方）
        transfer_acc = _acc_by_code(db, "2221.01.03", "进项税额转出")
        for rate, amt in sorted(by_rate.items()):
            if amt:
                lines.append(_vline(transfer_acc.id, credit=amt,
                                    summary=f"采购退货进项税额转出 {ret.doc_no}", tax_rate=rate))
        # 退货价 P 与账面出库成本 C 的差额计入「材料成本差异」，不直接改存货科目以保持可勾稽
        variance = _acc_by_code(db, "1404", "材料成本差异")
        _add_signed(lines, variance.id, total_net - total_cost, positive_debit=False,
                    summary=f"采购退货价差调整 {ret.doc_no}")
    else:
        gross = sum(int(rl.amount) + int(rl.tax_amount) for rl in ret.lines)
        _add_signed(lines, ap.id, gross - total_cost, positive_debit=True,
                    summary=f"采购退货冲减应付 {partner.name} {ret.doc_no}",
                    aux_type="supplier", aux_name=partner.name)
        variance = _acc_by_code(db, "1404", "材料成本差异")
        _add_signed(lines, variance.id, gross - total_cost, positive_debit=False,
                    summary=f"采购退货价差调整 {ret.doc_no}")

    v = _create_trade_voucher(
        db,
        period=ret.period,
        vdate=ret.vdate,
        note=f"采购退货 {ret.doc_no} {partner.name}",
        source_doc_type="purchase_return",
        source_doc_id=ret.id,
        lines=lines,
        user=user,
    )
    ret.voucher_id = v.id if v else None


def _return_submit_sales(db: Session, ret: TradeReturn, entry: StockEntry, partner: Partner, user: dict):
    taxpayer = _taxpayer_type(db, ret.vdate)
    orig_costs = _ledger_line_costs(db, entry.id)
    prior_qty = _submitted_return_qty(db, SALES, entry.id)
    prior_cost = _submitted_return_cost(db, SALES, entry.id)
    line_map = {l.id: l for l in entry.lines}
    used_qty: dict[int, int] = {}
    used_cost: dict[int, int] = {}
    for rl in ret.lines:
        el = line_map[rl.source_line_id]
        el_total_cost = int(orig_costs.get(el.id, 0))
        rem_qty = el.qty - prior_qty.get(el.id, 0) - used_qty.get(el.id, 0)
        rem_cost = el_total_cost - prior_cost.get(el.id, 0) - used_cost.get(el.id, 0)
        if rl.qty >= rem_qty:
            cost = rem_cost
        else:
            cost = min(rem_cost, _round_div(el_total_cost * rl.qty, el.qty))
        if cost <= 0:
            raise TradeError(f"第 {rl.line_no} 行退货成本为 0，无法回库（请检查原发货成本）")
        rl.cost_amount = int(cost)
        used_qty[el.id] = used_qty.get(el.id, 0) + rl.qty
        used_cost[el.id] = used_cost.get(el.id, 0) + cost
    db.flush()

    raw_lines = [
        {
            "item_id": l.item_id,
            "qty": inv.from_qty_milli(l.qty),
            "amount": from_cents(l.cost_amount),
            "lot_code": l.lot_code or "",
            "unit_price": from_cents(l.unit_price),
            "tax_rate": l.tax_rate,
            "note": l.note,
        }
        for l in ret.lines
    ]
    rentry = create_stock_doc(
        db,
        "sales_return",
        {
            "vdate": ret.vdate.isoformat(),
            "warehouse_id": entry.from_warehouse_id,
            "partner_id": partner.id,
            "note": f"销售退货 {ret.doc_no}",
            "lines": raw_lines,
        },
        user,
    )
    inv.submit_entry(db, rentry, user)
    ret.stock_entry_id = rentry.id
    db.flush()

    total_net = sum(int(l.amount) for l in ret.lines)
    total_tax = sum(int(l.tax_amount) for l in ret.lines)
    gross = total_net + total_tax
    lines: list[dict] = []
    ar = _acc_by_code(db, "1122", "应收账款")
    summary = f"销售退货 {ret.doc_no} {partner.name}"
    _add_signed(lines, ar.id, gross, positive_debit=False, summary=f"销售退货冲减应收 {partner.name} {ret.doc_no}",
                aux_type="customer", aux_name=partner.name)
    net_by_income: dict[int, int] = defaultdict(int)
    tax_by_rate: dict[int, int] = defaultdict(int)
    for rl in ret.lines:
        item = db.get(Item, rl.item_id)
        acc = _item_income_account(db, item)
        net_by_income[acc.id] += int(rl.amount)
        if rl.tax_amount > 0:
            tax_by_rate[rl.tax_rate] += int(rl.tax_amount)
    for acc_id, amt in net_by_income.items():
        if amt:
            lines.append(_vline(acc_id, debit=amt, summary=f"{summary} 冲减收入"))
    if tax_by_rate:
        if taxpayer == "general":
            tax_acc = _acc_by_code(db, "2221.01.02", "销项税额")
            label = "红冲销项税额"
        else:
            tax_acc = _acc_by_code(db, "2221.18", "简易计税")
            label = "红冲简易计税"
        for rate, amt in sorted(tax_by_rate.items()):
            if amt:
                lines.append(_vline(tax_acc.id, debit=amt, summary=f"{summary} {label}", tax_rate=rate))
    v = _create_trade_voucher(
        db,
        period=ret.period,
        vdate=ret.vdate,
        note=f"销售退货 {ret.doc_no} {partner.name}",
        source_doc_type="sales_return",
        source_doc_id=ret.id,
        lines=lines,
        user=user,
    )
    ret.voucher_id = v.id if v else None


def submit_return(db: Session, ret: TradeReturn, user: dict) -> TradeReturn:
    db.flush()
    if ret.status != "draft":
        raise TradeError("只有草稿状态的退货单可以提交")
    _require_period(db, ret.period, need_open=True)
    if not ret.lines:
        raise TradeError("退货单没有明细行，不能提交")
    entry = db.get(StockEntry, ret.ref_entry_id)
    if not entry or entry.purpose != PURPOSE_BY_KIND[ret.kind]:
        raise TradeError("原入库单/发货单不存在或类型不匹配")
    if entry.status != "submitted":
        raise TradeError("原入库单/发货单尚未提交或已取消")
    partner = _require_partner(db, ret.partner_id, "supplier" if ret.kind == PURCHASE else "customer")
    if ret.kind == PURCHASE:
        _return_submit_purchase(db, ret, entry, partner, user)
    else:
        _return_submit_sales(db, ret, entry, partner, user)
    ret.status = "submitted"
    ret.submitted_at = datetime.now()
    db.flush()
    return ret


def cancel_return(db: Session, ret: TradeReturn, user: dict) -> TradeReturn:
    if ret.status != "submitted":
        raise TradeError("只有已提交的退货单可以取消")
    _require_period(db, ret.period, need_open=True)
    v = db.get(Voucher, ret.voucher_id) if ret.voucher_id else None
    if v and v.status in ("audited", "posted"):
        raise TradeError(f"退货凭证 {v.word}-{v.seq:04d} 已审核/已记账，请先反审核后再取消退货单")
    rentry = db.get(StockEntry, ret.stock_entry_id) if ret.stock_entry_id else None
    if rentry and rentry.status == "submitted":
        ev = db.get(Voucher, rentry.voucher_id) if rentry.voucher_id else None
        if ev and ev.status in ("audited", "posted"):
            raise TradeError(f"库存凭证 {ev.word}-{ev.seq:04d} 已审核/已记账，请先反审核后再取消退货单")
    _void_voucher_if_draft(db, v, "退货凭证")
    if rentry and rentry.status == "submitted":
        inv.cancel_entry(db, rentry, user)
    ret.status = "cancelled"
    ret.cancelled_at = datetime.now()
    db.flush()
    return ret


# ------------------------------------------------------------------ 红字发票（P5）
RED_PREFIX = {PURCHASE: "PRI", SALES: "SRI"}
RED_SOURCE_DOC = {PURCHASE: "purchase_red_invoice", SALES: "sales_red_invoice"}


def _voucher_uses_account(db: Session, voucher_id, account_code: str) -> bool:
    if not voucher_id:
        return False
    return bool(
        db.scalar(
            select(VoucherLine.id)
            .join(Account, Account.id == VoucherLine.account_id)
            .where(VoucherLine.voucher_id == voucher_id, Account.code == account_code)
            .limit(1)
        )
    )


def _prior_red_net(db: Session, source_line_id: int, exclude_red_id: int = 0) -> int:
    stmt = (
        select(func.coalesce(func.sum(TradeRedInvoiceLine.amount), 0))
        .join(TradeRedInvoice, TradeRedInvoice.id == TradeRedInvoiceLine.red_invoice_id)
        .where(
            TradeRedInvoice.status == "submitted",
            TradeRedInvoiceLine.source_line_id == source_line_id,
        )
    )
    if exclude_red_id:
        stmt = stmt.where(TradeRedInvoice.id != exclude_red_id)
    return int(db.scalar(stmt) or 0)


def red_remaining_amount(db: Session, line: TradeInvoiceLine, exclude_red_id: int = 0) -> int:
    return max(int(line.amount) - _prior_red_net(db, line.id, exclude_red_id), 0)


def red_invoice_remaining_lines(db: Session, invoice: TradeInvoice) -> list[dict]:
    """返回原发票每行剩余可红冲金额（元单位，供下推草稿与界面展示）。"""
    out = []
    for l in invoice.lines:
        rem = red_remaining_amount(db, l)
        if rem <= 0:
            continue
        out.append({
            "source_line_id": l.id,
            "item_id": l.item_id,
            "amount": from_cents(rem),
            "tax_rate": l.tax_rate,
            "note": "",
        })
    return out


def _prepare_red_lines(db: Session, invoice: TradeInvoice, raw_lines: list[dict]) -> list[dict]:
    if not raw_lines:
        raise TradeError("红字发票至少需要一行明细")
    line_map = {l.id: l for l in invoice.lines}
    used: dict[int, int] = {}
    out = []
    for idx, raw in enumerate(raw_lines, 1):
        src_id = int(raw.get("source_line_id") or 0)
        ol = line_map.get(src_id)
        if not ol:
            raise TradeError(f"第 {idx} 行请选择原发票明细行")
        try:
            amount = to_cents(raw.get("amount"))
        except Exception:
            raise TradeError(f"第 {idx} 行红冲金额格式不正确")
        if amount <= 0:
            raise TradeError(f"第 {idx} 行红冲金额必须大于 0")
        prior = _prior_red_net(db, ol.id) + used.get(ol.id, 0)
        remaining = int(ol.amount) - prior
        if amount > remaining:
            raise TradeError(
                f"第 {idx} 行红冲金额 {from_cents(amount):,.2f} 超过原发票行可红冲金额 {from_cents(max(remaining, 0)):,.2f}"
            )
        used[ol.id] = used.get(ol.id, 0) + amount
        out.append({
            "line_no": idx,
            "item_id": ol.item_id,
            "tax_rate": ol.tax_rate,
            "amount": amount,
            "tax_amount": _line_tax(amount, ol.tax_rate),
            "source_line_id": ol.id,
            "note": (raw.get("note") or "")[:200],
        })
    return out


def _apply_red_invoice(db: Session, red: TradeRedInvoice, kind: str, data: dict, user: dict):
    if kind not in KINDS:
        raise TradeError("未知红字发票类型")
    vdate = _parse_date(data.get("vdate") if data.get("vdate") is not None else (red.vdate.isoformat() if red.vdate else date.today().isoformat()))
    period = period_of(vdate)
    _require_period(db, period, need_open=True)
    orig_id = data.get("original_invoice_id") if data.get("original_invoice_id") is not None else red.original_invoice_id
    if not orig_id:
        raise TradeError("请选择原发票")
    invoice = db.get(TradeInvoice, int(orig_id))
    if not invoice:
        raise TradeError("原发票不存在")
    if invoice.kind != kind:
        raise TradeError("原发票类型与红字发票类型不匹配")
    if invoice.status != "submitted":
        raise TradeError("只能对已提交的发票开具红字发票")
    partner = _require_partner(db, invoice.partner_id, "supplier" if kind == PURCHASE else "customer")
    raw_lines = data.get("lines")
    if raw_lines is None:
        raw_lines = [
            {"source_line_id": l.source_line_id, "amount": from_cents(l.amount), "note": l.note}
            for l in red.lines
        ]
    prepared = _prepare_red_lines(db, invoice, raw_lines)
    red.kind = kind
    red.partner_id = partner.id
    red.original_invoice_id = invoice.id
    red.vdate = vdate
    red.period = period
    red.note = (data.get("note") if "note" in data and data.get("note") is not None else red.note or "")[:200]
    if not red.maker:
        red.maker = (user or {}).get("username", "")
    red.lines.clear()
    db.flush()
    for l in prepared:
        red.lines.append(TradeRedInvoiceLine(**l))
    db.flush()


def create_red_invoice(db: Session, kind: str, data: dict, user: dict) -> TradeRedInvoice:
    red = TradeRedInvoice(kind=kind, doc_no="", status="draft", maker=(user or {}).get("username", ""))
    _apply_red_invoice(db, red, kind, data, user)
    red.doc_no = _gen_doc_no(db, TradeRedInvoice, RED_PREFIX[kind], red.period)
    db.add(red)
    db.flush()
    return red


def update_red_invoice(db: Session, red: TradeRedInvoice, data: dict, user: dict) -> TradeRedInvoice:
    if red.status != "draft":
        raise TradeError("只有草稿状态的红字发票可以修改")
    if "original_invoice_id" in data and data["original_invoice_id"] is not None and int(data["original_invoice_id"]) != red.original_invoice_id:
        raise TradeError("原发票不能修改，请删除草稿后重新开具")
    _apply_red_invoice(db, red, red.kind, data, user)
    return red


def delete_red_invoice(db: Session, red: TradeRedInvoice):
    if red.status != "draft":
        raise TradeError("只有草稿状态的红字发票可以删除")
    db.delete(red)
    db.flush()


def red_invoice_from_invoice(db: Session, invoice: TradeInvoice, user: dict, data: dict | None = None) -> TradeRedInvoice:
    data = data or {}
    if invoice.status != "submitted":
        raise TradeError("只能对已提交的发票开具红字发票")
    raw_lines = red_invoice_remaining_lines(db, invoice)
    if not raw_lines:
        raise TradeError("原发票已全部红冲，没有可红冲金额")
    return create_red_invoice(
        db,
        invoice.kind,
        {
            "original_invoice_id": invoice.id,
            "vdate": data.get("vdate") or invoice.vdate.isoformat(),
            "note": data.get("note") or f"由发票 {invoice.doc_no} 下推红冲",
            "lines": raw_lines,
        },
        user,
    )


def submit_red_invoice(db: Session, red: TradeRedInvoice, user: dict) -> TradeRedInvoice:
    db.flush()
    if red.status != "draft":
        raise TradeError("只有草稿状态的红字发票可以提交")
    _require_period(db, red.period, need_open=True)
    if not red.lines:
        raise TradeError("红字发票没有明细行，不能提交")
    kind = red.kind
    invoice = db.get(TradeInvoice, red.original_invoice_id)
    if not invoice or invoice.status != "submitted" or invoice.kind != kind:
        raise TradeError("原发票不存在、已取消或类型不匹配")
    partner = _require_partner(db, red.partner_id, "supplier" if kind == PURCHASE else "customer")
    if invoice.partner_id != partner.id:
        raise TradeError("红字发票往来单位必须与原发票一致")
    line_map = {l.id: l for l in invoice.lines}
    for idx, rl in enumerate(red.lines, 1):
        ol = line_map.get(rl.source_line_id)
        if not ol:
            raise TradeError(f"第 {idx} 行未关联到有效的原发票明细行")
        remaining = red_remaining_amount(db, ol)
        if rl.amount > remaining:
            raise TradeError(
                f"第 {idx} 行红冲金额 {from_cents(rl.amount):,.2f} 超过原发票行剩余可红冲金额 {from_cents(remaining):,.2f}"
            )

    gross_total = sum(int(l.amount) + int(l.tax_amount) for l in red.lines)
    lines: list[dict] = []
    if kind == PURCHASE:
        ap = _acc_by_code(db, "2202", "应付账款")
        summary = f"采购红字发票 {red.doc_no} {partner.name}"
        _add_signed(lines, ap.id, gross_total, positive_debit=True,
                    summary=f"红字发票冲减应付 {partner.name} {red.doc_no}",
                    aux_type="supplier", aux_name=partner.name)
        variance = _acc_by_code(db, "1404", "材料成本差异")
        is_general = _voucher_uses_account(db, invoice.voucher_id, "2221.01.01")
        if is_general:
            net_total = sum(int(l.amount) for l in red.lines)
            _add_signed(lines, variance.id, net_total, positive_debit=False,
                        summary=f"{summary} 冲减采购成本")
            by_rate: dict[int, int] = defaultdict(int)
            for l in red.lines:
                if l.tax_amount > 0:
                    by_rate[l.tax_rate] += int(l.tax_amount)
            if by_rate:
                transfer_acc = _acc_by_code(db, "2221.01.03", "进项税额转出")
                for rate, amt in sorted(by_rate.items()):
                    if amt:
                        lines.append(_vline(transfer_acc.id, credit=amt,
                                            summary=f"采购红字发票进项税额转出 {red.doc_no}", tax_rate=rate))
        else:
            _add_signed(lines, variance.id, gross_total, positive_debit=False,
                        summary=f"{summary} 冲减采购成本")
    else:
        ar = _acc_by_code(db, "1122", "应收账款")
        summary = f"销售红字发票 {red.doc_no} {partner.name}"
        _add_signed(lines, ar.id, gross_total, positive_debit=False,
                    summary=f"红字发票冲减应收 {partner.name} {red.doc_no}",
                    aux_type="customer", aux_name=partner.name)
        net_by_income: dict[int, int] = defaultdict(int)
        tax_by_rate: dict[int, int] = defaultdict(int)
        for l in red.lines:
            item = db.get(Item, l.item_id)
            acc = _item_income_account(db, item)
            net_by_income[acc.id] += int(l.amount)
            if l.tax_amount > 0:
                tax_by_rate[l.tax_rate] += int(l.tax_amount)
        for acc_id, amt in net_by_income.items():
            if amt:
                lines.append(_vline(acc_id, debit=amt, summary=f"{summary} 红冲收入"))
        if tax_by_rate:
            small = _voucher_uses_account(db, invoice.voucher_id, "2221.18")
            tax_acc = _acc_by_code(db, "2221.18", "简易计税") if small else _acc_by_code(db, "2221.01.02", "销项税额")
            label = "红冲简易计税" if small else "红冲销项税额"
            for rate, amt in sorted(tax_by_rate.items()):
                if amt:
                    lines.append(_vline(tax_acc.id, debit=amt, summary=f"{summary} {label}", tax_rate=rate))

    v = _create_trade_voucher(
        db,
        period=red.period,
        vdate=red.vdate,
        note=f"{'采购' if kind == PURCHASE else '销售'}红字发票 {red.doc_no} {partner.name}",
        source_doc_type=RED_SOURCE_DOC[kind],
        source_doc_id=red.id,
        lines=lines,
        user=user,
    )
    red.voucher_id = v.id if v else None
    red.status = "submitted"
    red.submitted_at = datetime.now()
    db.flush()
    if v and invoice.voucher_id:
        _settle_invoice_voucher(
            db,
            kind=kind,
            invoice_voucher_id=invoice.voucher_id,
            pay_voucher_id=v.id,
            amount=gross_total,
            settle_date=red.vdate,
            partner=partner,
            note=f"红字发票 {red.doc_no}",
        )
    return red


def cancel_red_invoice(db: Session, red: TradeRedInvoice, user: dict) -> TradeRedInvoice:
    if red.status != "submitted":
        raise TradeError("只有已提交的红字发票可以取消")
    _require_period(db, red.period, need_open=True)
    v = db.get(Voucher, red.voucher_id) if red.voucher_id else None
    if v and v.status in ("audited", "posted"):
        raise TradeError(f"红字发票凭证 {v.word}-{v.seq:04d} 已审核/已记账，请先反审核后再取消红字发票")
    _void_voucher_if_draft(db, v, "红字发票凭证")
    _delete_pay_settles(db, red.voucher_id)
    red.status = "cancelled"
    red.cancelled_at = datetime.now()
    db.flush()
    return red