"""制造引擎（P4）：BOM → 生产工单 → 生产领料 → 费用归集 → 完工入库。

业务口径（见 docs/architecture/architecture.md 与 ADR-005）：
- BOM：成品 + 若干原料标准用量（含损耗率），不产生库存流水与凭证。
- 生产工单：按 BOM 与计划数量生成用料快照；状态 draft → in_progress → completed / cancelled。
- 生产领料（stock_entry purpose=material_issue）：原料仓 → 在制品仓，按计价引擎成本
  生成凭证「借 生产成本-基本生产成本 4001.01 / 贷 原料存货科目」。
- 费用归集（mfg_cost_entry）：直接人工 借 4001.01 / 贷 应付职工薪酬等；制造费用先借
  4101.06 制造费用-其他、贷 对方科目，再借 4001.01 / 贷 4101.06（同一凭证内结转）。
- 完工入库（stock_entry purpose=finished_in）：工单按数量比例结转累计成本（最后一次
  完工吸收剩余成本），在产品台账（WIP 仓）按比例耗用已领原料；凭证
  「借 库存商品 / 贷 生产成本-基本生产成本」。
- 工单完工：累计完工数量达到计划数量。部分完工时工单保持 in_progress。
- 取消保护：已完工工单须先取消完工入库单，才能取消领料单/费用归集单；
  已领料在完工入库中被耗用的部分受库存引擎数量校验保护。
"""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_UP

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import calc
from . import inventory as inv
from .models import Account, Period, Voucher
from .models_inventory import Item, StockEntry, StockLedgerEntry, Warehouse
from .models_manufacturing import Bom, BomItem, MfgCostEntry, WorkOrder, WorkOrderMaterial
from .util import from_cents, period_of, to_cents

WO_STATUS_LABELS = {"draft": "草稿", "in_progress": "生产中", "completed": "已完工", "cancelled": "已取消"}
COST_TYPE_LABELS = {"labor": "直接人工", "overhead": "制造费用"}
MFG_COST_SOURCE_DOC = "mfg_cost"


class MfgError(ValueError):
    """制造业务校验错误（路由层转为 HTTP 400）。"""


