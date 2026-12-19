"""AI 财税域数据模型：收件箱、导入批次、发票台账、凭证草稿、规则与核对。

设计边界：
- 发票台账是票据事实的唯一来源；「已入账」不落手工状态，由
  invoice_voucher_link -> voucher.status 派生（凭证审核/反审核自动联动）。
- 附件文件放 data/intake/ 下，数据库只存相对路径与 SHA-256，不把二进制塞进 SQLite。
- 金额均为整数「分」；负数表示红字发票；税率与现有凭证行一致，用万分比（1300 = 13%）。
- 一张发票最多一张草稿、一条有效凭证关联，由唯一约束兜底防止重复入账。
"""
from datetime import datetime, date

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


class IntakeMessage(Base):
    """收件箱消息：一次上传、一段文字或一个外部渠道推送。"""

    __tablename__ = "ai_intake"
    id: Mapped[int] = mapped_column(primary_key=True)
    channel: Mapped[str] = mapped_column(String(20), default="web", index=True)  # web/feishu/wecom/api/email
    external_id: Mapped[str] = mapped_column(String(120), default="", index=True)
    sender: Mapped[str] = mapped_column(String(120), default="")
    subject: Mapped[str] = mapped_column(String(200), default="")
    text: Mapped[str] = mapped_column(Text, default="")
    raw_payload: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="queued", index=True)
    # queued / processing / done / partial / failed
    item_count: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str] = mapped_column(Text, default="")
    created_by: Mapped[str] = mapped_column(String(40), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now, onupdate=datetime.now)

    items: Mapped[list["IntakeItem"]] = relationship(
        back_populates="intake", cascade="all, delete-orphan", order_by="IntakeItem.id"
    )


class IntakeItem(Base):
    """收件箱明细：一个附件或一段文字。"""

    __tablename__ = "ai_intake_item"
    id: Mapped[int] = mapped_column(primary_key=True)
    intake_id: Mapped[int] = mapped_column(ForeignKey("ai_intake.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(10), default="file")  # file / text
    filename: Mapped[str] = mapped_column(String(200), default="")
    stored_path: Mapped[str] = mapped_column(String(300), default="")  # 相对 DATA_DIR，如 intake/xxx/a.xlsx
    mime: Mapped[str] = mapped_column(String(100), default="")
    size_bytes: Mapped[int] = mapped_column(Integer, default=0)
    sha256: Mapped[str] = mapped_column(String(64), default="", index=True)
    text: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(20), default="pending", index=True)
    # pending / imported / duplicate / needs_review / failed
    parser: Mapped[str] = mapped_column(String(30), default="")
    confidence: Mapped[int] = mapped_column(Integer, default=0)  # 0-100
    invoice_id: Mapped[int] = mapped_column(ForeignKey("invoice.id", ondelete="SET NULL"), nullable=True)
    parsed_data: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    error: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now, onupdate=datetime.now)

    intake: Mapped["IntakeMessage"] = relationship(back_populates="items")


class IntakeJob(Base):
    """收件箱后台任务：DB 持久化，支持失败重试与重入保护。"""

    __tablename__ = "ai_intake_job"
    id: Mapped[int] = mapped_column(primary_key=True)
    intake_id: Mapped[int] = mapped_column(ForeignKey("ai_intake.id", ondelete="CASCADE"), index=True)
    status: Mapped[str] = mapped_column(String(20), default="queued", index=True)
    # queued / running / done / failed
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3)
    error: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    started_at: Mapped[datetime] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[datetime] = mapped_column(DateTime, nullable=True)

    __table_args__ = (Index("ix_ai_intake_job_intake_status", "intake_id", "status"),)


class InvoiceImportBatch(Base):
    """批量导入批次（电子税务局导出 Excel/CSV/XML）。"""

    __tablename__ = "invoice_import_batch"
    id: Mapped[int] = mapped_column(primary_key=True)
    filename: Mapped[str] = mapped_column(String(200), default="")
    stored_path: Mapped[str] = mapped_column(String(300), default="")
    sha256: Mapped[str] = mapped_column(String(64), default="", index=True)
    format: Mapped[str] = mapped_column(String(20), default="")
    status: Mapped[str] = mapped_column(String(20), default="imported")  # imported / failed
    total_rows: Mapped[int] = mapped_column(Integer, default=0)
    inserted_count: Mapped[int] = mapped_column(Integer, default=0)
    duplicate_count: Mapped[int] = mapped_column(Integer, default=0)
    error_count: Mapped[int] = mapped_column(Integer, default=0)
    errors: Mapped[list | None] = mapped_column(JSON, nullable=True)
    created_by: Mapped[str] = mapped_column(String(40), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now, index=True)
    completed_at: Mapped[datetime] = mapped_column(DateTime, nullable=True)


