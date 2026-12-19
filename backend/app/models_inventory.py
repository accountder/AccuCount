"""库存域数据模型：存货、仓库、库存单据、库存流水。

设计要点（见 docs/architecture/architecture.md）：
- 金额整数「分」；数量整数 ×1000；单位成本整数 ×10000 元（万分之一元）。
- stock_ledger_entry 只追加：取消/红冲通过反向行实现，不改历史行。
- 库存单据 draft / submitted / cancelled，提交生成一张关联凭证草稿。
"""
from datetime import datetime, date

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


class Item(Base):
    """存货档案。"""

    __tablename__ = "item"
    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(30), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(120))
    spec: Mapped[str] = mapped_column(String(120), default="")
    # raw 原材料 / goods 库存商品 / packaging 包装物 / consumable 周转材料 / other 其他
    category: Mapped[str] = mapped_column(String(20), default="goods")
    uom: Mapped[str] = mapped_column(String(20), default="个")
    # 税率（万分比，1300 = 13%）
    tax_rate: Mapped[int] = mapped_column(Integer, default=1300)
    # 计价方法：moving_avg / fifo / monthly_avg / specific（四种均已开放）
    valuation_method: Mapped[str] = mapped_column(String(20), default="moving_avg")
    inventory_account_id: Mapped[int] = mapped_column(ForeignKey("account.id"), nullable=True)
    income_account_id: Mapped[int] = mapped_column(ForeignKey("account.id"), nullable=True)
    cost_account_id: Mapped[int] = mapped_column(ForeignKey("account.id"), nullable=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    remark: Mapped[str] = mapped_column(String(200), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)

    inventory_account = relationship("Account", foreign_keys=[inventory_account_id])


class Warehouse(Base):
    """仓库档案。"""

    __tablename__ = "warehouse"
    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(30), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(120))
    # normal 普通仓 / wip 在制品仓 / consignment 委外仓
    kind: Mapped[str] = mapped_column(String(20), default="normal")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    remark: Mapped[str] = mapped_column(String(200), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


class StockEntry(Base):
    """库存单据（其他入库 / 其他出库 / 盘点调整 / 仓库调拨，后续扩展采购、销售、生产）。"""

    __tablename__ = "stock_entry"
    id: Mapped[int] = mapped_column(primary_key=True)
    doc_no: Mapped[str] = mapped_column(String(30), unique=True, index=True)
    purpose: Mapped[str] = mapped_column(String(30), index=True)
    vdate: Mapped[date] = mapped_column(Date, index=True)
    period: Mapped[str] = mapped_column(String(7), index=True)
    from_warehouse_id: Mapped[int] = mapped_column(ForeignKey("warehouse.id"), nullable=True)
    to_warehouse_id: Mapped[int] = mapped_column(ForeignKey("warehouse.id"), nullable=True)
    offset_account_id: Mapped[int] = mapped_column(ForeignKey("account.id"), nullable=True)
    # 购销业务关联的往来单位（采购入库/退货的应付账款辅助核算用）
    partner_id: Mapped[int] = mapped_column(ForeignKey("partner.id"), nullable=True, index=True)
    # 来源上游单据（如采购订单 / 销售订单），用于单据链追溯
    source_doc_type: Mapped[str] = mapped_column(String(30), default="")
    source_doc_id: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(12), default="draft", index=True)  # draft / submitted / cancelled
    note: Mapped[str] = mapped_column(String(200), default="")
    maker: Mapped[str] = mapped_column(String(40), default="")
    voucher_id: Mapped[int] = mapped_column(ForeignKey("voucher.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now, onupdate=datetime.now)
    submitted_at: Mapped[datetime] = mapped_column(DateTime, nullable=True)
    cancelled_at: Mapped[datetime] = mapped_column(DateTime, nullable=True)

    lines: Mapped[list["StockEntryLine"]] = relationship(
        back_populates="entry", cascade="all, delete-orphan", order_by="StockEntryLine.line_no"
    )
    from_warehouse = relationship("Warehouse", foreign_keys=[from_warehouse_id])
    to_warehouse = relationship("Warehouse", foreign_keys=[to_warehouse_id])
    offset_account = relationship("Account", foreign_keys=[offset_account_id])

    __table_args__ = (Index("ix_stock_entry_period_status", "period", "status"),)


class StockEntryLine(Base):
    __tablename__ = "stock_entry_line"
    id: Mapped[int] = mapped_column(primary_key=True)
    entry_id: Mapped[int] = mapped_column(ForeignKey("stock_entry.id", ondelete="CASCADE"), index=True)
    line_no: Mapped[int] = mapped_column(Integer)
    item_id: Mapped[int] = mapped_column(ForeignKey("item.id"), index=True)
    # 带符号数量 ×1000：其他出入库/调拨为正数（方向由单据决定）；盘点为差异（正盘盈 / 负盘亏）
    qty: Mapped[int] = mapped_column(Integer, default=0)
    # 录入成本（分，仅入库/盘盈使用；出库类由计价引擎计算，不落此列）
    amount: Mapped[int] = mapped_column(Integer, nullable=True)
    # 批次号（个别计价存货必填；其他计价方法留空）
    lot_code: Mapped[str] = mapped_column(String(60), default="")
    # 购销单价（不含税，分）与税率（万分比），用于下推发票时带出
    unit_price: Mapped[int] = mapped_column(Integer, default=0)
    tax_rate: Mapped[int] = mapped_column(Integer, default=0)
    # 上游订单行 ID（采购订单/销售订单），用于跟踪已入库/已发货数量
    source_line_id: Mapped[int] = mapped_column(Integer, default=0)
    note: Mapped[str] = mapped_column(String(200), default="")

    entry: Mapped["StockEntry"] = relationship(back_populates="lines")
    item = relationship("Item")


class StockLedgerEntry(Base):
    """库存流水（只追加）。"""

    __tablename__ = "stock_ledger_entry"
    id: Mapped[int] = mapped_column(primary_key=True)
    item_id: Mapped[int] = mapped_column(ForeignKey("item.id"), index=True)
    warehouse_id: Mapped[int] = mapped_column(ForeignKey("warehouse.id"), index=True)
    vdate: Mapped[date] = mapped_column(Date, index=True)
    period: Mapped[str] = mapped_column(String(7), index=True)
    direction: Mapped[str] = mapped_column(String(4))  # in / out
    purpose: Mapped[str] = mapped_column(String(30), default="")
    # 带符号：入库为正、出库为负（数量 ×1000）
    qty: Mapped[int] = mapped_column(Integer, default=0)
    # 单位成本（万分之一元）
    unit_cost: Mapped[int] = mapped_column(Integer, default=0)
    # 带符号：入库为正、出库为负（分）
    amount: Mapped[int] = mapped_column(Integer, default=0)
    qty_after: Mapped[int] = mapped_column(Integer, default=0)
    amount_after: Mapped[int] = mapped_column(Integer, default=0)
    stock_entry_id: Mapped[int] = mapped_column(ForeignKey("stock_entry.id"), nullable=True, index=True)
    line_id: Mapped[int] = mapped_column(ForeignKey("stock_entry_line.id", ondelete="SET NULL"), nullable=True)
    line_no: Mapped[int] = mapped_column(Integer, default=0)
    # 批次号（个别计价存货的批次成本对象）
    lot_code: Mapped[str] = mapped_column(String(60), default="")
    is_reversal: Mapped[bool] = mapped_column(Boolean, default=False)
    reverses_id: Mapped[int] = mapped_column(Integer, nullable=True)
    created_by: Mapped[str] = mapped_column(String(40), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)

    item = relationship("Item")
    warehouse = relationship("Warehouse")

    __table_args__ = (
        Index("ix_sle_item_wh_date", "item_id", "warehouse_id", "vdate", "id"),
        Index("ix_sle_item_period", "item_id", "period"),
    )