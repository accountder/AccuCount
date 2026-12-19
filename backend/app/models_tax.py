"""税务域数据模型（P5）：纳税人身份生效期间、税务政策配置。

- 纳税人身份可能随期间变化（如小规模转一般纳税人），按业务日期匹配生效期间；
  没有任何生效期间记录时回退到 company.taxpayer_type。
- 起征点、减免比例等政策数值保存在配置表，不硬编码在引擎逻辑中。
"""
from datetime import datetime, date

from sqlalchemy import Date, DateTime, ForeignKey, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base


class TaxpayerPeriod(Base):
    """纳税人身份生效期间（effective_from ~ effective_to，effective_to 为空表示长期有效）。"""

    __tablename__ = "taxpayer_period"
    id: Mapped[int] = mapped_column(primary_key=True)
    taxpayer_type: Mapped[str] = mapped_column(String(20))  # general / small_scale
    effective_from: Mapped[date] = mapped_column(Date, index=True)
    effective_to: Mapped[date] = mapped_column(Date, nullable=True, index=True)
    note: Mapped[str] = mapped_column(String(200), default="")
    created_by: Mapped[str] = mapped_column(String(40), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)

    __table_args__ = (Index("ix_taxpayer_period_from", "effective_from"),)


class TaxConfig(Base):
    """税务政策配置（单行表，id 固定为 1）。"""

    __tablename__ = "tax_config"
    id: Mapped[int] = mapped_column(primary_key=True)
    # 小规模纳税人月销售额免征增值税起征点（分），默认 100,000 元
    small_scale_monthly_threshold: Mapped[int] = mapped_column(Integer, default=10_000_000)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now, onupdate=datetime.now)