class Invoice(Base):
    """发票台账。唯一键：(invoice_type, invoice_code, invoice_number)。"""

    __tablename__ = "invoice"
    id: Mapped[int] = mapped_column(primary_key=True)
    invoice_type: Mapped[str] = mapped_column(String(20), default="normal", index=True)
    # special 增值税专用发票 / normal 增值税普通发票 / other 其他
    invoice_type_raw: Mapped[str] = mapped_column(String(80), default="")
    invoice_code: Mapped[str] = mapped_column(String(20), default="")  # 数电票无代码，存空串
    invoice_number: Mapped[str] = mapped_column(String(30), index=True)
    invoice_date: Mapped[date] = mapped_column(Date, index=True)
    period: Mapped[str] = mapped_column(String(7), index=True)

    seller_name: Mapped[str] = mapped_column(String(200), default="")
    seller_tax_no: Mapped[str] = mapped_column(String(40), default="", index=True)
    buyer_name: Mapped[str] = mapped_column(String(200), default="")
    buyer_tax_no: Mapped[str] = mapped_column(String(40), default="", index=True)

    amount_cents: Mapped[int] = mapped_column(Integer, default=0)  # 不含税金额
    tax_cents: Mapped[int] = mapped_column(Integer, default=0)  # 税额
    total_cents: Mapped[int] = mapped_column(Integer, default=0)  # 价税合计
    tax_rate: Mapped[int] = mapped_column(Integer, default=0)  # 万分比
    currency: Mapped[str] = mapped_column(String(8), default="CNY")

    direction: Mapped[str] = mapped_column(String(10), default="input", index=True)  # input 进项 / output 销项
    category: Mapped[str] = mapped_column(String(24), default="expense", index=True)
    # expense 费用票据 / inventory_purchase 存货采购 / inventory_sales 销售发票 / fixed_asset 固定资产 / other 其他
    invoice_status: Mapped[str] = mapped_column(String(12), default="normal", index=True)  # normal / red / void

    source: Mapped[str] = mapped_column(String(20), default="manual", index=True)  # excel/xml/pdf/text/manual/api
    source_batch_id: Mapped[int] = mapped_column(
        ForeignKey("invoice_import_batch.id", ondelete="SET NULL"), nullable=True, index=True
    )
    source_intake_id: Mapped[int] = mapped_column(Integer, default=0, index=True)
    source_item_id: Mapped[int] = mapped_column(Integer, default=0)

    remark: Mapped[str] = mapped_column(String(300), default="")
    raw_data: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_by: Mapped[str] = mapped_column(String(40), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now, onupdate=datetime.now)

    lines: Mapped[list["InvoiceLine"]] = relationship(
        back_populates="invoice", cascade="all, delete-orphan", order_by="InvoiceLine.line_no"
    )
    attachments: Mapped[list["InvoiceAttachment"]] = relationship(
        back_populates="invoice", cascade="all, delete-orphan", order_by="InvoiceAttachment.id"
    )
    draft: Mapped["InvoiceDraft | None"] = relationship(
        back_populates="invoice", cascade="all, delete-orphan", uselist=False
    )

    __table_args__ = (
        UniqueConstraint(
            "invoice_type", "invoice_code", "invoice_number",
            name="uq_invoice_identity",
        ),
        Index("ix_invoice_period_direction", "period", "direction"),
    )


class InvoiceLine(Base):
    __tablename__ = "invoice_line"
    id: Mapped[int] = mapped_column(primary_key=True)
    invoice_id: Mapped[int] = mapped_column(ForeignKey("invoice.id", ondelete="CASCADE"), index=True)
    line_no: Mapped[int] = mapped_column(Integer)
    item_name: Mapped[str] = mapped_column(String(200), default="")
    spec: Mapped[str] = mapped_column(String(120), default="")
    unit: Mapped[str] = mapped_column(String(20), default="")
    qty: Mapped[int] = mapped_column(Integer, default=0)  # 数量 ×1000
    unit_price_cents: Mapped[int] = mapped_column(Integer, default=0)
    amount_cents: Mapped[int] = mapped_column(Integer, default=0)
    tax_rate: Mapped[int] = mapped_column(Integer, default=0)
    tax_cents: Mapped[int] = mapped_column(Integer, default=0)
    remark: Mapped[str] = mapped_column(String(200), default="")

    invoice: Mapped["Invoice"] = relationship(back_populates="lines")


