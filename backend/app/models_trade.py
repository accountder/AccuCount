"""购销域数据模型（P3）：订单、发票、收付款、退货。

设计要点（见 docs/architecture/architecture.md）：
- 金额整数「分」；数量整数 ×1000；单价为不含税单价（分）。
- 采购入库 / 销售发货 / 采购退货 / 销售退货复用 `stock_entry`（purpose 区分），
  库存成本与存货凭证由库存计价引擎负责；发票、收付款、退货差额由购销引擎生成凭证。
- 单据状态：draft → submitted → cancelled。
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


class TradeOrder(Base):
    """购销订单（kind=purchase 采购订单 / sales 销售订单）。订单不产生库存与凭证。"""

    __tablename__ = "trade_order"
    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(10), index=True)
    doc_no: Mapped[str] = mapped_column(String(30), unique=True, index=True)
    partner_id: Mapped[int] = mapped_column(ForeignKey("partner.id"), index=True)
    vdate: Mapped[date] = mapped_column(Date, index=True)
    period: Mapped[str] = mapped_column(String(7), index=True)
    status: Mapped[str] = mapped_column(String(12), default="draft", index=True)
    note: Mapped[str] = mapped_column(String(200), default="")
    maker: Mapped[str] = mapped_column(String(40), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now, onupdate=datetime.now)
    submitted_at: Mapped[datetime] = mapped_column(DateTime, nullable=True)
    cancelled_at: Mapped[datetime] = mapped_column(DateTime, nullable=True)

    lines: Mapped[list["TradeOrderLine"]] = relationship(
        back_populates="order", cascade="all, delete-orphan", order_by="TradeOrderLine.line_no"
    )

    __table_args__ = (Index("ix_trade_order_kind_period", "kind", "period"),)


class TradeOrderLine(Base):
    __tablename__ = "trade_order_line"
    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("trade_order.id", ondelete="CASCADE"), index=True)
    line_no: Mapped[int] = mapped_column(Integer)
    item_id: Mapped[int] = mapped_column(ForeignKey("item.id"), index=True)
    qty: Mapped[int] = mapped_column(Integer, default=0)  # 数量×1000
    unit_price: Mapped[int] = mapped_column(Integer, default=0)  # 不含税单价（分）
    tax_rate: Mapped[int] = mapped_column(Integer, default=0)  # 万分比
    note: Mapped[str] = mapped_column(String(200), default="")

    order: Mapped["TradeOrder"] = relationship(back_populates="lines")


class TradeInvoice(Base):
    """购销发票：采购发票（kind=purchase）确认暂估冲回 + 进项税 + 应付；销售发票确认收入 + 销项税 + 应收。"""

    __tablename__ = "trade_invoice"
    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(10), index=True)
    doc_no: Mapped[str] = mapped_column(String(30), unique=True, index=True)
    partner_id: Mapped[int] = mapped_column(ForeignKey("partner.id"), index=True)
    vdate: Mapped[date] = mapped_column(Date, index=True)
    period: Mapped[str] = mapped_column(String(7), index=True)
    status: Mapped[str] = mapped_column(String(12), default="draft", index=True)
    # 采购发票关联采购入库单；销售发票关联销售发货单（均为 stock_entry.id）
    ref_entry_id: Mapped[int] = mapped_column(ForeignKey("stock_entry.id"), nullable=True, index=True)
    # 合并模式（开票即出库/货票同行）使用的仓库；ref_entry 为空时提交自动生成并提交库存单
    warehouse_id: Mapped[int] = mapped_column(ForeignKey("warehouse.id"), nullable=True)
    auto_entry: Mapped[bool] = mapped_column(Boolean, default=False)
    voucher_id: Mapped[int] = mapped_column(ForeignKey("voucher.id", ondelete="SET NULL"), nullable=True)
    note: Mapped[str] = mapped_column(String(200), default="")
    maker: Mapped[str] = mapped_column(String(40), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now, onupdate=datetime.now)
    submitted_at: Mapped[datetime] = mapped_column(DateTime, nullable=True)
    cancelled_at: Mapped[datetime] = mapped_column(DateTime, nullable=True)

    lines: Mapped[list["TradeInvoiceLine"]] = relationship(
        back_populates="invoice", cascade="all, delete-orphan", order_by="TradeInvoiceLine.line_no"
    )

    __table_args__ = (Index("ix_trade_invoice_kind_period", "kind", "period"),)


class TradeInvoiceLine(Base):
    __tablename__ = "trade_invoice_line"
    id: Mapped[int] = mapped_column(primary_key=True)
    invoice_id: Mapped[int] = mapped_column(ForeignKey("trade_invoice.id", ondelete="CASCADE"), index=True)
    line_no: Mapped[int] = mapped_column(Integer)
    item_id: Mapped[int] = mapped_column(ForeignKey("item.id"), index=True)
    qty: Mapped[int] = mapped_column(Integer, default=0)
    unit_price: Mapped[int] = mapped_column(Integer, default=0)  # 不含税单价（分）
    tax_rate: Mapped[int] = mapped_column(Integer, default=0)
    amount: Mapped[int] = mapped_column(Integer, default=0)  # 不含税金额（分）
    tax_amount: Mapped[int] = mapped_column(Integer, default=0)
    # 采购发票：该行对应的暂估成本；销售退货/采购退货等不使用
    cost_amount: Mapped[int] = mapped_column(Integer, default=0)
    lot_code: Mapped[str] = mapped_column(String(60), default="")
    # 对应的入库单行 / 发货单行 ID
    source_line_id: Mapped[int] = mapped_column(Integer, default=0)
    note: Mapped[str] = mapped_column(String(200), default="")

    invoice: Mapped["TradeInvoice"] = relationship(back_populates="lines")


class TradePayment(Base):
    """收付款单：kind=purchase 付款单（借应付/贷银行），kind=sales 收款单（借银行/贷应收）。"""

    __tablename__ = "trade_payment"
    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(10), index=True)
    doc_no: Mapped[str] = mapped_column(String(30), unique=True, index=True)
    partner_id: Mapped[int] = mapped_column(ForeignKey("partner.id"), index=True)
    invoice_id: Mapped[int] = mapped_column(ForeignKey("trade_invoice.id"), nullable=True, index=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("account.id"))  # 银行存款 / 库存现金等结算科目
    amount: Mapped[int] = mapped_column(Integer, default=0)  # 分
    vdate: Mapped[date] = mapped_column(Date, index=True)
    period: Mapped[str] = mapped_column(String(7), index=True)
    status: Mapped[str] = mapped_column(String(12), default="draft", index=True)
    voucher_id: Mapped[int] = mapped_column(ForeignKey("voucher.id", ondelete="SET NULL"), nullable=True)
    note: Mapped[str] = mapped_column(String(200), default="")
    maker: Mapped[str] = mapped_column(String(40), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now, onupdate=datetime.now)
    submitted_at: Mapped[datetime] = mapped_column(DateTime, nullable=True)
    cancelled_at: Mapped[datetime] = mapped_column(DateTime, nullable=True)


class TradeReturn(Base):
    """退货单：采购退货（红冲入库/进项转出/冲应付）或销售退货（红冲收入/销项/应收 + 回库冲成本）。"""

    __tablename__ = "trade_return"
    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(10), index=True)
    doc_no: Mapped[str] = mapped_column(String(30), unique=True, index=True)
    partner_id: Mapped[int] = mapped_column(ForeignKey("partner.id"), index=True)
    # 原采购入库单 / 原销售发货单（stock_entry.id）
    ref_entry_id: Mapped[int] = mapped_column(ForeignKey("stock_entry.id"), index=True)
    # 退货生成的库存单（stock_entry.id）
    stock_entry_id: Mapped[int] = mapped_column(ForeignKey("stock_entry.id"), nullable=True)
    # 补充凭证：采购退货价差/进项转出调整凭证；销售退货收入红冲凭证
    voucher_id: Mapped[int] = mapped_column(ForeignKey("voucher.id", ondelete="SET NULL"), nullable=True)
    vdate: Mapped[date] = mapped_column(Date, index=True)
    period: Mapped[str] = mapped_column(String(7), index=True)
    status: Mapped[str] = mapped_column(String(12), default="draft", index=True)
    note: Mapped[str] = mapped_column(String(200), default="")
    maker: Mapped[str] = mapped_column(String(40), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now, onupdate=datetime.now)
    submitted_at: Mapped[datetime] = mapped_column(DateTime, nullable=True)
    cancelled_at: Mapped[datetime] = mapped_column(DateTime, nullable=True)

    lines: Mapped[list["TradeReturnLine"]] = relationship(
        back_populates="ret", cascade="all, delete-orphan", order_by="TradeReturnLine.line_no"
    )

    __table_args__ = (Index("ix_trade_return_kind_period", "kind", "period"),)


class TradeReturnLine(Base):
    __tablename__ = "trade_return_line"
    id: Mapped[int] = mapped_column(primary_key=True)
    return_id: Mapped[int] = mapped_column(ForeignKey("trade_return.id", ondelete="CASCADE"), index=True)
    line_no: Mapped[int] = mapped_column(Integer)
    item_id: Mapped[int] = mapped_column(ForeignKey("item.id"), index=True)
    qty: Mapped[int] = mapped_column(Integer, default=0)
    unit_price: Mapped[int] = mapped_column(Integer, default=0)  # 不含税单价（分）
    tax_rate: Mapped[int] = mapped_column(Integer, default=0)
    amount: Mapped[int] = mapped_column(Integer, default=0)  # 不含税金额（分）
    tax_amount: Mapped[int] = mapped_column(Integer, default=0)
    cost_amount: Mapped[int] = mapped_column(Integer, default=0)  # 库存成本（分），提交时确定
    lot_code: Mapped[str] = mapped_column(String(60), default="")
    source_line_id: Mapped[int] = mapped_column(Integer, default=0)  # 原入库单行/发货单行 ID
    note: Mapped[str] = mapped_column(String(200), default="")

    ret: Mapped["TradeReturn"] = relationship(back_populates="lines")


class TradeRedInvoice(Base):
    """红字发票（P5）：对已提交的购销发票按金额红冲，不涉及库存移动。

    - 销售红字：借 主营业务收入 / 借 销项税（或简易计税）/ 贷 应收账款（折让、退货已开票但不再退库等）。
    - 采购红字：借 应付账款 / 贷 材料成本差异 / 贷 进项税额转出（或全额冲材料成本差异，小规模）。
    """

    __tablename__ = "trade_red_invoice"
    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(10), index=True)
    doc_no: Mapped[str] = mapped_column(String(30), unique=True, index=True)
    partner_id: Mapped[int] = mapped_column(ForeignKey("partner.id"), index=True)
    original_invoice_id: Mapped[int] = mapped_column(ForeignKey("trade_invoice.id"), index=True)
    vdate: Mapped[date] = mapped_column(Date, index=True)
    period: Mapped[str] = mapped_column(String(7), index=True)
    status: Mapped[str] = mapped_column(String(12), default="draft", index=True)
    voucher_id: Mapped[int] = mapped_column(ForeignKey("voucher.id", ondelete="SET NULL"), nullable=True)
    note: Mapped[str] = mapped_column(String(200), default="")
    maker: Mapped[str] = mapped_column(String(40), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now, onupdate=datetime.now)
    submitted_at: Mapped[datetime] = mapped_column(DateTime, nullable=True)
    cancelled_at: Mapped[datetime] = mapped_column(DateTime, nullable=True)

    lines: Mapped[list["TradeRedInvoiceLine"]] = relationship(
        back_populates="red_invoice", cascade="all, delete-orphan", order_by="TradeRedInvoiceLine.line_no"
    )

    __table_args__ = (Index("ix_trade_red_invoice_kind_period", "kind", "period"),)


class TradeRedInvoiceLine(Base):
    __tablename__ = "trade_red_invoice_line"
    id: Mapped[int] = mapped_column(primary_key=True)
    red_invoice_id: Mapped[int] = mapped_column(
        ForeignKey("trade_red_invoice.id", ondelete="CASCADE"), index=True
    )
    line_no: Mapped[int] = mapped_column(Integer)
    item_id: Mapped[int] = mapped_column(ForeignKey("item.id"), index=True)
    tax_rate: Mapped[int] = mapped_column(Integer, default=0)
    amount: Mapped[int] = mapped_column(Integer, default=0)  # 红冲不含税金额（分，正数）
    tax_amount: Mapped[int] = mapped_column(Integer, default=0)  # 红冲税额（分）
    source_line_id: Mapped[int] = mapped_column(Integer, default=0)  # 原发票行 ID
    note: Mapped[str] = mapped_column(String(200), default="")

    red_invoice: Mapped["TradeRedInvoice"] = relationship(back_populates="lines")