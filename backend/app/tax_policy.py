"""纳税人身份生效期间与税务政策配置的读取/校验工具（P5）。"""
from __future__ import annotations

from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import Company
from .models_tax import TaxConfig, TaxpayerPeriod

TAXPAYER_TYPES = {"general": "一般纳税人", "small_scale": "小规模纳税人"}
DEFAULT_SMALL_SCALE_MONTHLY_THRESHOLD = 10_000_000  # 分：100,000 元/月


class TaxPolicyError(ValueError):
    """税务配置校验错误（路由层转为 HTTP 400）。"""


def _parse_date(value, label: str = "生效日期") -> date:
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value or "")[:10])
    except Exception:
        raise TaxPolicyError(f"{label}格式不正确：{value}（应为 YYYY-MM-DD）")


def effective_taxpayer_type(db: Session, on_date: date | None = None) -> str:
    """按业务日期返回纳税人身份；无生效期间记录时回退到 company.taxpayer_type。"""
    on_date = on_date or date.today()
    row = db.scalar(
        select(TaxpayerPeriod)
        .where(
            TaxpayerPeriod.effective_from <= on_date,
            (TaxpayerPeriod.effective_to.is_(None)) | (TaxpayerPeriod.effective_to >= on_date),
        )
        .order_by(TaxpayerPeriod.effective_from.desc(), TaxpayerPeriod.id.desc())
        .limit(1)
    )
    if row and row.taxpayer_type in TAXPAYER_TYPES:
        return row.taxpayer_type
    company = db.scalar(select(Company).limit(1))
    t = getattr(company, "taxpayer_type", "general") if company else "general"
    return t if t in TAXPAYER_TYPES else "general"


def list_taxpayer_periods(db: Session) -> list[TaxpayerPeriod]:
    return list(
        db.scalars(
            select(TaxpayerPeriod).order_by(TaxpayerPeriod.effective_from.desc(), TaxpayerPeriod.id.desc())
        ).all()
    )


def validate_taxpayer_period(
    db: Session,
    *,
    taxpayer_type: str,
    effective_from,
    effective_to=None,
    exclude_id: int | None = None,
) -> tuple[date, date | None]:
    if taxpayer_type not in TAXPAYER_TYPES:
        raise TaxPolicyError(f"未知纳税人身份：{taxpayer_type}")
    start = _parse_date(effective_from, "开始日期")
    end = _parse_date(effective_to, "结束日期") if effective_to else None
    if end and end < start:
        raise TaxPolicyError("结束日期不能早于开始日期")
    stmt = select(TaxpayerPeriod)
    if exclude_id:
        stmt = stmt.where(TaxpayerPeriod.id != exclude_id)
    for row in db.scalars(stmt).all():
        row_end = row.effective_to
        if row.effective_from <= (end or date.max) and start <= (row_end or date.max):
            raise TaxPolicyError(
                f"与已有生效期间（{row.effective_from.isoformat()} ~ "
                f"{row_end.isoformat() if row_end else '长期'}，{TAXPAYER_TYPES.get(row.taxpayer_type, row.taxpayer_type)}）重叠"
            )
    return start, end


def create_taxpayer_period(db: Session, data: dict, user: dict | None = None) -> TaxpayerPeriod:
    start, end = validate_taxpayer_period(
        db,
        taxpayer_type=data.get("taxpayer_type") or "",
        effective_from=data.get("effective_from"),
        effective_to=data.get("effective_to"),
    )
    row = TaxpayerPeriod(
        taxpayer_type=data["taxpayer_type"],
        effective_from=start,
        effective_to=end,
        note=(data.get("note") or "")[:200],
        created_by=(user or {}).get("username", ""),
    )
    db.add(row)
    db.flush()
    return row


def update_taxpayer_period(db: Session, row: TaxpayerPeriod, data: dict) -> TaxpayerPeriod:
    ttype = data.get("taxpayer_type") or row.taxpayer_type
    start, end = validate_taxpayer_period(
        db,
        taxpayer_type=ttype,
        effective_from=data.get("effective_from") or row.effective_from,
        effective_to=data.get("effective_to") if "effective_to" in data else row.effective_to,
        exclude_id=row.id,
    )
    row.taxpayer_type = ttype
    row.effective_from = start
    row.effective_to = end
    if "note" in data:
        row.note = (data.get("note") or "")[:200]
    db.flush()
    return row


def delete_taxpayer_period(db: Session, row: TaxpayerPeriod) -> None:
    db.delete(row)
    db.flush()


def get_tax_config(db: Session) -> TaxConfig:
    row = db.get(TaxConfig, 1)
    if row:
        return row
    # 读取不落库：返回默认值对象，保存时再插入固定 id=1
    return TaxConfig(id=1, small_scale_monthly_threshold=DEFAULT_SMALL_SCALE_MONTHLY_THRESHOLD)


def small_scale_monthly_threshold(db: Session) -> int:
    return int(get_tax_config(db).small_scale_monthly_threshold)


def save_tax_config(db: Session, data: dict) -> TaxConfig:
    threshold = data.get("small_scale_monthly_threshold")
    if threshold is None:
        raise TaxPolicyError("请填写小规模纳税人月销售额起征点")
    try:
        cents = int(round(float(threshold) * 100))
    except (TypeError, ValueError):
        raise TaxPolicyError("起征点金额格式不正确")
    if cents < 0:
        raise TaxPolicyError("起征点金额不能为负数")
    row = db.get(TaxConfig, 1)
    if not row:
        row = TaxConfig(id=1)
        db.add(row)
    row.small_scale_monthly_threshold = cents
    db.flush()
    return row