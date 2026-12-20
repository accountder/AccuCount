"""库存计价引擎（库存域业务逻辑，供 HTTP 路由与测试直接调用）。

核心约定（详见 docs/architecture/architecture.md）：
- 金额整数「分」；数量整数 ×1000；单位成本整数 ×10000 元（万分之一元）。
- stock_ledger_entry 只追加：出库行金额由重放计算，取消单据追加反向行。
- 库存单据 draft → submitted（写流水 + 生成凭证草稿）→ cancelled。
- 四种计价方法（P2 全部开放）：
  * moving_avg 移动加权平均：按 (存货, 仓库) 逐笔重放，出库成本 = 当前结存均价。
  * fifo 先进先出：按 (存货, 仓库) 维护成本层，出库从最早成本层依次扣减；调拨按源仓出库成本形成调入仓新层。
  * monthly_avg 月末一次加权平均：按 (存货, 仓库, 期间) 以「期初 + 本期全部入库」计算期间加权单价；
    期间内新增入库可重算同期间已提交出库成本（草稿凭证自动同步；凭证已审核时拒绝并提示先反审核）。
  * specific 个别计价：按批次号（lot_code）为成本对象，出入库必须指定批次；调拨同批次结转。
- 成本冻结：除月末一次加权平均的期间重算外，任何会使已提交出库成本变化的新增/取消操作均拒绝。
"""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal, DecimalException, InvalidOperation, ROUND_HALF_UP

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import calc
from .models import BOOKED_STATUSES, Account, Period, Voucher, VoucherLine
from .models_inventory import Item, StockEntry, StockEntryLine, StockLedgerEntry, Warehouse
from .util import period_of, to_cents

QTY_SCALE = 1000
UNIT_COST_SCALE = 10000

ITEM_CATEGORIES = {
    "raw": "原材料",
    "goods": "库存商品",
    "packaging": "包装物",
    "consumable": "周转材料",
    "other": "其他",
}
VALUATION_METHODS = {
    "moving_avg": "移动加权平均",
    "fifo": "先进先出",
    "monthly_avg": "月末一次加权平均",
    "specific": "个别计价",
}
SUPPORTED_VALUATION_METHODS = {"moving_avg", "fifo", "monthly_avg", "specific"}
LOT_METHODS = {"specific"}
WAREHOUSE_KINDS = {"normal": "普通仓", "wip": "在制品仓", "consignment": "委外仓"}
PURPOSES = {
    "other_in": "其他入库",
    "other_out": "其他出库",
    "stocktake": "盘点调整",
    "transfer": "仓库调拨",
    # 以下为后续阶段（P3/P4）开放的单据类型，枚举先占位
    "purchase_in": "采购入库",
    "sales_out": "销售出库",
    "purchase_return": "采购退货",
    "sales_return": "销售退货",
    "material_issue": "生产领料",
    "finished_in": "完工入库",
}
SUPPORTED_PURPOSES = {
    "other_in", "other_out", "stocktake", "transfer",
    "purchase_in", "sales_out", "purchase_return", "sales_return",
    "material_issue", "finished_in",
}
# 购销域单据类型：只能由购销引擎创建与操作，库存接口不允许直接新建/修改
TRADE_PURPOSES = {"purchase_in", "sales_out", "purchase_return", "sales_return"}
# 制造域单据类型（P4）：只能由制造引擎按工单创建与操作
MFG_PURPOSES = {"material_issue", "finished_in"}
SINGLE_WAREHOUSE_PURPOSES = {
    "other_in", "other_out", "stocktake", "purchase_in", "sales_out", "purchase_return", "sales_return",
}

# 按存货类别取默认存货科目（按顺序取第一个存在的末级启用科目）
DEFAULT_INVENTORY_ACCOUNTS = {
    "raw": ["1403.01", "1403.02", "1403.03"],
    "goods": ["1405.01", "1405.02"],
    "packaging": ["1411.02"],
    "consumable": ["1411.01"],
    "other": ["1403.01", "1405.01", "1411.01"],
}


class InventoryError(ValueError):
    """库存业务校验错误（路由层转为 HTTP 400）。"""


# ------------------------------------------------------------------ 数值换算
# SQLite INTEGER 是有符号 64 位整数。业务层先做保守上限校验，避免超限数值在
# flush 落库时抛出 OverflowError 变成 HTTP 500；这些上限远高于中小企业真实业务量。
SQLITE_INT_MAX = 9_223_372_036_854_775_807
MAX_QTY_MILLI = 1_000_000_000_000  # 数量（×1000）绝对值上限：10 亿
MAX_QTY_TEXT = "1,000,000,000"
MAX_AMOUNT_CENTS = 99_999_999_999_999  # 单行金额上限：999,999,999,999.99 元
MAX_AMOUNT_TEXT = "999,999,999,999.99"


