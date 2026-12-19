"""制造域数据模型（P4）：BOM、生产工单、工单用料清单、费用归集单。

设计要点（见 docs/architecture/architecture.md 与 ADR-005）：
- 金额整数「分」；数量整数 ×1000；损耗率为万分比。
- BOM 定义成品与原料的标准用量，不产生库存与凭证。
- 生产工单保存 BOM 用料快照（含损耗），下达后依次进行：生产领料（原料仓→在制品仓）、
  费用归集（直接人工/制造费用）、完工入库（在制品仓原料耗用→成品仓）。
- 生产领料与完工入库复用 `stock_entry`（purpose=material_issue / finished_in），
  成本与凭证由库存计价引擎负责；费用归集单由制造引擎生成凭证。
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
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


class Bom(Base):
    """物料清单（BOM）：一个成品、一个版本及若干原料标准用量。"""

    __tablename__ = "bom"
    id: Mapped[int] = mapped_column(primary_key=True)
    doc_no: Mapped[str] = mapped_column(String(30), unique=True, index=True)
    item_id: Mapped[int] = mapped_column(ForeignKey("item.id"), index=True)  # 成品
    qty: Mapped[int] = mapped_column(Integer, default=1000)  # 成品数量×1000（BOM 产出基准）
    version: Mapped[str] = mapped_column(String(20), default="V1.0")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    note: Mapped[str] = mapped_column(String(200), default="")
    maker: Mapped[str] = mapped_column(String(40), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now, onupdate=datetime.now)

    lines: Mapped[list["BomItem"]] = relationship(
        back_populates="bom", cascade="all, delete-orphan", order_by="BomItem.line_no"
    )


class BomItem(Base):
    __tablename__ = "bom_item"
    id: Mapped[int] = mapped_column(primary_key=True)
    bom_id: Mapped[int] = mapped_column(ForeignKey("bom.id", ondelete="CASCADE"), index=True)
    line_no: Mapped[int] = mapped_column(Integer)
    item_id: Mapped[int] = mapped_column(ForeignKey("item.id"), index=True)  # 原料
    qty: Mapped[int] = mapped_column(Integer, default=0)  # 对应 BOM 产出数量的标准用量×1000
    loss_rate: Mapped[int] = mapped_column(Integer, default=0)  # 损耗率万分比（200 = 2%）
    note: Mapped[str] = mapped_column(String(200), default="")

    bom: Mapped["Bom"] = relationship(back_populates="lines")


class WorkOrder(Base):
    """生产工单：draft → in_progress（下达/生产中）→ completed（完工）/ cancelled。"""

    __tablename__ = "work_order"
    id: Mapped[int] = mapped_column(primary_key=True)
    doc_no: Mapped[str] = mapped_column(String(30), unique=True, index=True)
    item_id: Mapped[int] = mapped_column(ForeignKey("item.id"), index=True)  # 成品
    bom_id: Mapped[int] = mapped_column(ForeignKey("bom.id"), index=True)
    qty: Mapped[int] = mapped_column(Integer, default=0)  # 计划数量×1000
    vdate: Mapped[date] = mapped_column(Date, index=True)
    period: Mapped[str] = mapped_column(String(7), index=True)
    material_warehouse_id: Mapped[int] = mapped_column(ForeignKey("warehouse.id"))
    wip_warehouse_id: Mapped[int] = mapped_column(ForeignKey("warehouse.id"))
    finished_warehouse_id: Mapped[int] = mapped_column(ForeignKey("warehouse.id"))
    status: Mapped[str] = mapped_column(String(12), default="draft", index=True)
    note: Mapped[str] = mapped_column(String(200), default="")
    maker: Mapped[str] = mapped_column(String(40), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now, onupdate=datetime.now)
    started_at: Mapped[datetime] = mapped_column(DateTime, nullable=True)
    completed_at: Mapped[datetime] = mapped_column(DateTime, nullable=True)
    cancelled_at: Mapped[datetime] = mapped_column(DateTime, nullable=True)

    materials: Mapped[list["WorkOrderMaterial"]] = relationship(
        back_populates="order", cascade="all, delete-orphan", order_by="WorkOrderMaterial.line_no"
    )

    __table_args__ = (Index("ix_work_order_status_period", "status", "period"),)


class WorkOrderMaterial(Base):
    """工单用料快照：按 BOM 与计划数量折算的应领用量（含损耗）。"""

    __tablename__ = "work_order_material"
    id: Mapped[int] = mapped_column(primary_key=True)
    work_order_id: Mapped[int] = mapped_column(ForeignKey("work_order.id", ondelete="CASCADE"), index=True)
    line_no: Mapped[int] = mapped_column(Integer)
    item_id: Mapped[int] = mapped_column(ForeignKey("item.id"), index=True)
    required_qty: Mapped[int] = mapped_column(Integer, default=0)  # 计划用量×1000（含损耗）
    note: Mapped[str] = mapped_column(String(200), default="")

    order: Mapped["WorkOrder"] = relationship(back_populates="materials")


class MfgCostEntry(Base):
    """费用归集单：把直接人工 / 制造费用按工单归集到生产成本。"""

    __tablename__ = "mfg_cost_entry"
    id: Mapped[int] = mapped_column(primary_key=True)
    doc_no: Mapped[str] = mapped_column(String(30), unique=True, index=True)
    work_order_id: Mapped[int] = mapped_column(ForeignKey("work_order.id"), index=True)
    vdate: Mapped[date] = mapped_column(Date, index=True)
    period: Mapped[str] = mapped_column(String(7), index=True)
    cost_type: Mapped[str] = mapped_column(String(12))  # labor 直接人工 / overhead 制造费用
    amount: Mapped[int] = mapped_column(Integer, default=0)  # 分
    credit_account_id: Mapped[int] = mapped_column(ForeignKey("account.id"))  # 贷方科目（应付职工薪酬/银行等）
    status: Mapped[str] = mapped_column(String(12), default="draft", index=True)
    voucher_id: Mapped[int] = mapped_column(ForeignKey("voucher.id", ondelete="SET NULL"), nullable=True)
    note: Mapped[str] = mapped_column(String(200), default="")
    maker: Mapped[str] = mapped_column(String(40), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now, onupdate=datetime.now)
    submitted_at: Mapped[datetime] = mapped_column(DateTime, nullable=True)
    cancelled_at: Mapped[datetime] = mapped_column(DateTime, nullable=True)

    __table_args__ = (Index("ix_mfg_cost_period_status", "period", "status"),)