# ------------------------------------------------------------------ 基础工具
def _round_div(numerator, denominator) -> int:
    if not denominator:
        return 0
    return int((Decimal(int(numerator)) / Decimal(int(denominator))).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _parse_date(value) -> date:
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if isinstance(value, datetime):
        return value.date()
    try:
        return date.fromisoformat(str(value or "")[:10])
    except Exception:
        raise MfgError(f"业务日期格式不正确：{value}（应为 YYYY-MM-DD）")


def _require_period(db: Session, period: str, *, need_open: bool = True) -> Period:
    p = db.scalar(select(Period).where(Period.code == period))
    if not p:
        raise MfgError(f"会计期间 {period} 不存在，请先在期间管理中开启")
    if need_open and p.status == "closed":
        raise MfgError(f"期间 {period} 已结账，不能新增或修改单据")
    return p


def _require_item(db: Session, item_id, label: str = "存货") -> Item:
    item = db.get(Item, item_id) if item_id else None
    if not item:
        raise MfgError(f"{label}不存在")
    if not item.enabled:
        raise MfgError(f"{label}「{item.code} {item.name}」已停用")
    return item


def _require_warehouse(db: Session, warehouse_id, label: str) -> Warehouse:
    if not warehouse_id:
        raise MfgError(f"请选择{label}")
    wh = db.get(Warehouse, warehouse_id)
    if not wh:
        raise MfgError(f"{label}不存在")
    if not wh.enabled:
        raise MfgError(f"{label}「{wh.name}」已停用")
    return wh


def _acc_by_code(db: Session, code: str, label: str) -> Account:
    acc = db.scalar(select(Account).where(Account.code == code))
    if not acc:
        raise MfgError(f"缺少科目 {code}（{label}），请先在科目表中维护")
    if not acc.enabled:
        raise MfgError(f"科目「{acc.code} {acc.name}」已停用")
    if not acc.is_leaf:
        raise MfgError(f"科目「{acc.code} {acc.name}」不是末级科目")
    return acc


def _leaf_account(db: Session, account_id, label: str) -> Account:
    if not account_id:
        raise MfgError(f"{label}不能为空")
    acc = db.get(Account, account_id)
    if not acc:
        raise MfgError(f"{label}不存在")
    if not acc.enabled:
        raise MfgError(f"{label}「{acc.code} {acc.name}」已停用")
    if not acc.is_leaf:
        raise MfgError(f"{label}「{acc.code} {acc.name}」是上级科目，请选明细科目")
    return acc


def _gen_doc_no(db: Session, model, prefix: str, period: str | None = None) -> str:
    if period:
        base = f"{prefix}-{period.replace('-', '')}-"
        seq = int(db.scalar(select(func.count()).select_from(model).where(model.period == period)) or 0) + 1
        while True:
            doc_no = f"{base}{seq:04d}"
            if not db.scalar(select(model.id).where(model.doc_no == doc_no)):
                return doc_no
            seq += 1
    base = f"{prefix}-"
    seq = int(db.scalar(select(func.count()).select_from(model)) or 0) + 1
    while True:
        doc_no = f"{base}{seq:04d}"
        if not db.scalar(select(model.id).where(model.doc_no == doc_no)):
            return doc_no
        seq += 1


def _create_mfg_voucher(db: Session, *, period: str, vdate: date, note: str,
                        source_doc_type: str, source_doc_id: int,
                        lines: list[dict], user: dict) -> Voucher | None:
    clean = [x for x in lines if x["debit"] or x["credit"]]
    if not clean:
        return None
    payload = [{"account_id": x["account_id"], "debit": x["debit"], "credit": x["credit"]} for x in clean]
    ok, msg = calc.validate_voucher_lines(payload)
    if not ok:
        raise MfgError(f"生成凭证失败：{msg}")
    v = Voucher(
        period=period,
        vdate=vdate,
        word="记",
        seq=inv._next_voucher_seq(db, period, "记"),
        status="draft",
        note=note[:200],
        maker=(user or {}).get("username", ""),
        source="mfg",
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
        raise MfgError(f"{label} {v.word}-{v.seq:04d} 已审核/已记账，请先在凭证页反审核后再操作")
    if v.status == "draft":
        v.status = "void"
        db.flush()


# ------------------------------------------------------------------ BOM
def _prepare_bom_lines(db: Session, raw_lines: list[dict], product_id: int) -> list[dict]:
    if not raw_lines:
        raise MfgError("BOM 至少需要一行原料明细")
    out = []
    seen: set[int] = set()
    for idx, raw in enumerate(raw_lines, 1):
        item = _require_item(db, raw.get("item_id"), f"第 {idx} 行原料")
        if item.id == product_id:
            raise MfgError(f"第 {idx} 行原料不能与成品相同")
        if item.id in seen:
            raise MfgError(f"第 {idx} 行原料「{item.code} {item.name}」重复，同一原料请合并为一行")
        seen.add(item.id)
        qty = inv.to_qty_milli(raw.get("qty"))
        if qty <= 0:
            raise MfgError(f"第 {idx} 行标准用量必须大于 0")
        try:
            loss_rate = int(raw.get("loss_rate") or 0)
        except (TypeError, ValueError):
            raise MfgError(f"第 {idx} 行损耗率格式不正确")
        if loss_rate < 0 or loss_rate > 10000:
            raise MfgError(f"第 {idx} 行损耗率必须在 0~10000 万分比之间（如 200 表示 2%）")
        out.append({
            "line_no": idx,
            "item_id": item.id,
            "qty": qty,
            "loss_rate": loss_rate,
            "note": (raw.get("note") or "")[:200],
        })
    return out


def create_bom(db: Session, data: dict, user: dict) -> Bom:
    product = _require_item(db, data.get("item_id"), "成品")
    qty = inv.to_qty_milli(data.get("qty") if data.get("qty") not in (None, "") else 1)
    if qty <= 0:
        raise MfgError("BOM 产出数量必须大于 0")
    lines = _prepare_bom_lines(db, data.get("lines") or [], product.id)
    bom = Bom(
        doc_no=_gen_doc_no(db, Bom, "BOM"),
        item_id=product.id,
        qty=qty,
        version=(data.get("version") or "V1.0").strip()[:20] or "V1.0",
        enabled=bool(data.get("enabled", True)),
        note=(data.get("note") or "")[:200],
        maker=(user or {}).get("username", ""),
    )
    db.add(bom)
    db.flush()
    for l in lines:
        bom.lines.append(BomItem(**l))
    db.flush()
    return bom


def _bom_referenced(db: Session, bom_id: int) -> bool:
    return bool(db.scalar(select(WorkOrder.id).where(WorkOrder.bom_id == bom_id).limit(1)))


def update_bom(db: Session, bom: Bom, data: dict, user: dict) -> Bom:
    fields = set(data.keys()) - {"enabled"}
    if fields and _bom_referenced(db, bom.id):
        raise MfgError("该 BOM 已被生产工单引用，不能修改明细，请新建 BOM 版本；如需停用请单独操作启用状态")
    if data.get("item_id") is not None or "item_id" in data:
        product = _require_item(db, data.get("item_id"), "成品")
    else:
        product = _require_item(db, bom.item_id, "成品")
    if "qty" in data and data.get("qty") not in (None, ""):
        qty = inv.to_qty_milli(data.get("qty"))
        if qty <= 0:
            raise MfgError("BOM 产出数量必须大于 0")
        bom.qty = qty
    if "version" in data and data.get("version") is not None:
        bom.version = (data.get("version") or "V1.0").strip()[:20] or "V1.0"
    if "enabled" in data and data.get("enabled") is not None:
        bom.enabled = bool(data.get("enabled"))
    if "note" in data:
        bom.note = (data.get("note") or "")[:200]
    if "item_id" in data or data.get("lines") is not None:
        bom.item_id = product.id
        raw_lines = data.get("lines")
        if raw_lines is None:
            raw_lines = [
                {"item_id": l.item_id, "qty": inv.from_qty_milli(l.qty),
                 "loss_rate": l.loss_rate, "note": l.note}
                for l in bom.lines
            ]
        lines = _prepare_bom_lines(db, raw_lines, product.id)
        bom.lines.clear()
        db.flush()
        for l in lines:
            bom.lines.append(BomItem(**l))
    db.flush()
    return bom


def delete_bom(db: Session, bom: Bom) -> None:
    if _bom_referenced(db, bom.id):
        raise MfgError("该 BOM 已被生产工单引用，不能删除，可将其停用")
    db.delete(bom)
    db.flush()


# ------------------------------------------------------------------ 生产工单
def _snapshot_materials(db: Session, bom: Bom, wo_qty: int) -> list[dict]:
    out = []
    for idx, l in enumerate(bom.lines, 1):
        val = (
            Decimal(int(l.qty))
            * Decimal(int(wo_qty))
            / Decimal(int(bom.qty))
            * (Decimal(10000 + int(l.loss_rate or 0)) / Decimal(10000))
        )
        q = int(val.quantize(Decimal("1"), rounding=ROUND_HALF_UP))
        if q <= 0:
            q = 1
        out.append({
            "line_no": idx,
            "item_id": l.item_id,
            "required_qty": q,
            "note": l.note or "",
        })
    return out


def _validate_work_order(db: Session, data: dict) -> dict:
    product = _require_item(db, data.get("item_id"), "工单成品")
    bom = db.get(Bom, data.get("bom_id")) if data.get("bom_id") else None
    if not bom:
        raise MfgError("请选择 BOM")
    if not bom.enabled:
        raise MfgError(f"BOM「{bom.doc_no}」已停用")
    if bom.item_id != product.id:
        raise MfgError("BOM 的成品与工单成品不一致")
    qty = inv.to_qty_milli(data.get("qty"))
    if qty <= 0:
        raise MfgError("工单计划数量必须大于 0")
    vdate = _parse_date(data.get("vdate") if data.get("vdate") is not None else date.today())
    period = period_of(vdate)
    _require_period(db, period, need_open=True)
    material_wh = _require_warehouse(db, data.get("material_warehouse_id"), "领料仓库")
    wip_wh = _require_warehouse(db, data.get("wip_warehouse_id"), "在制品仓")
    finished_wh = _require_warehouse(db, data.get("finished_warehouse_id"), "成品仓库")
    if material_wh.kind != "normal":
        raise MfgError("领料仓库必须为普通仓")
    if wip_wh.kind != "wip":
        raise MfgError("在制品仓必须选择仓库类型为「在制品仓」的仓库")
    if finished_wh.kind != "normal":
        raise MfgError("成品仓库必须为普通仓")
    if wip_wh.id in (material_wh.id, finished_wh.id):
        raise MfgError("在制品仓不能与领料仓库或成品仓库相同")
    return {
        "item": product, "bom": bom, "qty": qty, "vdate": vdate, "period": period,
        "material_warehouse": material_wh, "wip_warehouse": wip_wh,
        "finished_warehouse": finished_wh, "note": (data.get("note") or "")[:200],
    }


def create_work_order(db: Session, data: dict, user: dict) -> WorkOrder:
    f = _validate_work_order(db, data)
    wo = WorkOrder(
        doc_no=_gen_doc_no(db, WorkOrder, "WO", f["period"]),
        item_id=f["item"].id,
        bom_id=f["bom"].id,
        qty=f["qty"],
        vdate=f["vdate"],
        period=f["period"],
        material_warehouse_id=f["material_warehouse"].id,
        wip_warehouse_id=f["wip_warehouse"].id,
        finished_warehouse_id=f["finished_warehouse"].id,
        status="draft",
        note=f["note"],
        maker=(user or {}).get("username", ""),
    )
    db.add(wo)
    db.flush()
    for l in _snapshot_materials(db, f["bom"], f["qty"]):
        wo.materials.append(WorkOrderMaterial(**l))
    db.flush()
    return wo


def update_work_order(db: Session, wo: WorkOrder, data: dict, user: dict) -> WorkOrder:
    if wo.status != "draft":
        raise MfgError("只有草稿状态的生产工单可以修改")
    merged = {
        "item_id": data.get("item_id") if data.get("item_id") is not None else wo.item_id,
        "bom_id": data.get("bom_id") if data.get("bom_id") is not None else wo.bom_id,
        "qty": data.get("qty") if data.get("qty") is not None else inv.from_qty_milli(wo.qty),
        "vdate": data.get("vdate") if data.get("vdate") is not None else wo.vdate.isoformat(),
        "material_warehouse_id": data.get("material_warehouse_id") if data.get("material_warehouse_id") is not None else wo.material_warehouse_id,
        "wip_warehouse_id": data.get("wip_warehouse_id") if data.get("wip_warehouse_id") is not None else wo.wip_warehouse_id,
        "finished_warehouse_id": data.get("finished_warehouse_id") if data.get("finished_warehouse_id") is not None else wo.finished_warehouse_id,
        "note": data.get("note") if "note" in data else wo.note,
    }
    f = _validate_work_order(db, merged)
    wo.item_id = f["item"].id
    wo.bom_id = f["bom"].id
    wo.qty = f["qty"]
    wo.vdate = f["vdate"]
    wo.period = f["period"]
    wo.material_warehouse_id = f["material_warehouse"].id
    wo.wip_warehouse_id = f["wip_warehouse"].id
    wo.finished_warehouse_id = f["finished_warehouse"].id
    wo.note = f["note"]
    wo.materials.clear()
    db.flush()
    for l in _snapshot_materials(db, f["bom"], f["qty"]):
        wo.materials.append(WorkOrderMaterial(**l))
    db.flush()
    return wo


def delete_work_order(db: Session, wo: WorkOrder) -> None:
    if wo.status != "draft":
        raise MfgError("只有草稿状态的生产工单可以删除")
    db.delete(wo)
    db.flush()


def submit_work_order(db: Session, wo: WorkOrder, user: dict) -> WorkOrder:
    if wo.status != "draft":
        raise MfgError("只有草稿状态的生产工单可以下达")
    _require_period(db, wo.period, need_open=True)
    if not wo.materials:
        raise MfgError("工单没有用料清单，无法下达")
    wo.status = "in_progress"
    wo.started_at = datetime.now()
    db.flush()
    return wo


def _wo_active_entries(db: Session, wo: WorkOrder, purpose: str) -> list[StockEntry]:
    return list(
        db.scalars(
            select(StockEntry).where(
                StockEntry.purpose == purpose,
                StockEntry.source_doc_type == "work_order",
                StockEntry.source_doc_id == wo.id,
                StockEntry.status == "submitted",
            ).order_by(StockEntry.vdate, StockEntry.id)
        ).all()
    )


def _wo_cost_entries(db: Session, wo: WorkOrder, status: str | None = "submitted") -> list[MfgCostEntry]:
    stmt = select(MfgCostEntry).where(MfgCostEntry.work_order_id == wo.id)
    if status:
        stmt = stmt.where(MfgCostEntry.status == status)
    return list(db.scalars(stmt.order_by(MfgCostEntry.vdate, MfgCostEntry.id)).all())


def _wo_has_children(db: Session, wo: WorkOrder) -> bool:
    for purpose in ("material_issue", "finished_in"):
        e = db.scalar(
            select(StockEntry.id).where(
                StockEntry.purpose == purpose,
                StockEntry.source_doc_type == "work_order",
                StockEntry.source_doc_id == wo.id,
                StockEntry.status.in_(("draft", "submitted")),
            ).limit(1)
        )
        if e:
            return True
    c = db.scalar(
        select(MfgCostEntry.id).where(
            MfgCostEntry.work_order_id == wo.id,
            MfgCostEntry.status.in_(("draft", "submitted")),
        ).limit(1)
    )
    return bool(c)


def cancel_work_order(db: Session, wo: WorkOrder, user: dict) -> WorkOrder:
    if wo.status == "cancelled":
        raise MfgError("工单已取消")
    if _wo_has_children(db, wo):
        raise MfgError("该工单还有未取消/未删除的领料、费用归集或完工入库单据，请先清理后再取消工单")
    wo.status = "cancelled"
    wo.cancelled_at = datetime.now()
    db.flush()
    return wo


def work_order_stats(db: Session, wo: WorkOrder) -> dict:
    """根据已提交单据与库存流水实时汇总工单执行与成本数据（全部为分/×1000 数量）。"""
    issue_entries = _wo_active_entries(db, wo, "material_issue")
    finish_entries = _wo_active_entries(db, wo, "finished_in")

    issue_ids = [e.id for e in issue_entries]
    finish_ids = [e.id for e in finish_entries]
    issued_by_item: dict[int, int] = {}
    issued_cost_by_item: dict[int, int] = {}
    issued_lots: dict[int, dict[str, int]] = {}
    consumed_by_item: dict[int, int] = {}
    completed_qty = 0
    transferred_cost = 0

    if issue_ids:
        rows = db.scalars(
            select(StockLedgerEntry).where(
                StockLedgerEntry.stock_entry_id.in_(issue_ids),
                StockLedgerEntry.is_reversal.is_(False),
            )
        ).all()
        for r in rows:
            if r.direction == "out":
                q = -int(r.qty)
                c = -int(r.amount or 0)
                issued_by_item[r.item_id] = issued_by_item.get(r.item_id, 0) + q
                issued_cost_by_item[r.item_id] = issued_cost_by_item.get(r.item_id, 0) + c
                item = db.get(Item, r.item_id)
                if item and item.valuation_method in inv.LOT_METHODS:
                    lots = issued_lots.setdefault(r.item_id, {})
                    lot = (r.lot_code or "").strip()
                    lots[lot] = lots.get(lot, 0) + q

    if finish_ids:
        rows = db.scalars(
            select(StockLedgerEntry).where(
                StockLedgerEntry.stock_entry_id.in_(finish_ids),
                StockLedgerEntry.is_reversal.is_(False),
            )
        ).all()
        for r in rows:
            if r.direction == "out":
                q = -int(r.qty)
                consumed_by_item[r.item_id] = consumed_by_item.get(r.item_id, 0) + q
                item = db.get(Item, r.item_id)
                if item and item.valuation_method in inv.LOT_METHODS:
                    lots = issued_lots.setdefault(r.item_id, {})
                    lot = (r.lot_code or "").strip()
                    lots[lot] = lots.get(lot, 0) - q
            elif r.item_id == wo.item_id:
                completed_qty += int(r.qty)
                transferred_cost += int(r.amount or 0)

    material_cost = sum(issued_cost_by_item.values())
    costs = _wo_cost_entries(db, wo, "submitted")
    labor_cost = sum(c.amount for c in costs if c.cost_type == "labor")
    overhead_cost = sum(c.amount for c in costs if c.cost_type == "overhead")
    accumulated_cost = material_cost + labor_cost + overhead_cost

    required_by_item = {m.item_id: m.required_qty for m in wo.materials}
    notes_by_item = {m.item_id: m.note for m in wo.materials}
    material_rows = []
    seen: set[int] = set()
    for m in wo.materials:
        it = db.get(Item, m.item_id)
        issued = issued_by_item.get(m.item_id, 0)
        material_rows.append({
            "item_id": m.item_id,
            "item_code": it.code if it else "",
            "item_name": it.name if it else "",
            "uom": it.uom if it else "",
            "required_qty": m.required_qty,
            "issued_qty": issued,
            "variance_qty": issued - m.required_qty,
            "issued_cost_cents": issued_cost_by_item.get(m.item_id, 0),
            "note": notes_by_item.get(m.item_id, ""),
        })
        seen.add(m.item_id)
    for item_id, issued in issued_by_item.items():
        if item_id in seen:
            continue
        it = db.get(Item, item_id)
        material_rows.append({
            "item_id": item_id,
            "item_code": it.code if it else "",
            "item_name": it.name if it else "",
            "uom": it.uom if it else "",
            "required_qty": 0,
            "issued_qty": issued,
            "variance_qty": issued,
            "issued_cost_cents": issued_cost_by_item.get(item_id, 0),
            "note": "BOM 外领料",
        })

    return {
        "issued_by_item": issued_by_item,
        "issued_lots": issued_lots,
        "consumed_by_item": consumed_by_item,
        "completed_qty": completed_qty,
        "remaining_qty": max(int(wo.qty) - completed_qty, 0),
        "material_cost": material_cost,
        "labor_cost": labor_cost,
        "overhead_cost": overhead_cost,
        "accumulated_cost": accumulated_cost,
        "transferred_cost": transferred_cost,
        "wip_cost": accumulated_cost - transferred_cost,
        "material_rows": material_rows,
        "issue_entry_ids": issue_ids,
        "finish_entry_ids": finish_ids,
    }


# ------------------------------------------------------------------ 生产领料
def _prepare_issue_lines(db: Session, raw_lines: list[dict]) -> list[dict]:
    if not raw_lines:
        raise MfgError("生产领料单至少需要一行明细")
    out = []
    for idx, raw in enumerate(raw_lines, 1):
        item = _require_item(db, raw.get("item_id"), f"第 {idx} 行存货")
        qty = inv.to_qty_milli(raw.get("qty"))
        if qty <= 0:
            raise MfgError(f"第 {idx} 行领料数量必须大于 0")
        lot = (raw.get("lot_code") or "").strip()
        if item.valuation_method in inv.LOT_METHODS and not lot:
            raise MfgError(f"第 {idx} 行存货「{item.code} {item.name}」采用个别计价，必须填写批次号")
        out.append({
            "item_id": item.id,
            "qty": inv.from_qty_milli(qty),
            "lot_code": lot,
            "note": (raw.get("note") or "")[:200],
        })
    return out


def create_material_issue(db: Session, wo: WorkOrder, data: dict, user: dict) -> StockEntry:
    if wo.status != "in_progress":
        raise MfgError("只有「生产中」的工单可以领料")
    vdate = _parse_date(data.get("vdate") if data.get("vdate") is not None else date.today())
    period = period_of(vdate)
    _require_period(db, period, need_open=True)
    lines = _prepare_issue_lines(db, data.get("lines") or [])
    prod_acc = _acc_by_code(db, "4001.01", "生产成本-基本生产成本")
    entry = inv.create_entry(
        db,
        {
            "purpose": "material_issue",
            "vdate": vdate.isoformat(),
            "from_warehouse_id": wo.material_warehouse_id,
            "to_warehouse_id": wo.wip_warehouse_id,
            "offset_account_id": prod_acc.id,
            "source_doc_type": "work_order",
            "source_doc_id": wo.id,
            "note": (data.get("note") or f"生产工单 {wo.doc_no} 领料")[:200],
            "lines": lines,
        },
        user,
        internal=True,
    )
    return entry


def update_material_issue(db: Session, entry: StockEntry, data: dict, user: dict) -> StockEntry:
    if entry.purpose != "material_issue" or entry.source_doc_type != "work_order":
        raise MfgError("该单据不是生产领料单")
    if entry.status != "draft":
        raise MfgError("只有草稿状态的生产领料单可以修改")
    wo = db.get(WorkOrder, entry.source_doc_id)
    if not wo or wo.status != "in_progress":
        raise MfgError("工单不在「生产中」状态，不能修改领料单")
    vdate = _parse_date(data.get("vdate") if data.get("vdate") is not None else entry.vdate)
    period = period_of(vdate)
    _require_period(db, period, need_open=True)
    raw_lines = data.get("lines")
    if raw_lines is None:
        raw_lines = [
            {"item_id": l.item_id, "qty": inv.from_qty_milli(l.qty),
             "lot_code": l.lot_code or "", "note": l.note}
            for l in entry.lines
        ]
    lines = _prepare_issue_lines(db, raw_lines)
    prod_acc = _acc_by_code(db, "4001.01", "生产成本-基本生产成本")
    note = data.get("note") if "note" in data else entry.note
    inv.update_entry(
        db,
        entry,
        {
            "purpose": "material_issue",
            "vdate": vdate.isoformat(),
            "from_warehouse_id": wo.material_warehouse_id,
            "to_warehouse_id": wo.wip_warehouse_id,
            "offset_account_id": prod_acc.id,
            "note": note,
            "lines": lines,
        },
        user,
        internal=True,
    )
    return entry


def submit_material_issue(db: Session, entry: StockEntry, user: dict) -> StockEntry:
    if entry.purpose != "material_issue":
        raise MfgError("该单据不是生产领料单")
    if entry.status != "draft":
        raise MfgError("只有草稿状态的生产领料单可以提交")
    wo = db.get(WorkOrder, entry.source_doc_id)
    if not wo or wo.status != "in_progress":
        raise MfgError("只有「生产中」的工单可以提交领料单")
    _require_period(db, entry.period, need_open=True)
    inv.submit_entry(db, entry, user)
    return entry


def cancel_material_issue(db: Session, entry: StockEntry, user: dict) -> StockEntry:
    if entry.purpose != "material_issue":
        raise MfgError("该单据不是生产领料单")
    wo = db.get(WorkOrder, entry.source_doc_id)
    if wo and wo.status == "completed":
        raise MfgError("工单已完工，请先取消完工入库单后再取消领料单")
    if wo and wo.status == "cancelled":
        raise MfgError("工单已取消")
    inv.cancel_entry(db, entry, user)
    return entry


# ------------------------------------------------------------------ 费用归集
def _validate_cost_fields(db: Session, data: dict, wo: WorkOrder) -> dict:
    if wo.status != "in_progress":
        raise MfgError("只有「生产中」的工单可以归集费用")
    cost_type = data.get("cost_type")
    if cost_type not in COST_TYPE_LABELS:
        raise MfgError("费用类型必须为直接人工或制造费用")
    try:
        amount = to_cents(data.get("amount"))
    except Exception:
        raise MfgError("费用金额格式不正确")
    if amount <= 0:
        raise MfgError("费用金额必须大于 0")
    credit_acc = _leaf_account(db, data.get("credit_account_id"), "贷方科目")
    vdate = _parse_date(data.get("vdate") if data.get("vdate") is not None else date.today())
    period = period_of(vdate)
    _require_period(db, period, need_open=True)
    return {
        "cost_type": cost_type,
        "amount": amount,
        "credit_account": credit_acc,
        "vdate": vdate,
        "period": period,
        "note": (data.get("note") or "")[:200],
    }


def create_cost_entry(db: Session, data: dict, user: dict) -> MfgCostEntry:
    wo = db.get(WorkOrder, data.get("work_order_id")) if data.get("work_order_id") else None
    if not wo:
        raise MfgError("请选择生产工单")
    f = _validate_cost_fields(db, data, wo)
    cost = MfgCostEntry(
        doc_no=_gen_doc_no(db, MfgCostEntry, "MC", f["period"]),
        work_order_id=wo.id,
        vdate=f["vdate"],
        period=f["period"],
        cost_type=f["cost_type"],
        amount=f["amount"],
        credit_account_id=f["credit_account"].id,
        status="draft",
        note=f["note"],
        maker=(user or {}).get("username", ""),
    )
    db.add(cost)
    db.flush()
    return cost


def update_cost_entry(db: Session, cost: MfgCostEntry, data: dict, user: dict) -> MfgCostEntry:
    if cost.status != "draft":
        raise MfgError("只有草稿状态的费用归集单可以修改")
    wo = db.get(WorkOrder, cost.work_order_id)
    if not wo or wo.status != "in_progress":
        raise MfgError("工单不在「生产中」状态，不能修改费用归集单")
    merged = {
        "cost_type": data.get("cost_type") if data.get("cost_type") is not None else cost.cost_type,
        "amount": data.get("amount") if data.get("amount") is not None else from_cents(cost.amount),
        "credit_account_id": data.get("credit_account_id") if data.get("credit_account_id") is not None else cost.credit_account_id,
        "vdate": data.get("vdate") if data.get("vdate") is not None else cost.vdate.isoformat(),
        "note": data.get("note") if "note" in data else cost.note,
    }
    f = _validate_cost_fields(db, merged, wo)
    old_period = cost.period
    cost.cost_type = f["cost_type"]
    cost.amount = f["amount"]
    cost.credit_account_id = f["credit_account"].id
    cost.vdate = f["vdate"]
    cost.period = f["period"]
    cost.note = f["note"]
    if f["period"] != old_period:
        cost.doc_no = _gen_doc_no(db, MfgCostEntry, "MC", f["period"])
    db.flush()
    return cost


def delete_cost_entry(db: Session, cost: MfgCostEntry) -> None:
    if cost.status != "draft":
        raise MfgError("只有草稿状态的费用归集单可以删除")
    db.delete(cost)
    db.flush()


def submit_cost_entry(db: Session, cost: MfgCostEntry, user: dict) -> MfgCostEntry:
    if cost.status != "draft":
        raise MfgError("只有草稿状态的费用归集单可以提交")
    wo = db.get(WorkOrder, cost.work_order_id)
    if not wo or wo.status != "in_progress":
        raise MfgError("只有「生产中」的工单可以提交费用归集单")
    _require_period(db, cost.period, need_open=True)
    prod_acc = _acc_by_code(db, "4001.01", "生产成本-基本生产成本")
    credit_acc = _leaf_account(db, cost.credit_account_id, "贷方科目")
    label = COST_TYPE_LABELS[cost.cost_type]
    summary = f"生产工单 {wo.doc_no} {label}"
    lines: list[dict] = []
    if cost.cost_type == "labor":
        lines.append({
            "summary": summary,
            "account_id": prod_acc.id,
            "debit": cost.amount,
            "credit": 0,
        })
        lines.append({
            "summary": summary,
            "account_id": credit_acc.id,
            "debit": 0,
            "credit": cost.amount,
        })
    else:
        oh_acc = _acc_by_code(db, "4101.06", "制造费用-其他")
        lines.append({
            "summary": summary,
            "account_id": oh_acc.id,
            "debit": cost.amount,
            "credit": 0,
        })
        lines.append({
            "summary": summary,
            "account_id": credit_acc.id,
            "debit": 0,
            "credit": cost.amount,
        })
        lines.append({
            "summary": f"结转制造费用至 {wo.doc_no}",
            "account_id": prod_acc.id,
            "debit": cost.amount,
            "credit": 0,
        })
        lines.append({
            "summary": f"结转制造费用至 {wo.doc_no}",
            "account_id": oh_acc.id,
            "debit": 0,
            "credit": cost.amount,
        })
    v = _create_mfg_voucher(
        db,
        period=cost.period,
        vdate=cost.vdate,
        note=f"{label}归集 {wo.doc_no}",
        source_doc_type=MFG_COST_SOURCE_DOC,
        source_doc_id=cost.id,
        lines=lines,
        user=user,
    )
    cost.voucher_id = v.id if v else None
    cost.status = "submitted"
    cost.submitted_at = datetime.now()
    db.flush()
    return cost


def cancel_cost_entry(db: Session, cost: MfgCostEntry, user: dict) -> MfgCostEntry:
    if cost.status != "submitted":
        raise MfgError("只有已提交的费用归集单可以取消")
    wo = db.get(WorkOrder, cost.work_order_id)
    if wo and wo.status == "completed":
        raise MfgError("工单已完工，请先取消完工入库单后再取消费用归集单")
    if wo and wo.status == "cancelled":
        raise MfgError("工单已取消")
    _require_period(db, cost.period, need_open=True)
    v = db.get(Voucher, cost.voucher_id) if cost.voucher_id else None
    _void_voucher_if_draft(db, v, "费用归集凭证")
    cost.status = "cancelled"
    cost.cancelled_at = datetime.now()
    db.flush()
    return cost


# ------------------------------------------------------------------ 完工入库
def create_finished_receipt(db: Session, wo: WorkOrder, data: dict, user: dict) -> StockEntry:
    """创建并直接提交一张完工入库单（purpose=finished_in）。"""
    if wo.status != "in_progress":
        raise MfgError("只有「生产中」的工单可以办理完工入库")
    vdate = _parse_date(data.get("vdate") if data.get("vdate") is not None else date.today())
    period = period_of(vdate)
    _require_period(db, period, need_open=True)
    qty = inv.to_qty_milli(data.get("qty"))
    if qty <= 0:
        raise MfgError("完工入库数量必须大于 0")
    stats = work_order_stats(db, wo)
    remaining_planned = int(wo.qty) - int(stats["completed_qty"])
    if remaining_planned <= 0:
        raise MfgError("工单已全部完工")
    if qty > remaining_planned:
        raise MfgError(
            f"完工数量 {inv.from_qty_milli(qty):g} 超过工单剩余计划数量 {inv.from_qty_milli(remaining_planned):g}"
        )
    remaining_cost = int(stats["accumulated_cost"]) - int(stats["transferred_cost"])
    if remaining_cost <= 0:
        raise MfgError("工单累计成本为 0，请先办理生产领料或归集人工/制造费用")
    is_last = qty == remaining_planned
    if is_last:
        transfer_cost = remaining_cost
    else:
        transfer_cost = _round_div(remaining_cost * qty, remaining_planned)
        if transfer_cost <= 0:
            transfer_cost = 1

    product = _require_item(db, wo.item_id, "工单成品")
    product_lot = (data.get("lot_code") or "").strip()
    if product.valuation_method in inv.LOT_METHODS and not product_lot:
        raise MfgError(f"成品「{product.code} {product.name}」采用个别计价，必须填写批次号")

    lines: list[dict] = [{
        "item_id": wo.item_id,
        "qty": inv.from_qty_milli(qty),
        "amount": from_cents(transfer_cost),
        "lot_code": product_lot,
        "note": f"工单 {wo.doc_no} 完工入库",
    }]
    # 按数量比例从在制品仓耗用已领原料；最后一次完工全部耗用
    issued_by_item: dict[int, int] = stats["issued_by_item"]
    consumed_by_item: dict[int, int] = stats["consumed_by_item"]
    issued_lots: dict[int, dict[str, int]] = stats.get("issued_lots", {})
    for item_id, issued_total in issued_by_item.items():
        remain_item = issued_total - consumed_by_item.get(item_id, 0)
        if remain_item <= 0:
            continue
        item = db.get(Item, item_id)
        if not item:
            continue
        if item.valuation_method in inv.LOT_METHODS:
            lots = {k: v for k, v in (issued_lots.get(item_id) or {}).items() if v > 0}
            if not lots:
                continue
            if is_last:
                take_by_lot = lots
            else:
                take_by_lot = {lot: _round_div(lot_qty * qty, remaining_planned) for lot, lot_qty in lots.items()}
            for lot, take in take_by_lot.items():
                if take <= 0:
                    continue
                lines.append({
                    "item_id": item_id,
                    "qty": -inv.from_qty_milli(take),
                    "lot_code": lot,
                    "note": f"工单 {wo.doc_no} 耗用",
                })
        else:
            take = remain_item if is_last else _round_div(remain_item * qty, remaining_planned)
            if take <= 0:
                continue
            lines.append({
                "item_id": item_id,
                "qty": -inv.from_qty_milli(take),
                "lot_code": "",
                "note": f"工单 {wo.doc_no} 耗用",
            })

    prod_acc = _acc_by_code(db, "4001.01", "生产成本-基本生产成本")
    entry = inv.create_entry(
        db,
        {
            "purpose": "finished_in",
            "vdate": vdate.isoformat(),
            "from_warehouse_id": wo.wip_warehouse_id,
            "to_warehouse_id": wo.finished_warehouse_id,
            "offset_account_id": prod_acc.id,
            "source_doc_type": "work_order",
            "source_doc_id": wo.id,
            "note": (data.get("note") or f"生产工单 {wo.doc_no} 完工入库")[:200],
            "lines": lines,
        },
        user,
        internal=True,
    )
    inv.submit_entry(db, entry, user)
    after = work_order_stats(db, wo)
    if after["completed_qty"] >= int(wo.qty):
        wo.status = "completed"
        wo.completed_at = datetime.now()
        db.flush()
    return entry


def cancel_finished_receipt(db: Session, entry: StockEntry, user: dict) -> StockEntry:
    if entry.purpose != "finished_in":
        raise MfgError("该单据不是完工入库单")
    if entry.status != "submitted":
        raise MfgError("只有已提交的完工入库单可以取消")
    wo = db.get(WorkOrder, entry.source_doc_id) if entry.source_doc_type == "work_order" else None
    if wo and wo.status == "cancelled":
        raise MfgError("工单已取消")
    _require_period(db, entry.period, need_open=True)
    inv.cancel_entry(db, entry, user)
    if wo:
        after = work_order_stats(db, wo)
        if after["completed_qty"] < int(wo.qty) and wo.status == "completed":
            wo.status = "in_progress"
            wo.completed_at = None
            db.flush()
    return entry