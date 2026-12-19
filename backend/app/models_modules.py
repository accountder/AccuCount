"""功能模块开关的持久化模型。

功能注册表在代码里（app/modules.py），这里只存企业级覆盖项：
没有记录时使用注册表默认值；切换开关才写入一行，停用不删除任何业务表。
"""
from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base


class FeatureSetting(Base):
    __tablename__ = "feature_setting"
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("company.id", ondelete="CASCADE"), index=True)
    module_code: Mapped[str] = mapped_column(String(60), index=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    settings_json: Mapped[str] = mapped_column(Text, default="{}")  # 预留给子功能配置，首期不开放
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now, onupdate=datetime.now)
    updated_by: Mapped[str] = mapped_column(String(40), default="")

    __table_args__ = (
        UniqueConstraint("company_id", "module_code", name="uq_feature_company_module"),
    )