def to_qty_milli(value) -> int:
    """数量（元单位）→ 千分位整数。"""
    if value is None or value == "":
        raise InventoryError("数量不能为空")
    try:
        d = Decimal(str(value))
    except (InvalidOperation, ValueError, OverflowError):
        raise InventoryError(f"数量格式不正确：{value}")
    if not d.is_finite():
        raise InventoryError(f"数量格式不正确：{value}")
    # 先按阈值拦截超大指数（Decimal 乘法遇到 1e999999 会抛 decimal.Overflow），再量化。
    if abs(d) > Decimal(MAX_QTY_MILLI + 1) / QTY_SCALE:
        raise InventoryError(f"数量超出系统支持范围（绝对值不能超过 {MAX_QTY_TEXT}）")
    try:
        milli = int((d * QTY_SCALE).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    except (DecimalException, OverflowError):
        raise InventoryError(f"数量超出系统支持范围（绝对值不能超过 {MAX_QTY_TEXT}）")
    if abs(milli) > MAX_QTY_MILLI:
        raise InventoryError(f"数量超出系统支持范围（绝对值不能超过 {MAX_QTY_TEXT}）")
    return milli


def _parse_entry_amount(value, idx: int, label: str) -> int:
    try:
        cents = to_cents(value)
    except (InvalidOperation, ValueError, OverflowError):
        raise InventoryError(f"第 {idx} 行{label}格式不正确")
    if abs(cents) > MAX_AMOUNT_CENTS:
        raise InventoryError(f"第 {idx} 行{label}超出系统支持范围（单行不能超过 {MAX_AMOUNT_TEXT} 元）")
    return cents


def from_qty_milli(milli: int) -> float:
    return float(Decimal(int(milli or 0)) / QTY_SCALE)


def unit_cost_from_amount(amount_cents: int, qty_milli: int) -> int:
    """金额（分）÷ 数量 → 单位成本（万分之一元），half-up，整数运算无精度上限。"""
    q = int(qty_milli)
    if not q:
        return 0
    n = int(amount_cents)
    sign = -1 if (n < 0) != (q < 0) else 1
    n, q = abs(n), abs(q)
    # |n * 100000 / q| 的 half-up：floor((2*n*100000 + q) / (2*q))
    uc = sign * ((2 * n * 100000 + q) // (2 * q))
    if abs(uc) > SQLITE_INT_MAX:
        raise InventoryError("金额与数量比例超出系统支持范围，请检查单价或数量")
    return uc


def unit_price_cents(amount_cents: int, qty_milli: int) -> int:
    """金额（分）÷ 数量 → 单价（分/单位），用于凭证分录的参考单价。"""
    if not qty_milli:
        return 0
    return _round_div(int(amount_cents) * QTY_SCALE, int(qty_milli))


def from_unit_cost(unit_cost: int) -> float:
    return float(Decimal(int(unit_cost or 0)) / UNIT_COST_SCALE)


def _round_div(numerator: int, denominator: int) -> int:
    return int((Decimal(int(numerator)) / Decimal(int(denominator))).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


# ------------------------------------------------------------------ 基础校验
def _parse_date(value) -> date:
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except Exception:
        raise InventoryError(f"业务日期格式不正确：{value}（应为 YYYY-MM-DD）")


def _require_period(db: Session, period: str, *, need_open: bool = False) -> Period:
    p = db.scalar(select(Period).where(Period.code == period))
    if not p:
        raise InventoryError(f"会计期间 {period} 不存在")
    if need_open and p.status == "closed":
        raise InventoryError(f"期间 {period} 已结账，不能提交或取消库存单据")
    return p


def _require_leaf_account(db: Session, account_id, label: str) -> Account:
    if not account_id:
        raise InventoryError(f"{label}不能为空")
    acc = db.get(Account, account_id)
    if not acc:
        raise InventoryError(f"{label}不存在")
    if not acc.enabled:
        raise InventoryError(f"{label}「{acc.code} {acc.name}」已停用")
    if not acc.is_leaf:
        raise InventoryError(f"{label}「{acc.code} {acc.name}」是上级科目，请选明细科目")
    return acc


def _require_inventory_account(db: Session, account_id, label: str) -> Account:
    acc = _require_leaf_account(db, account_id, label)
    if acc.cat != "asset" or acc.direction != "dr":
        raise InventoryError(f"{label}「{acc.code} {acc.name}」必须是借方余额的资产类科目")
    return acc


def _default_inventory_account_id(db: Session, category: str) -> int:
    for code in DEFAULT_INVENTORY_ACCOUNTS.get(category, DEFAULT_INVENTORY_ACCOUNTS["raw"]):
        acc = db.scalar(select(Account).where(Account.code == code))
        if acc and acc.is_leaf and acc.enabled and acc.cat == "asset":
            return acc.id
    prefix = {"goods": "1405", "packaging": "1411", "consumable": "1411"}.get(category, "1403")
    acc = db.scalar(
        select(Account)
        .where(Account.code.like(prefix + ".%"), Account.is_leaf.is_(True), Account.enabled.is_(True))
        .order_by(Account.code)
    )
    if acc:
        return acc.id
    raise InventoryError("未找到默认的存货科目，请在存货档案中手工指定存货科目")


def _require_warehouse(db: Session, warehouse_id, label: str) -> Warehouse:
    if not warehouse_id:
        raise InventoryError(f"{label}不能为空")
    wh = db.get(Warehouse, warehouse_id)
    if not wh:
        raise InventoryError(f"{label}不存在")
    if not wh.enabled:
        raise InventoryError(f"{label}「{wh.name}」已停用")
    return wh


# ------------------------------------------------------------------ 存货档案
def create_item(db: Session, data: dict) -> Item:
    code = (data.get("code") or "").strip()
    name = (data.get("name") or "").strip()
    if not code or not name:
        raise InventoryError("存货编码和名称不能为空")
    if db.scalar(select(Item).where(Item.code == code)):
        raise InventoryError(f"存货编码「{code}」已存在")
    category = data.get("category") or "goods"
    if category not in ITEM_CATEGORIES:
        raise InventoryError(f"未知存货类别：{category}")
    method = data.get("valuation_method") or "moving_avg"
    if method not in VALUATION_METHODS:
        raise InventoryError(f"未知计价方法：{method}")
    inv_acc_id = data.get("inventory_account_id") or _default_inventory_account_id(db, category)
    _require_inventory_account(db, inv_acc_id, "存货科目")
    for key, label in (("income_account_id", "收入科目"), ("cost_account_id", "成本科目")):
        if data.get(key):
            _require_leaf_account(db, data[key], label)
    tax_rate = int(data.get("tax_rate") if data.get("tax_rate") is not None else 1300)
    if tax_rate < 0 or tax_rate > 10000:
        raise InventoryError("税率必须在 0~10000 万分比之间")

    item = Item(
        code=code,
        name=name,
        spec=(data.get("spec") or "").strip(),
        category=category,
        uom=(data.get("uom") or "个").strip(),
        tax_rate=tax_rate,
        valuation_method=method,
        inventory_account_id=inv_acc_id,
        income_account_id=data.get("income_account_id") or None,
        cost_account_id=data.get("cost_account_id") or None,
        enabled=bool(data.get("enabled", True)),
        remark=(data.get("remark") or "")[:200],
    )
    db.add(item)
    db.flush()
    return item


def _has_ledger(db: Session, item_id: int) -> bool:
    return bool(db.scalar(select(StockLedgerEntry.id).where(StockLedgerEntry.item_id == item_id).limit(1)))


def update_item(db: Session, item: Item, data: dict) -> Item:
    if "code" in data:
        code = (data.get("code") or "").strip()
        if not code:
            raise InventoryError("存货编码不能为空")
        dup = db.scalar(select(Item).where(Item.code == code, Item.id != item.id))
        if dup:
            raise InventoryError(f"存货编码「{code}」已存在")
        item.code = code
    if "name" in data:
        name = (data.get("name") or "").strip()
        if not name:
            raise InventoryError("存货名称不能为空")
        item.name = name
    if "spec" in data:
        item.spec = (data.get("spec") or "").strip()
    if "category" in data:
        if data["category"] not in ITEM_CATEGORIES:
            raise InventoryError(f"未知存货类别：{data['category']}")
        item.category = data["category"]
    if "uom" in data:
        item.uom = (data.get("uom") or "个").strip()
    if "tax_rate" in data and data["tax_rate"] is not None:
        tr = int(data["tax_rate"])
        if tr < 0 or tr > 10000:
            raise InventoryError("税率必须在 0~10000 万分比之间")
        item.tax_rate = tr
    if "valuation_method" in data and data["valuation_method"]:
        method = data["valuation_method"]
        if method not in VALUATION_METHODS:
            raise InventoryError(f"未知计价方法：{method}")
        if method != item.valuation_method:
            if _has_ledger(db, item.id):
                raise InventoryError("该存货已有库存流水，计价方法不能修改")
            item.valuation_method = method
    if "inventory_account_id" in data and data["inventory_account_id"]:
        _require_inventory_account(db, data["inventory_account_id"], "存货科目")
        item.inventory_account_id = data["inventory_account_id"]
    for key, label in (("income_account_id", "收入科目"), ("cost_account_id", "成本科目")):
        if key in data:
            if data[key]:
                _require_leaf_account(db, data[key], label)
                setattr(item, key, data[key])
            else:
                setattr(item, key, None)
    if "enabled" in data and data["enabled"] is not None:
        item.enabled = bool(data["enabled"])
    if "remark" in data:
        item.remark = (data.get("remark") or "")[:200]
    db.flush()
    return item


# ------------------------------------------------------------------ 仓库档案
def create_warehouse(db: Session, data: dict) -> Warehouse:
    code = (data.get("code") or "").strip()
    name = (data.get("name") or "").strip()
    if not code or not name:
        raise InventoryError("仓库编码和名称不能为空")
    if db.scalar(select(Warehouse).where(Warehouse.code == code)):
        raise InventoryError(f"仓库编码「{code}」已存在")
    kind = data.get("kind") or "normal"
    if kind not in WAREHOUSE_KINDS:
        raise InventoryError(f"未知仓库类型：{kind}")
    wh = Warehouse(
        code=code,
        name=name,
        kind=kind,
        enabled=bool(data.get("enabled", True)),
        remark=(data.get("remark") or "")[:200],
    )
    db.add(wh)
    db.flush()
    return wh


def update_warehouse(db: Session, wh: Warehouse, data: dict) -> Warehouse:
    if "code" in data:
        code = (data.get("code") or "").strip()
        if not code:
            raise InventoryError("仓库编码不能为空")
        dup = db.scalar(select(Warehouse).where(Warehouse.code == code, Warehouse.id != wh.id))
        if dup:
            raise InventoryError(f"仓库编码「{code}」已存在")
        wh.code = code
    if "name" in data:
        name = (data.get("name") or "").strip()
        if not name:
            raise InventoryError("仓库名称不能为空")
        wh.name = name
    if "kind" in data:
        if data["kind"] not in WAREHOUSE_KINDS:
            raise InventoryError(f"未知仓库类型：{data['kind']}")
        wh.kind = data["kind"]
    if "enabled" in data and data["enabled"] is not None:
        wh.enabled = bool(data["enabled"])
    if "remark" in data:
        wh.remark = (data.get("remark") or "")[:200]
    db.flush()
    return wh


# ------------------------------------------------------------------ 库存单据
def _parse_entry_lines(db: Session, purpose: str, raw_lines: list[dict]) -> list[dict]:
    if not raw_lines:
        raise InventoryError("库存单至少需要一行明细")
    prepared = []
    for idx, raw in enumerate(raw_lines, 1):
        item_id = raw.get("item_id")
        item = db.get(Item, item_id) if item_id else None
        if not item:
            raise InventoryError(f"第 {idx} 行存货不存在")
        if not item.enabled:
            raise InventoryError(f"第 {idx} 行存货「{item.code} {item.name}」已停用")
        qty = to_qty_milli(raw.get("qty"))
        amount = raw.get("amount")
        unit_cost = raw.get("unit_cost")
        lot_code = (raw.get("lot_code") or "").strip()[:60]
        if item.valuation_method in LOT_METHODS:
            if not lot_code:
                raise InventoryError(f"第 {idx} 行存货「{item.code}」采用个别计价，必须填写批次号")
        else:
            lot_code = ""

        if purpose in ("other_in", "other_out", "transfer", "purchase_in", "sales_out",
                       "purchase_return", "sales_return", "material_issue"):
            if qty <= 0:
                raise InventoryError(f"第 {idx} 行数量必须大于 0")
        elif purpose == "finished_in":
            if qty == 0:
                raise InventoryError(f"第 {idx} 行数量不能为 0（正数为成品入库，负数为在制品原料耗用）")
        elif purpose == "stocktake":
            if qty == 0:
                raise InventoryError(f"第 {idx} 行盘点数量差异不能为 0（正数为盘盈，负数为盘亏）")

        line_amount = None
        if purpose in ("other_in", "purchase_in", "sales_return"):
            if amount is not None and unit_cost is not None:
                raise InventoryError(f"第 {idx} 行金额与单价只能填写一个")
            if amount is not None:
                line_amount = _parse_entry_amount(amount, idx, "入库金额")
                if line_amount <= 0:
                    raise InventoryError(f"第 {idx} 行入库金额必须大于 0")
            elif unit_cost is not None:
                try:
                    uc = Decimal(str(unit_cost))
                except (InvalidOperation, ValueError):
                    raise InventoryError(f"第 {idx} 行单价格式不正确")
                if not uc.is_finite() or uc <= 0:
                    raise InventoryError(f"第 {idx} 行单价必须大于 0")
                line_amount = int((uc * Decimal(qty) / QTY_SCALE * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
                if line_amount <= 0:
                    raise InventoryError(f"第 {idx} 行按单价计算的金额为 0")
            else:
                raise InventoryError(f"第 {idx} 行入库必须填写金额或单价")
        elif purpose == "stocktake":
            if qty < 0:
                if amount is not None or unit_cost is not None:
                    raise InventoryError(f"第 {idx} 行盘亏成本由系统按计价方法计算，请勿填写金额或单价")
            else:
                if amount is not None and unit_cost is not None:
                    raise InventoryError(f"第 {idx} 行金额与单价只能填写一个")
                if amount is not None:
                    line_amount = _parse_entry_amount(amount, idx, "盘盈金额")
                    if line_amount <= 0:
                        raise InventoryError(f"第 {idx} 行盘盈金额必须大于 0")
                elif unit_cost is not None:
                    try:
                        uc = Decimal(str(unit_cost))
                    except (InvalidOperation, ValueError):
                        raise InventoryError(f"第 {idx} 行单价格式不正确")
                    if not uc.is_finite() or uc <= 0:
                        raise InventoryError(f"第 {idx} 行单价必须大于 0")
                    line_amount = int((uc * Decimal(qty) / QTY_SCALE * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
                    if line_amount <= 0:
                        raise InventoryError(f"第 {idx} 行按单价计算的金额为 0")
        elif purpose == "finished_in":
            if qty > 0:
                # 成品入库行：成本由制造引擎按工单归集成本计算并传入
                if amount is not None and unit_cost is not None:
                    raise InventoryError(f"第 {idx} 行金额与单价只能填写一个")
                if amount is not None:
                    line_amount = _parse_entry_amount(amount, idx, "完工入库成本")
                    if line_amount <= 0:
                        raise InventoryError(f"第 {idx} 行完工入库成本必须大于 0")
                elif unit_cost is not None:
                    raise InventoryError(f"第 {idx} 行完工入库请填写入库成本金额")
                else:
                    raise InventoryError(f"第 {idx} 行完工入库必须填写成本金额")
            else:
                if amount is not None or unit_cost is not None:
                    raise InventoryError(f"第 {idx} 行在制品耗用成本由系统按计价方法计算，请勿填写金额或单价")
        else:  # other_out / transfer / material_issue
            if amount is not None or unit_cost is not None:
                raise InventoryError(f"第 {idx} 行出库成本由系统按计价方法计算，请勿填写金额或单价")

        if line_amount is not None and abs(line_amount) > MAX_AMOUNT_CENTS:
            raise InventoryError(f"第 {idx} 行金额超出系统支持范围（单行不能超过 {MAX_AMOUNT_TEXT} 元）")

        prepared.append({
            "line_no": idx,
            "item_id": item.id,
            "qty": qty,
            "amount": line_amount,
            "lot_code": lot_code,
            "unit_price": int(raw.get("unit_price") or 0),
            "tax_rate": int(raw.get("tax_rate") or 0),
            "source_line_id": int(raw.get("source_line_id") or 0),
            "note": (raw.get("note") or "")[:200],
        })
    return prepared


def _apply_entry_fields(db: Session, entry: StockEntry, data: dict, user: dict, internal: bool = False):
    purpose = data.get("purpose") or entry.purpose
    if purpose not in PURPOSES:
        raise InventoryError(f"未知单据类型：{purpose}")
    if purpose not in SUPPORTED_PURPOSES:
        raise InventoryError(f"单据类型「{PURPOSES[purpose]}」将在后续阶段开放，当前支持：其他入库、其他出库、盘点调整、仓库调拨")
    if purpose in TRADE_PURPOSES and not internal:
        raise InventoryError(f"「{PURPOSES[purpose]}」请从购销管理模块的单据生成，不能直接新建库存单")
    if purpose in MFG_PURPOSES and not internal:
        raise InventoryError(f"「{PURPOSES[purpose]}」请从生产管理模块的工单生成，不能直接新建库存单")
    vdate = _parse_date(data.get("vdate") if data.get("vdate") is not None else entry.vdate)
    period = period_of(vdate)
    _require_period(db, period, need_open=True)

    from_id = data.get("from_warehouse_id")
    to_id = data.get("to_warehouse_id")
    single_id = data.get("warehouse_id")
    if purpose == "transfer":
        from_wh = _require_warehouse(db, from_id, "调出仓库")
        to_wh = _require_warehouse(db, to_id, "调入仓库")
        if from_wh.id == to_wh.id:
            raise InventoryError("调出仓库与调入仓库不能是同一个仓库")
        offset_id = None
    elif purpose in MFG_PURPOSES:
        from_wh = _require_warehouse(db, from_id, "出库仓库")
        to_wh = _require_warehouse(db, to_id, "入库仓库")
        if from_wh.id == to_wh.id:
            raise InventoryError("出库仓库与入库仓库不能是同一个仓库")
        offset_id = data.get("offset_account_id")
        _require_leaf_account(db, offset_id, "对方科目")
    elif purpose in ("other_out", "sales_out", "purchase_return"):
        wh = _require_warehouse(db, single_id or from_id, "出库仓库")
        from_wh, to_wh = wh, None
        offset_id = data.get("offset_account_id")
        _require_leaf_account(db, offset_id, "对方科目")
    else:  # other_in / stocktake / purchase_in / sales_return
        wh = _require_warehouse(db, single_id or to_id, "仓库")
        from_wh, to_wh = None, wh
        offset_id = data.get("offset_account_id")
        _require_leaf_account(db, offset_id, "对方科目")

    entry.purpose = purpose
    entry.vdate = vdate
    entry.period = period
    entry.from_warehouse_id = from_wh.id if from_wh else None
    entry.to_warehouse_id = to_wh.id if to_wh else None
    entry.offset_account_id = offset_id
    entry.note = (data.get("note") or "")[:200]
    if "partner_id" in data and data["partner_id"] is not None:
        entry.partner_id = data["partner_id"]
    if "source_doc_type" in data and data["source_doc_type"] is not None:
        entry.source_doc_type = data["source_doc_type"]
    if "source_doc_id" in data and data["source_doc_id"] is not None:
        entry.source_doc_id = data["source_doc_id"]
    if not entry.maker:
        entry.maker = (user or {}).get("username", "")

    if "lines" in data and data["lines"] is not None:
        lines = _parse_entry_lines(db, purpose, data.get("lines") or [])
        entry.lines.clear()
        db.flush()
        for l in lines:
            entry.lines.append(StockEntryLine(**l))
    elif entry.id is None:
        raise InventoryError("库存单至少需要一行明细")


def _gen_doc_no(db: Session, period: str) -> str:
    prefix = f"SE-{period.replace('-', '')}-"
    count = db.scalar(select(func.count()).select_from(StockEntry).where(StockEntry.period == period)) or 0
    seq = int(count) + 1
    while True:
        doc_no = f"{prefix}{seq:04d}"
        if not db.scalar(select(StockEntry.id).where(StockEntry.doc_no == doc_no)):
            return doc_no
        seq += 1


def create_entry(db: Session, data: dict, user: dict, internal: bool = False) -> StockEntry:
    purpose = data.get("purpose")
    if purpose not in PURPOSES:
        raise InventoryError(f"未知单据类型：{purpose}")
    if purpose not in SUPPORTED_PURPOSES:
        raise InventoryError(f"单据类型「{PURPOSES[purpose]}」将在后续阶段开放，当前支持：其他入库、其他出库、盘点调整、仓库调拨")
    if purpose in TRADE_PURPOSES and not internal:
        raise InventoryError(f"「{PURPOSES[purpose]}」请从购销管理模块的单据生成，不能直接新建库存单")
    if purpose in MFG_PURPOSES and not internal:
        raise InventoryError(f"「{PURPOSES[purpose]}」请从生产管理模块的工单生成，不能直接新建库存单")
    entry = StockEntry(doc_no="", status="draft", purpose=purpose or "other_in", maker=(user or {}).get("username", ""))
    _apply_entry_fields(db, entry, data, user, internal=internal)
    entry.doc_no = _gen_doc_no(db, entry.period)
    db.add(entry)
    db.flush()
    return entry


def update_entry(db: Session, entry: StockEntry, data: dict, internal: bool = False) -> StockEntry:
    if entry.status != "draft":
        raise InventoryError("只有草稿状态的库存单可以修改")
    raw = dict(data)
    purpose = raw.get("purpose") or entry.purpose
    if purpose in TRADE_PURPOSES and not internal:
        raise InventoryError("购销业务产生的库存单请在购销管理中修改对应业务单据")
    if purpose in MFG_PURPOSES and not internal:
        raise InventoryError("生产业务产生的库存单请在生产管理中修改对应业务单据")
    merged = {"purpose": purpose}
    if "vdate" in raw and raw["vdate"] is not None:
        merged["vdate"] = raw["vdate"]
    elif entry.vdate is not None:
        merged["vdate"] = entry.vdate.isoformat()
    merged["note"] = raw["note"] if "note" in raw else entry.note
    merged["offset_account_id"] = raw["offset_account_id"] if "offset_account_id" in raw else entry.offset_account_id
    if "lines" in raw and raw["lines"] is not None:
        merged["lines"] = raw["lines"]

    if purpose == "transfer":
        if "from_warehouse_id" in raw and raw["from_warehouse_id"] is not None:
            merged["from_warehouse_id"] = raw["from_warehouse_id"]
        elif entry.purpose == "transfer":
            merged["from_warehouse_id"] = entry.from_warehouse_id
        else:
            merged["from_warehouse_id"] = raw.get("warehouse_id")
        if "to_warehouse_id" in raw and raw["to_warehouse_id"] is not None:
            merged["to_warehouse_id"] = raw["to_warehouse_id"]
        elif entry.purpose == "transfer":
            merged["to_warehouse_id"] = entry.to_warehouse_id
        else:
            merged["to_warehouse_id"] = None
    elif purpose in MFG_PURPOSES:
        merged["from_warehouse_id"] = raw.get("from_warehouse_id") if raw.get("from_warehouse_id") is not None else (
            entry.from_warehouse_id if entry.purpose == purpose else None
        )
        merged["to_warehouse_id"] = raw.get("to_warehouse_id") if raw.get("to_warehouse_id") is not None else (
            entry.to_warehouse_id if entry.purpose == purpose else None
        )
    else:
        if "warehouse_id" in raw and raw["warehouse_id"] is not None:
            wh_id = raw["warehouse_id"]
        elif purpose == "other_out":
            wh_id = raw.get("from_warehouse_id")
        else:
            wh_id = raw.get("to_warehouse_id")
        if not wh_id and entry.purpose == purpose:
            wh_id = entry.from_warehouse_id if purpose == "other_out" else entry.to_warehouse_id
        merged["warehouse_id"] = wh_id
    _apply_entry_fields(db, entry, merged, {}, internal=internal)
    db.flush()
    return entry


def delete_draft(db: Session, entry: StockEntry) -> None:
    if entry.status != "draft":
        raise InventoryError("只有草稿状态的库存单可以删除")
    db.delete(entry)
    db.flush()


# ------------------------------------------------------------------ 计价重放（按存货全局重放，支持四种计价方法）
def _insufficient_error(item: Item, wh_name: str, r: StockLedgerEntry, avail_qty: int, out_qty: int) -> InventoryError:
    return InventoryError(
        f"存货「{item.code} {item.name}」在仓库「{wh_name}」{r.vdate} 库存不足："
        f"结存 {from_qty_milli(avail_qty):g}，本次出库 {from_qty_milli(out_qty):g}"
    )


def _replay_item(db: Session, item: Item, mutable_ids: set[int] | None = None) -> set[int]:
    """重放某存货的全部有效流水（跨仓库），计算成本与结存。

    返回：因本次重算导致成本变化、且关联凭证为草稿的已提交单据 ID 集合（目前仅月末一次加权平均会出现），
    由调用方在所有存货重放完成后统一同步这些草稿凭证（避免多行多存货单据同步到半成品）。
    """
    mutable = set(mutable_ids or ())
    db.flush()
    rows = db.scalars(
        select(StockLedgerEntry)
        .where(StockLedgerEntry.item_id == item.id)
        .order_by(StockLedgerEntry.vdate, StockLedgerEntry.id)
    ).all()
    se_ids = {r.stock_entry_id for r in rows if r.stock_entry_id}
    status: dict[int, str] = {}
    if se_ids:
        status = {
            eid: st
            for eid, st in db.execute(
                select(StockEntry.id, StockEntry.status).where(StockEntry.id.in_(se_ids))
            ).all()
        }
    active = [
        r for r in rows
        if not r.is_reversal and not (r.stock_entry_id and status.get(r.stock_entry_id) == "cancelled")
    ]
    if not active:
        # 全部流水均来自已取消单据 / 红冲：仅刷新展示用的结存列（应为 0）
        qty_map: dict[int, int] = {}
        amt_map: dict[int, int] = {}
        for r in rows:
            r.qty_after = qty_map.get(r.warehouse_id, 0)
            r.amount_after = amt_map.get(r.warehouse_id, 0)
        db.flush()
        return set()

    method = item.valuation_method or "moving_avg"
    if method == "monthly_avg":
        changed = _replay_monthly_item(db, item, rows, active, mutable)
    else:
        changed = _replay_chronological_item(db, item, rows, active, mutable, method)
    db.flush()
    return changed


def _replay_chronological_item(db: Session, item: Item, rows, active, mutable: set[int], method: str) -> set[int]:
    """移动加权平均 / 先进先出 / 个别计价：按 (vdate, id) 顺序一次性重放。"""
    active_ids = {r.id for r in active}
    wh_names = {w.id: w.name for w in db.scalars(select(Warehouse)).all()}
    transfer_out_by_key = {
        (r.stock_entry_id, r.line_id): r
        for r in active
        if r.purpose in ("transfer", "material_issue") and r.direction == "out"
    }
    states: dict[int, dict] = {}

    def get_state(wh_id: int) -> dict:
        if wh_id not in states:
            if method == "fifo":
                states[wh_id] = {"layers": []}
            elif method == "specific":
                states[wh_id] = {"lots": {}}
            else:
                states[wh_id] = {"qty": 0, "amount": 0}
        return states[wh_id]

    def qty_amount(wh_id: int) -> tuple[int, int]:
        st = get_state(wh_id)
        if method == "fifo":
            return sum(l["qty"] for l in st["layers"]), sum(l["amount"] for l in st["layers"])
        if method == "specific":
            return sum(v[0] for v in st["lots"].values()), sum(v[1] for v in st["lots"].values())
        return st["qty"], st["amount"]

    targets_out: dict[int, int] = {}

    for r in rows:
        wh = r.warehouse_id
        st = get_state(wh)
        if r.id not in active_ids:
            # 红冲行 / 已取消单据的原始行：仅展示，不改变有效结存
            q, a = qty_amount(wh)
            r.qty_after = q
            r.amount_after = a
            continue
        wh_name = wh_names.get(wh, str(wh))

        if r.direction == "in":
            if r.purpose in ("transfer", "material_issue"):
                out_row = transfer_out_by_key.get((r.stock_entry_id, r.line_id))
                if not out_row or out_row.id not in targets_out:
                    raise InventoryError(
                        "调拨流水数据异常：找不到对应的调出流水"
                        if r.purpose == "transfer"
                        else "生产领料流水数据异常：找不到对应的原料出库流水"
                    )
                new_amt = targets_out[out_row.id]
            else:
                new_amt = int(r.amount or 0)
            if r.id not in mutable and int(r.amount or 0) != new_amt:
                raise InventoryError(
                    "本次操作会改变已提交调拨单的入库成本，请先取消受影响的后续出库/调拨/盘点单据后再操作"
                )
            r.amount = new_amt
            r.unit_cost = unit_cost_from_amount(new_amt, r.qty) if r.qty else 0
            if method == "moving_avg":
                st["qty"] += r.qty
                st["amount"] += new_amt
            elif method == "fifo":
                st["layers"].append({"qty": r.qty, "amount": new_amt})
            else:  # specific
                lot = (r.lot_code or "").strip()
                if not lot:
                    raise InventoryError(f"存货「{item.code} {item.name}」采用个别计价，入库流水缺少批次号")
                cur = st["lots"].get(lot)
                if cur:
                    st["lots"][lot] = (cur[0] + r.qty, cur[1] + new_amt)
                else:
                    st["lots"][lot] = (r.qty, new_amt)
        else:
            out_qty = -int(r.qty)
            if out_qty <= 0:
                raise InventoryError("库存流水数据异常：出库数量必须为负数")
            if method == "moving_avg":
                if out_qty > st["qty"]:
                    raise _insufficient_error(item, wh_name, r, st["qty"], out_qty)
                if out_qty == st["qty"]:
                    out_amt = st["amount"]  # 出清时吸收尾差
                else:
                    out_amt = _round_div(st["amount"] * out_qty, st["qty"])
                st["qty"] -= out_qty
                st["amount"] -= out_amt
            elif method == "fifo":
                avail = sum(l["qty"] for l in st["layers"])
                if out_qty > avail:
                    raise _insufficient_error(item, wh_name, r, avail, out_qty)
                if out_qty == avail:
                    out_amt = sum(l["amount"] for l in st["layers"])
                    st["layers"] = []
                else:
                    remain = out_qty
                    out_amt = 0
                    new_layers = []
                    for layer in st["layers"]:
                        if remain <= 0:
                            new_layers.append(layer)
                            continue
                        if layer["qty"] <= remain:
                            remain -= layer["qty"]
                            out_amt += layer["amount"]
                        else:
                            take = remain
                            part = _round_div(layer["amount"] * take, layer["qty"])
                            out_amt += part
                            new_layers.append({"qty": layer["qty"] - take, "amount": layer["amount"] - part})
                            remain = 0
                    st["layers"] = new_layers
            else:  # specific
                lot = (r.lot_code or "").strip()
                if not lot:
                    raise InventoryError(f"存货「{item.code} {item.name}」采用个别计价，出库必须指定批次号")
                cur = st["lots"].get(lot)
                lot_qty = cur[0] if cur else 0
                if not cur or lot_qty < out_qty:
                    raise InventoryError(
                        f"存货「{item.code} {item.name}」在仓库「{wh_name}」批次「{lot}」库存不足："
                        f"批次结存 {from_qty_milli(lot_qty):g}，本次出库 {from_qty_milli(out_qty):g}"
                    )
                lq, la = cur
                if out_qty == lq:
                    out_amt = la
                    del st["lots"][lot]
                else:
                    out_amt = _round_div(la * out_qty, lq)
                    st["lots"][lot] = (lq - out_qty, la - out_amt)
            target_signed = -out_amt
            if r.id not in mutable and int(r.amount or 0) != target_signed:
                raise InventoryError(
                    f"本次操作会改变 {r.vdate} 已提交单据的出库成本，请先取消受影响的后续出库/调拨/盘点单据后再操作"
                )
            r.amount = target_signed
            r.unit_cost = unit_cost_from_amount(out_amt, out_qty)
            targets_out[r.id] = out_amt

        q, a = qty_amount(wh)
        r.qty_after = q
        r.amount_after = a
    return set()


MONTHLY_MAX_PASSES = 60


def _replay_monthly_item(db: Session, item: Item, rows, active, mutable: set[int]) -> set[int]:
    """月末一次加权平均：按期间计算「期初 + 本期全部入库」的加权单价，期间内出库成本可被重算。

    - 调拨：调出仓按调出仓当期加权单价结转；调入仓以调出成本作为本期入库参与加权。
    - 跨仓库调拨可能形成同期间循环依赖，迭代至成本稳定（最多 60 轮）。
    - 重算已有出库成本时：关联凭证为草稿 → 自动同步；已审核/已记账 → 拒绝并提示先反审核；已结账期间 → 拒绝。
    """
    wh_names = {w.id: w.name for w in db.scalars(select(Warehouse)).all()}

    # 先按时间顺序校验各仓库数量可用性（与金额计算无关）
    qty_state: dict[int, int] = {}
    for r in active:
        wh = r.warehouse_id
        q = qty_state.get(wh, 0)
        if r.direction == "in":
            q += int(r.qty)
        else:
            out_qty = -int(r.qty)
            if out_qty <= 0:
                raise InventoryError("库存流水数据异常：出库数量必须为负数")
            if out_qty > q:
                raise _insufficient_error(item, wh_names.get(wh, str(wh)), r, q, out_qty)
            q -= out_qty
        qty_state[wh] = q

    paired_out = {
        (r.stock_entry_id, r.line_id): r
        for r in active
        if r.purpose in ("transfer", "material_issue") and r.direction == "out"
    }
    periods = sorted({r.period for r in active})
    by_period = {p: [r for r in active if r.period == p] for p in periods}

    targets = {r.id: int(r.amount or 0) for r in active}
    final_targets: dict[int, int] | None = None
    for _ in range(MONTHLY_MAX_PASSES):
        new_targets: dict[int, int] = {}
        opening: dict[int, tuple[int, int]] = {}
        for p in periods:
            prows = by_period[p]
            wh_ids = {r.warehouse_id for r in prows}
            total_in_qty: dict[int, int] = {}
            total_in_amt: dict[int, int] = {}
            total_out_qty: dict[int, int] = {}
            last_out: dict[int, StockLedgerEntry] = {}
            for r in prows:
                wh = r.warehouse_id
                if r.direction == "in":
                    total_in_qty[wh] = total_in_qty.get(wh, 0) + int(r.qty)
                    if r.purpose in ("transfer", "material_issue"):
                        out_r = paired_out.get((r.stock_entry_id, r.line_id))
                        if not out_r:
                            raise InventoryError("调拨/领料流水数据异常：找不到对应的出库流水")
                        in_amt = -targets.get(out_r.id, 0)
                    else:
                        in_amt = int(r.amount or 0)
                    total_in_amt[wh] = total_in_amt.get(wh, 0) + in_amt
                else:
                    total_out_qty[wh] = total_out_qty.get(wh, 0) - int(r.qty)
                    last_out[wh] = r
            avail_qty: dict[int, int] = {}
            avail_amt: dict[int, int] = {}
            end_qty: dict[int, int] = {}
            for wh in wh_ids:
                oq, oa = opening.get(wh, (0, 0))
                avail_qty[wh] = oq + total_in_qty.get(wh, 0)
                avail_amt[wh] = oa + total_in_amt.get(wh, 0)
                end_qty[wh] = avail_qty[wh] - total_out_qty.get(wh, 0)

            out_sum: dict[int, int] = {wh: 0 for wh in wh_ids}
            for r in prows:
                wh = r.warehouse_id
                if r.direction == "in":
                    if r.purpose in ("transfer", "material_issue"):
                        out_r = paired_out.get((r.stock_entry_id, r.line_id))
                        new_targets[r.id] = -targets.get(out_r.id, 0)
                    else:
                        new_targets[r.id] = int(r.amount or 0)
                else:
                    out_qty = -int(r.qty)
                    den = avail_qty[wh]
                    num = avail_amt[wh]
                    if den <= 0:
                        raise InventoryError("库存流水数据异常：月末一次加权可用数量为 0")
                    if end_qty[wh] == 0 and last_out.get(wh) is not None and r.id == last_out[wh].id:
                        amt = num - out_sum[wh]  # 期末清零时由最后一笔出库吸收尾差
                    else:
                        amt = _round_div(num * out_qty, den)
                    remain = num - out_sum[wh]
                    if amt > remain:
                        amt = remain if remain > 0 else 0
                    if amt < 0:
                        amt = 0
                    new_targets[r.id] = -amt
                    out_sum[wh] += amt
            for wh in wh_ids:
                opening[wh] = (end_qty[wh], avail_amt[wh] - out_sum[wh])
        if new_targets == targets:
            final_targets = new_targets
            break
        targets = new_targets
    if final_targets is None:
        raise InventoryError("月末一次加权平均成本在仓库间调拨中存在循环依赖，无法收敛，请调整同期间调拨顺序")

    closed_periods = set(
        db.scalars(
            select(Period.code).where(Period.code.in_(periods), Period.status == "closed")
        ).all()
    )
    changed_entries: set[int] = set()
    entry_cache: dict[int, StockEntry | None] = {}
    for r in active:
        new_amt = final_targets[r.id]
        old_amt = int(r.amount or 0)
        if r.id not in mutable and new_amt != old_amt:
            if r.period in closed_periods:
                raise InventoryError(f"期间 {r.period} 已结账，不能重算该期间存货成本")
            if r.purpose != "transfer":
                eid = r.stock_entry_id
                if eid and eid not in entry_cache:
                    entry_cache[eid] = db.get(StockEntry, eid)
                e = entry_cache.get(eid) if eid else None
                if e:
                    v = db.get(Voucher, e.voucher_id) if e.voucher_id else None
                    if v and v.status in BOOKED_STATUSES:
                        raise InventoryError(
                            f"本次操作会按月末一次加权平均重算 {r.vdate} 的出库成本，"
                            f"需先反审核凭证 {v.word}-{v.seq:04d} 后再操作"
                        )
                    changed_entries.add(e.id)
        r.amount = new_amt
        qty_for_cost = -int(r.qty) if r.direction == "out" else int(r.qty)
        r.unit_cost = unit_cost_from_amount(abs(new_amt), qty_for_cost) if qty_for_cost else 0

    # 刷新展示用的结存列（含红冲/已取消行，按其发生时的有效状态展示）
    active_ids = {r.id for r in active}
    qty_map: dict[int, int] = {}
    amt_map: dict[int, int] = {}
    for r in rows:
        if r.id in active_ids:
            qty_map[r.warehouse_id] = qty_map.get(r.warehouse_id, 0) + int(r.qty)
            amt_map[r.warehouse_id] = amt_map.get(r.warehouse_id, 0) + int(r.amount or 0)
        r.qty_after = qty_map.get(r.warehouse_id, 0)
        r.amount_after = amt_map.get(r.warehouse_id, 0)
    return changed_entries


def _latest_balance(db: Session, item_id: int, warehouse_id: int, on_or_before: date) -> tuple[int, int]:
    """取 on_or_before 当日及之前最后一笔流水的结存（用于盘盈按结存均价计价）。"""
    db.flush()
    row = db.scalar(
        select(StockLedgerEntry)
        .where(
            StockLedgerEntry.item_id == item_id,
            StockLedgerEntry.warehouse_id == warehouse_id,
            StockLedgerEntry.vdate <= on_or_before,
        )
        .order_by(StockLedgerEntry.vdate.desc(), StockLedgerEntry.id.desc())
        .limit(1)
    )
    if not row:
        return 0, 0
    return int(row.qty_after or 0), int(row.amount_after or 0)


def _next_voucher_seq(db: Session, period: str, word: str = "记") -> int:
    m = db.scalar(select(func.max(Voucher.seq)).where(Voucher.period == period, Voucher.word == word))
    return int(m or 0) + 1


def _build_stock_voucher_lines(db: Session, entry: StockEntry, effects: list[dict]) -> list[dict]:
    """根据库存单据实际成本组装凭证分录（存货行 + 对方科目行），并做借贷平衡校验。"""
    lines: list[dict] = []
    offset_debit = 0
    offset_credit = 0
    for eff in effects:
        amount = int(eff["amount"])
        if amount <= 0:
            continue
        item = eff["item"]
        inv_acc = _require_inventory_account(db, item.inventory_account_id, f"存货「{item.code}」的存货科目")
        summary = f"{PURPOSES.get(entry.purpose, entry.purpose)} {item.code} {item.name}"
        if eff["direction"] == "in":
            lines.append({
                "account_id": inv_acc.id, "debit": amount, "credit": 0, "summary": summary,
                "qty": abs(int(eff.get("qty", 0))), "price": int(eff.get("price", 0)),
            })
            offset_credit += amount
        else:
            lines.append({
                "account_id": inv_acc.id, "debit": 0, "credit": amount, "summary": summary,
                "qty": abs(int(eff.get("qty", 0))), "price": int(eff.get("price", 0)),
            })
            offset_debit += amount
    if not lines:
        return []
    offset_acc = _require_leaf_account(db, entry.offset_account_id, "对方科目")
    aux_type, aux_name = _partner_aux(db, offset_acc, entry.partner_id)
    offset_summary = f"库存单 {entry.doc_no} {PURPOSES.get(entry.purpose, entry.purpose)}"
    if aux_name:
        offset_summary += f" {aux_name}"
    if offset_debit > 0:
        lines.append({"account_id": offset_acc.id, "debit": offset_debit, "credit": 0, "summary": offset_summary,
                      "aux_type": aux_type, "aux_name": aux_name})
    if offset_credit > 0:
        lines.append({"account_id": offset_acc.id, "debit": 0, "credit": offset_credit, "summary": offset_summary,
                      "aux_type": aux_type, "aux_name": aux_name})

    payload = [{"account_id": x["account_id"], "debit": x["debit"], "credit": x["credit"]} for x in lines]
    ok, msg = calc.validate_voucher_lines(payload)
    if not ok:
        raise InventoryError(f"生成凭证失败：{msg}")
    return lines


def _partner_aux(db: Session, account: Account, partner_id) -> tuple[str, str]:
    """对方科目是往来科目且库存单挂了往来单位时，返回凭证行辅助核算（类型, 名称）。"""
    if not partner_id:
        return "", ""
    from .models import Partner
    from .partner import PARTNER_ACCOUNTS, _match_account

    root = _match_account(account.code)
    if not root:
        return "", ""
    partner = db.get(Partner, partner_id)
    ptype = PARTNER_ACCOUNTS[root][0]
    if partner and partner.ptype == ptype:
        return ptype, partner.name
    return "", ""


def _write_voucher_lines(v: Voucher, lines: list[dict]):
    for i, x in enumerate(lines, 1):
        v.lines.append(VoucherLine(
            line_no=i,
            summary=x.get("summary", "")[:200],
            account_id=x["account_id"],
            debit=x["debit"],
            credit=x["credit"],
            aux_type=x.get("aux_type", "") or "",
            aux_name=x.get("aux_name", "") or "",
            qty=int(x.get("qty", 0)),
            price=int(x.get("price", 0)),
            tax_rate=int(x.get("tax_rate") or 0),
        ))


def _create_stock_voucher(db: Session, entry: StockEntry, effects: list[dict], user: dict) -> Voucher | None:
    """根据库存单据实际成本生成凭证草稿。"""
    lines = _build_stock_voucher_lines(db, entry, effects)
    if not lines:
        return None
    v = Voucher(
        period=entry.period,
        vdate=entry.vdate,
        word="记",
        seq=_next_voucher_seq(db, entry.period, "记"),
        status="draft",
        note=(f"库存单 {entry.doc_no} {PURPOSES.get(entry.purpose, entry.purpose)}")[:200],
        maker=(user or {}).get("username", ""),
        source="stock",
        source_doc_type="stock_entry",
        source_doc_id=entry.id,
    )
    db.add(v)
    db.flush()
    _write_voucher_lines(v, lines)
    db.flush()
    return v


def _entry_effects(db: Session, entry: StockEntry) -> list[dict]:
    """从库存流水读取某已提交单据各行的实际成本，用于生成/重算凭证分录。"""
    rows = db.scalars(
        select(StockLedgerEntry)
        .where(StockLedgerEntry.stock_entry_id == entry.id, StockLedgerEntry.is_reversal.is_(False))
        .order_by(StockLedgerEntry.id)
    ).all()
    by_line: dict[int, dict] = {}
    for r in rows:
        # 制造单据的分录只取「存货 ↔ 生产成本」一侧：
        # 生产领料取原料仓出库行（借生产成本 / 贷原材料），在制品仓入库只是内部流转；
        # 完工入库取成品入库行（借库存商品 / 贷生产成本），在制品仓耗用原料出库不单独进凭证。
        if entry.purpose == "material_issue" and r.direction != "out":
            continue
        if entry.purpose == "finished_in" and r.direction != "in":
            continue
        if r.direction == "in":
            by_line[r.line_id] = {"direction": "in", "qty": int(r.qty), "amount": int(r.amount or 0)}
        else:
            by_line[r.line_id] = {"direction": "out", "qty": -int(r.qty), "amount": -int(r.amount or 0)}
    effects: list[dict] = []
    for line in entry.lines:
        rec = by_line.get(line.id)
        if not rec or rec["amount"] <= 0:
            continue
        item = db.get(Item, line.item_id)
        if not item:
            continue
        effects.append({
            "item": item, "direction": rec["direction"], "amount": rec["amount"], "qty": rec["qty"],
            "price": unit_price_cents(rec["amount"], rec["qty"]),
        })
    return effects


def _sync_stock_voucher(db: Session, entry: StockEntry) -> None:
    """月末一次加权重算后：若关联凭证仍为草稿，按最新流水金额重建其分录（凭证号不变）。"""
    v = entry_linked_voucher(db, entry)
    if not v or v.status != "draft":
        return
    effects = _entry_effects(db, entry)
    lines = _build_stock_voucher_lines(db, entry, effects)
    if not lines:
        return
    v.lines.clear()
    db.flush()
    _write_voucher_lines(v, lines)
    db.flush()


def submit_entry(db: Session, entry: StockEntry, user: dict) -> StockEntry:
    """提交库存单：校验期间 → 写流水并重放 → 生成凭证草稿。"""
    db.flush()
    if entry.status != "draft":
        raise InventoryError("只有草稿状态的库存单可以提交")
    _require_period(db, entry.period, need_open=True)
    if entry.period != period_of(entry.vdate):
        raise InventoryError("单据期间与业务日期不一致")
    if not entry.lines:
        raise InventoryError("库存单没有明细行，不能提交")
    purpose = entry.purpose
    if purpose not in SUPPORTED_PURPOSES:
        raise InventoryError(f"单据类型「{PURPOSES.get(purpose, purpose)}」尚未开放")

    from_wh = db.get(Warehouse, entry.from_warehouse_id) if entry.from_warehouse_id else None
    to_wh = db.get(Warehouse, entry.to_warehouse_id) if entry.to_warehouse_id else None
    if purpose == "transfer":
        if not from_wh or not to_wh:
            raise InventoryError("调拨单必须指定调出仓库和调入仓库")
        if from_wh.id == to_wh.id:
            raise InventoryError("调出仓库与调入仓库不能是同一个仓库")
    elif purpose in MFG_PURPOSES:
        if not from_wh or not to_wh:
            raise InventoryError(f"{PURPOSES[purpose]}单必须指定出库仓库和入库仓库")
        if from_wh.id == to_wh.id:
            raise InventoryError(f"{PURPOSES[purpose]}单的出库仓库与入库仓库不能是同一个仓库")
        _require_leaf_account(db, entry.offset_account_id, "对方科目")
    elif purpose in ("other_out", "sales_out", "purchase_return"):
        if not from_wh:
            raise InventoryError(f"{PURPOSES[purpose]}单缺少出库仓库")
        _require_leaf_account(db, entry.offset_account_id, "对方科目")
    else:
        if not to_wh:
            raise InventoryError(f"{PURPOSES[purpose]}单缺少仓库")
        _require_leaf_account(db, entry.offset_account_id, "对方科目")

    username = (user or {}).get("username", "")
    new_row_ids: set[int] = set()
    changed_entry_ids: set[int] = set()

    for line in entry.lines:
        item = db.get(Item, line.item_id)
        if not item:
            raise InventoryError(f"第 {line.line_no} 行存货不存在")
        if item.valuation_method not in SUPPORTED_VALUATION_METHODS:
            raise InventoryError(
                f"存货「{item.code} {item.name}」的计价方法「{VALUATION_METHODS.get(item.valuation_method, item.valuation_method)}」尚未开放"
            )
        _require_inventory_account(db, item.inventory_account_id, f"存货「{item.code}」的存货科目")
        lot_code = (line.lot_code or "").strip()
        if item.valuation_method in LOT_METHODS and not lot_code:
            raise InventoryError(f"第 {line.line_no} 行存货「{item.code}」采用个别计价，必须填写批次号")
        if item.valuation_method not in LOT_METHODS:
            lot_code = ""
        base = dict(
            item_id=item.id, vdate=entry.vdate, period=entry.period, purpose=purpose,
            stock_entry_id=entry.id, line_id=line.id, line_no=line.line_no, created_by=username,
            lot_code=lot_code,
        )

        if purpose in ("other_in", "purchase_in", "sales_return"):
            if line.qty <= 0:
                raise InventoryError(f"第 {line.line_no} 行入库数量必须大于 0")
            if line.amount is None or line.amount <= 0:
                raise InventoryError(f"第 {line.line_no} 行入库金额必须大于 0")
            row = StockLedgerEntry(
                **base, warehouse_id=to_wh.id, direction="in", qty=line.qty, amount=line.amount,
                unit_cost=unit_cost_from_amount(line.amount, line.qty),
            )
            db.add(row)
            db.flush()
            new_row_ids.add(row.id)

        elif purpose in ("other_out", "sales_out", "purchase_return"):
            if line.qty <= 0:
                raise InventoryError(f"第 {line.line_no} 行出库数量必须大于 0")
            row = StockLedgerEntry(**base, warehouse_id=from_wh.id, direction="out", qty=-line.qty, amount=0)
            db.add(row)
            db.flush()
            new_row_ids.add(row.id)

        elif purpose == "stocktake":
            if line.qty == 0:
                raise InventoryError(f"第 {line.line_no} 行盘点数量差异不能为 0")
            if line.qty > 0:
                amount = line.amount
                if amount is None:
                    cur_qty, cur_amount = _latest_balance(db, item.id, to_wh.id, entry.vdate)
                    if cur_qty <= 0:
                        raise InventoryError(f"第 {line.line_no} 行盘盈时无当前结存均价，请填写盘盈金额")
                    amount = _round_div(cur_amount * line.qty, cur_qty)
                    if amount <= 0:
                        raise InventoryError(f"第 {line.line_no} 行按结存均价计算的盘盈金额为 0，请手工填写盘盈金额")
                row = StockLedgerEntry(
                    **base, warehouse_id=to_wh.id, direction="in", qty=line.qty, amount=amount,
                    unit_cost=unit_cost_from_amount(amount, line.qty),
                )
                db.add(row)
                db.flush()
                new_row_ids.add(row.id)
            else:
                row = StockLedgerEntry(**base, warehouse_id=to_wh.id, direction="out", qty=line.qty, amount=0)
                db.add(row)
                db.flush()
                new_row_ids.add(row.id)

        elif purpose == "transfer":
            if line.qty <= 0:
                raise InventoryError(f"第 {line.line_no} 行调拨数量必须大于 0")
            out_row = StockLedgerEntry(
                **base, warehouse_id=from_wh.id, direction="out", qty=-line.qty, amount=0
            )
            db.add(out_row)
            db.flush()
            in_row = StockLedgerEntry(
                **base, warehouse_id=to_wh.id, direction="in", qty=line.qty, amount=0,
            )
            db.add(in_row)
            db.flush()
            new_row_ids.add(out_row.id)
            new_row_ids.add(in_row.id)

        elif purpose == "material_issue":
            if line.qty <= 0:
                raise InventoryError(f"第 {line.line_no} 行领料数量必须大于 0")
            out_row = StockLedgerEntry(
                **base, warehouse_id=from_wh.id, direction="out", qty=-line.qty, amount=0
            )
            db.add(out_row)
            db.flush()
            in_row = StockLedgerEntry(
                **base, warehouse_id=to_wh.id, direction="in", qty=line.qty, amount=0,
            )
            db.add(in_row)
            db.flush()
            new_row_ids.add(out_row.id)
            new_row_ids.add(in_row.id)

        elif purpose == "finished_in":
            if line.qty == 0:
                raise InventoryError(f"第 {line.line_no} 行完工入库数量不能为 0")
            if line.qty > 0:
                if line.amount is None or line.amount <= 0:
                    raise InventoryError(f"第 {line.line_no} 行完工入库成本必须大于 0")
                row = StockLedgerEntry(
                    **base, warehouse_id=to_wh.id, direction="in", qty=line.qty, amount=line.amount,
                    unit_cost=unit_cost_from_amount(line.amount, line.qty),
                )
            else:
                row = StockLedgerEntry(
                    **base, warehouse_id=from_wh.id, direction="out", qty=line.qty, amount=0
                )
            db.add(row)
            db.flush()
            new_row_ids.add(row.id)

        # 每写入一行即按存货全局重放（单调价方法下为增量计算；月末一次加权平均会重算同期间成本）
        changed_entry_ids |= _replay_item(db, item, new_row_ids)

    for eid in changed_entry_ids:
        if eid == entry.id:
            continue
        other = db.get(StockEntry, eid)
        if other:
            _sync_stock_voucher(db, other)

    voucher = None
    if purpose != "transfer":
        effects = _entry_effects(db, entry)
        voucher = _create_stock_voucher(db, entry, effects, user)
        if voucher:
            entry.voucher_id = voucher.id

    entry.status = "submitted"
    entry.submitted_at = datetime.now()
    db.flush()
    return entry


def cancel_entry(db: Session, entry: StockEntry, user: dict) -> StockEntry:
    """取消已提交库存单：先检查关联凭证，再追加反向流水并重放。"""
    db.flush()
    if entry.status != "submitted":
        raise InventoryError("只有已提交的库存单可以取消")
    _require_period(db, entry.period, need_open=True)

    if entry.voucher_id:
        v = db.get(Voucher, entry.voucher_id)
        if v and v.status in BOOKED_STATUSES:
            raise InventoryError("关联凭证已审核/已记账，请先在凭证页反审核该凭证，再取消库存单")
        if v and v.status == "draft":
            v.status = "void"

    username = (user or {}).get("username", "")
    rows = db.scalars(
        select(StockLedgerEntry)
        .where(StockLedgerEntry.stock_entry_id == entry.id, StockLedgerEntry.is_reversal.is_(False))
        .order_by(StockLedgerEntry.id)
    ).all()
    if not rows:
        raise InventoryError("库存单没有对应的库存流水，无法取消")

    pairs: list[tuple[int, int]] = []
    rev_ids: set[int] = set()
    for r in rows:
        rev = StockLedgerEntry(
            item_id=r.item_id,
            warehouse_id=r.warehouse_id,
            vdate=entry.vdate,
            period=entry.period,
            direction="out" if r.direction == "in" else "in",
            purpose=r.purpose,
            qty=-r.qty,
            unit_cost=r.unit_cost,
            amount=-r.amount,
            lot_code=r.lot_code or "",
            stock_entry_id=entry.id,
            line_id=r.line_id,
            line_no=r.line_no,
            is_reversal=True,
            reverses_id=r.id,
            created_by=username,
        )
        db.add(rev)
        db.flush()
        rev_ids.add(rev.id)
        key = (r.item_id, r.warehouse_id)
        if key not in pairs:
            pairs.append(key)

    # 先标记取消再重放：已取消单据的原始行与红冲行对计价透明（类似 ERPNext is_cancelled 行不参与估值）
    entry.status = "cancelled"
    entry.cancelled_at = datetime.now()
    db.flush()

    changed_entry_ids: set[int] = set()
    item_ids = list(dict.fromkeys(item_id for item_id, _wh_id in pairs))
    for item_id in item_ids:
        item = db.get(Item, item_id)
        if item:
            changed_entry_ids |= _replay_item(db, item, rev_ids)
    for eid in changed_entry_ids:
        if eid == entry.id:
            continue
        other = db.get(StockEntry, eid)
        if other:
            _sync_stock_voucher(db, other)

    db.flush()
    return entry


def entry_linked_voucher(db: Session, entry: StockEntry) -> Voucher | None:
    if entry.voucher_id:
        return db.get(Voucher, entry.voucher_id)
    return db.scalar(
        select(Voucher).where(
            Voucher.source_doc_type == "stock_entry", Voucher.source_doc_id == entry.id
        )
    )


# ------------------------------------------------------------------ 报表
def balances(db: Session, period: str) -> dict:
    """期间末各存货×仓库结存（数量金额式）。"""
    rows = db.scalars(
        select(StockLedgerEntry)
        .where(StockLedgerEntry.period <= period)
        .order_by(StockLedgerEntry.item_id, StockLedgerEntry.warehouse_id, StockLedgerEntry.vdate, StockLedgerEntry.id)
    ).all()
    last: dict[tuple[int, int], StockLedgerEntry] = {}
    for r in rows:
        last[(r.item_id, r.warehouse_id)] = r
    items = {i.id: i for i in db.scalars(select(Item)).all()}
    whs = {w.id: w for w in db.scalars(select(Warehouse)).all()}
    out = []
    for (item_id, wh_id), r in last.items():
        if not r.qty_after and not r.amount_after:
            continue
        item = items.get(item_id)
        wh = whs.get(wh_id)
        if not item or not wh:
            continue
        out.append({
            "item_id": item.id,
            "item_code": item.code,
            "item_name": item.name,
            "uom": item.uom,
            "warehouse_id": wh.id,
            "warehouse_name": wh.name,
            "qty_milli": int(r.qty_after or 0),
            "amount_cents": int(r.amount_after or 0),
            "unit_cost": r.unit_cost or unit_cost_from_amount(int(r.amount_after or 0), int(r.qty_after or 0)),
        })
    out.sort(key=lambda x: (x["item_code"], x["warehouse_name"]))
    return {
        "period": period,
        "rows": out,
        "total_qty_milli": sum(x["qty_milli"] for x in out),
        "total_amount_cents": sum(x["amount_cents"] for x in out),
    }


def ledger_report(db: Session, item_id: int, warehouse_id: int, period_from: str, period_to: str) -> dict:
    """存货×仓库 数量金额式明细账。"""
    item = db.get(Item, item_id)
    if not item:
        raise InventoryError("存货不存在")
    wh = db.get(Warehouse, warehouse_id)
    if not wh:
        raise InventoryError("仓库不存在")
    if not period_from or not period_to:
        raise InventoryError("请指定起止期间")
    if period_from > period_to:
        raise InventoryError("起始期间不能晚于结束期间")
    opening = db.scalar(
        select(StockLedgerEntry)
        .where(
            StockLedgerEntry.item_id == item.id,
            StockLedgerEntry.warehouse_id == wh.id,
            StockLedgerEntry.period < period_from,
        )
        .order_by(StockLedgerEntry.vdate.desc(), StockLedgerEntry.id.desc())
        .limit(1)
    )
    open_qty = int(opening.qty_after or 0) if opening else 0
    open_amount = int(opening.amount_after or 0) if opening else 0

    rows = db.scalars(
        select(StockLedgerEntry)
        .where(
            StockLedgerEntry.item_id == item.id,
            StockLedgerEntry.warehouse_id == wh.id,
            StockLedgerEntry.period >= period_from,
            StockLedgerEntry.period <= period_to,
        )
        .order_by(StockLedgerEntry.vdate, StockLedgerEntry.id)
    ).all()

    entry_ids = {r.stock_entry_id for r in rows if r.stock_entry_id}
    entries = {}
    if entry_ids:
        entries = {e.id: e for e in db.scalars(select(StockEntry).where(StockEntry.id.in_(entry_ids))).all()}

    out_rows = []
    in_qty = out_qty = in_amount = out_amount = 0
    for r in rows:
        e = entries.get(r.stock_entry_id)
        # 已取消单据的原始行与红冲行仍展示但抵消；统计口径 = 全部行代数和（无影响）
        if r.qty >= 0:
            in_qty += r.qty
            in_amount += r.amount
        else:
            out_qty += -r.qty
            out_amount += -r.amount
        label = PURPOSES.get(r.purpose, r.purpose)
        if r.is_reversal:
            label += "（红冲）"
        elif e and e.status == "cancelled":
            label += "（已取消）"
        out_rows.append({
            "id": r.id,
            "vdate": r.vdate.isoformat(),
            "period": r.period,
            "doc_no": e.doc_no if e else "",
            "entry_status": e.status if e else "",
            "purpose": r.purpose,
            "purpose_label": label,
            "direction": r.direction,
            "is_reversal": bool(r.is_reversal),
            "lot_code": r.lot_code or "",
            "qty_milli": int(r.qty),
            "unit_cost": int(r.unit_cost or 0),
            "amount_cents": int(r.amount),
            "qty_after_milli": int(r.qty_after or 0),
            "amount_after_cents": int(r.amount_after or 0),
        })
    return {
        "item": {
            "id": item.id, "code": item.code, "name": item.name, "uom": item.uom,
            "valuation_method": item.valuation_method,
            "valuation_method_label": VALUATION_METHODS.get(item.valuation_method, item.valuation_method),
        },
        "warehouse": {"id": wh.id, "code": wh.code, "name": wh.name},
        "period_from": period_from,
        "period_to": period_to,
        "opening_qty_milli": open_qty,
        "opening_amount_cents": open_amount,
        "rows": out_rows,
        "in_qty_milli": in_qty,
        "in_amount_cents": in_amount,
        "out_qty_milli": out_qty,
        "out_amount_cents": out_amount,
        "closing_qty_milli": open_qty + in_qty - out_qty,
        "closing_amount_cents": open_amount + in_amount - out_amount,
    }


def lots_balance(db: Session, item_id: int, warehouse_id: int | None = None) -> dict:
    """个别计价存货的批次结存（按仓库 + 批次汇总流水；已取消单据与其红冲行相抵）。"""
    item = db.get(Item, item_id)
    if not item:
        raise InventoryError("存货不存在")
    stmt = (
        select(
            StockLedgerEntry.warehouse_id,
            StockLedgerEntry.lot_code,
            func.coalesce(func.sum(StockLedgerEntry.qty), 0),
            func.coalesce(func.sum(StockLedgerEntry.amount), 0),
        )
        .where(StockLedgerEntry.item_id == item.id, StockLedgerEntry.lot_code != "")
        .group_by(StockLedgerEntry.warehouse_id, StockLedgerEntry.lot_code)
    )
    if warehouse_id:
        stmt = stmt.where(StockLedgerEntry.warehouse_id == warehouse_id)
    whs = {w.id: w for w in db.scalars(select(Warehouse)).all()}
    out = []
    for wh_id, lot_code, q, a in db.execute(stmt).all():
        q = int(q or 0)
        a = int(a or 0)
        if q == 0 and a == 0:
            continue
        wh = whs.get(wh_id)
        out.append({
            "warehouse_id": wh_id,
            "warehouse_name": wh.name if wh else str(wh_id),
            "lot_code": lot_code,
            "qty_milli": q,
            "amount_cents": a,
            "unit_cost": unit_cost_from_amount(a, q) if q else 0,
        })
    out.sort(key=lambda x: (x["warehouse_name"], x["lot_code"]))
    return {"item_id": item.id, "lot_method": item.valuation_method in LOT_METHODS, "rows": out}


def reconcile(db: Session, period: str) -> dict:
    """存货台账（SLE）与总账存货科目余额勾稽。

    P4 起在制品仓（warehouse.kind='wip'）只是制造领料/完工的中间流转仓，
    其原料价值在总账中计入 4001 生产成本而非存货科目，因此不纳入存货科目勾稽；
    其台账余额单独通过 `wip_stock_cents` 返回供报表参考。
    """
    p = db.scalar(select(Period).where(Period.code == period))
    if not p:
        raise InventoryError(f"会计期间 {period} 不存在")
    wip_ids = select(Warehouse.id).where(Warehouse.kind == "wip")
    rows = db.execute(
        select(
            StockLedgerEntry.item_id,
            func.coalesce(func.sum(StockLedgerEntry.qty), 0),
            func.coalesce(func.sum(StockLedgerEntry.amount), 0),
        )
        .where(StockLedgerEntry.period <= period, StockLedgerEntry.warehouse_id.notin_(wip_ids))
        .group_by(StockLedgerEntry.item_id)
    ).all()
    wip_stock = db.scalar(
        select(func.coalesce(func.sum(StockLedgerEntry.amount), 0))
        .where(StockLedgerEntry.period <= period, StockLedgerEntry.warehouse_id.in_(wip_ids))
    ) or 0
    items = {i.id: i for i in db.scalars(select(Item)).all()}
    stock_by_account: dict[int, int] = {}
    for item_id, _qty, amount in rows:
        item = items.get(item_id)
        if not item or not item.inventory_account_id:
            continue
        stock_by_account[item.inventory_account_id] = stock_by_account.get(item.inventory_account_id, 0) + int(amount or 0)

    book = calc.Book(db, period)
    out_rows = []
    total_stock = total_ledger = 0
    ok = True
    for acc_id in sorted(stock_by_account.keys(), key=lambda aid: book.accounts[aid].code if aid in book.accounts else ""):
        acc = book.accounts.get(acc_id)
        if not acc:
            continue
        stock_amt = stock_by_account[acc_id]
        ledger_amt = book.sum_codes("end", [acc.code])
        diff = stock_amt - ledger_amt
        total_stock += stock_amt
        total_ledger += ledger_amt
        if diff != 0:
            ok = False
        out_rows.append({
            "account_id": acc.id,
            "code": acc.code,
            "name": acc.name,
            "stock_amount_cents": stock_amt,
            "ledger_amount_cents": ledger_amt,
            "diff_cents": diff,
        })
    return {
        "period": period,
        "ok": ok and total_stock == total_ledger,
        "rows": out_rows,
        "total_stock_cents": total_stock,
        "total_ledger_cents": total_ledger,
        "diff_cents": total_stock - total_ledger,
        "wip_stock_cents": int(wip_stock or 0),
    }