class InvoiceAttachment(Base):
    __tablename__ = "invoice_attachment"
    id: Mapped[int] = mapped_column(primary_key=True)
    invoice_id: Mapped[int] = mapped_column(ForeignKey("invoice.id", ondelete="CASCADE"), index=True)
    intake_item_id: Mapped[int] = mapped_column(Integer, default=0, index=True)
    filename: Mapped[str] = mapped_column(String(200), default="")
    stored_path: Mapped[str] = mapped_column(String(300), default="")
    mime: Mapped[str] = mapped_column(String(100), default="")
    size_bytes: Mapped[int] = mapped_column(Integer, default=0)
    sha256: Mapped[str] = mapped_column(String(64), default="", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)

    invoice: Mapped["Invoice"] = relationship(back_populates="attachments")


class InvoiceDraft(Base):
    """AI 生成的凭证草稿：只有确认后才创建正式凭证草稿（voucher.status=draft）。"""

    __tablename__ = "invoice_draft"
    id: Mapped[int] = mapped_column(primary_key=True)
    invoice_id: Mapped[int] = mapped_column(ForeignKey("invoice.id", ondelete="CASCADE"), unique=True, index=True)
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    # pending 待确认 / confirmed 已生成凭证 / cancelled 已作废
    rule_id: Mapped[int] = mapped_column(ForeignKey("ai_accounting_rule.id", ondelete="SET NULL"), nullable=True)
    rule_name: Mapped[str] = mapped_column(String(80), default="")
    confidence: Mapped[int] = mapped_column(Integer, default=0)
    warnings: Mapped[list | None] = mapped_column(JSON, nullable=True)
    total_debit_cents: Mapped[int] = mapped_column(Integer, default=0)
    total_credit_cents: Mapped[int] = mapped_column(Integer, default=0)
    voucher_id: Mapped[int] = mapped_column(ForeignKey("voucher.id", ondelete="SET NULL"), nullable=True, index=True)
    created_by: Mapped[str] = mapped_column(String(40), default="")
    confirmed_by: Mapped[str] = mapped_column(String(40), default="")
    confirmed_at: Mapped[datetime] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now, onupdate=datetime.now)

    invoice: Mapped["Invoice"] = relationship(back_populates="draft")
    lines: Mapped[list["InvoiceDraftLine"]] = relationship(
        back_populates="draft", cascade="all, delete-orphan", order_by="InvoiceDraftLine.line_no"
    )


class InvoiceDraftLine(Base):
    __tablename__ = "invoice_draft_line"
    id: Mapped[int] = mapped_column(primary_key=True)
    draft_id: Mapped[int] = mapped_column(ForeignKey("invoice_draft.id", ondelete="CASCADE"), index=True)
    line_no: Mapped[int] = mapped_column(Integer)
    summary: Mapped[str] = mapped_column(String(200), default="")
    account_id: Mapped[int] = mapped_column(ForeignKey("account.id"), index=True)
    debit_cents: Mapped[int] = mapped_column(Integer, default=0)
    credit_cents: Mapped[int] = mapped_column(Integer, default=0)
    aux_type: Mapped[str] = mapped_column(String(20), default="")
    aux_name: Mapped[str] = mapped_column(String(120), default="")
    tax_rate: Mapped[int] = mapped_column(Integer, default=0)
    remark: Mapped[str] = mapped_column(String(200), default="")

    draft: Mapped["InvoiceDraft"] = relationship(back_populates="lines")


class InvoiceVoucherLink(Base):
    """发票 ↔ 凭证关联。凭证删除时级联删除；已入账状态通过凭证状态实时派生。"""

    __tablename__ = "invoice_voucher_link"
    id: Mapped[int] = mapped_column(primary_key=True)
    invoice_id: Mapped[int] = mapped_column(ForeignKey("invoice.id", ondelete="CASCADE"), unique=True, index=True)
    voucher_id: Mapped[int] = mapped_column(ForeignKey("voucher.id", ondelete="CASCADE"), index=True)
    draft_id: Mapped[int] = mapped_column(ForeignKey("invoice_draft.id", ondelete="SET NULL"), nullable=True)
    link_type: Mapped[str] = mapped_column(String(20), default="ai_draft")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


class AccountingRule(Base):
    """AI 记账规则：按发票方向/分类/关键词匹配费用科目与贷方科目。"""

    __tablename__ = "ai_accounting_rule"
    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(40), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(80))
    priority: Mapped[int] = mapped_column(Integer, default=0)  # 越大越优先
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    direction: Mapped[str] = mapped_column(String(10), default="")  # 空 = 不限；input / output
    category: Mapped[str] = mapped_column(String(24), default="")  # 空 = 不限
    keyword: Mapped[str] = mapped_column(String(200), default="")  # 多个关键词用 | 分隔
    debit_account_id: Mapped[int] = mapped_column(ForeignKey("account.id"), index=True)
    credit_account_id: Mapped[int] = mapped_column(ForeignKey("account.id"), index=True)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False)
    remark: Mapped[str] = mapped_column(String(200), default="")
    created_by: Mapped[str] = mapped_column(String(40), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now, onupdate=datetime.now)