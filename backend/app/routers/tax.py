"""税务域 HTTP 接口（P5）：纳税人身份生效期间、税务政策配置。"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from .. import tax_policy
from ..api import api_access_guard, log
from ..auth import current_user
from ..db import get_db
from ..models_tax import TaxpayerPeriod
from ..util import from_cents

router = APIRouter(prefix="/api/tax", dependencies=[Depends(api_access_guard)])


def _period_out(row: TaxpayerPeriod) -> dict:
    return {
        "id": row.id,
        "taxpayer_type": row.taxpayer_type,
        "taxpayer_type_label": tax_policy.TAXPAYER_TYPES.get(row.taxpayer_type, row.taxpayer_type),
        "effective_from": row.effective_from.isoformat(),
        "effective_to": row.effective_to.isoformat() if row.effective_to else None,
        "note": row.note,
        "created_by": row.created_by,
        "created_at": row.created_at.isoformat() if row.created_at else "",
    }


class TaxpayerPeriodIn(BaseModel):
    taxpayer_type: str
    effective_from: str
    effective_to: Optional[str] = None
    note: str = ""


class TaxpayerPeriodPatch(BaseModel):
    taxpayer_type: Optional[str] = None
    effective_from: Optional[str] = None
    effective_to: Optional[str] = None
    note: Optional[str] = None


@router.get("/taxpayer-periods")
def list_taxpayer_periods(db=Depends(get_db), user=Depends(current_user)):
    rows = tax_policy.list_taxpayer_periods(db)
    return {"rows": [_period_out(r) for r in rows]}


@router.post("/taxpayer-periods")
def create_taxpayer_period(body: TaxpayerPeriodIn, db=Depends(get_db), user=Depends(current_user)):
    try:
        row = tax_policy.create_taxpayer_period(db, body.model_dump(), user)
        log(db, user, "tax.taxpayer_period.create", row.taxpayer_type, f"{row.effective_from}~{row.effective_to or '长期'}")
        db.commit()
    except tax_policy.TaxPolicyError as e:
        db.rollback()
        raise HTTPException(400, str(e))
    db.refresh(row)
    return _period_out(row)


@router.put("/taxpayer-periods/{pid}")
def update_taxpayer_period(pid: int, body: TaxpayerPeriodPatch, db=Depends(get_db), user=Depends(current_user)):
    row = db.get(TaxpayerPeriod, pid)
    if not row:
        raise HTTPException(404, "纳税人身份生效期间不存在")
    data = body.model_dump(exclude_unset=True)
    try:
        tax_policy.update_taxpayer_period(db, row, data)
        log(db, user, "tax.taxpayer_period.update", row.taxpayer_type, f"{row.effective_from}~{row.effective_to or '长期'}")
        db.commit()
    except tax_policy.TaxPolicyError as e:
        db.rollback()
        raise HTTPException(400, str(e))
    db.refresh(row)
    return _period_out(row)


@router.delete("/taxpayer-periods/{pid}")
def delete_taxpayer_period(pid: int, db=Depends(get_db), user=Depends(current_user)):
    row = db.get(TaxpayerPeriod, pid)
    if not row:
        raise HTTPException(404, "纳税人身份生效期间不存在")
    label = f"{row.taxpayer_type} {row.effective_from}"
    try:
        tax_policy.delete_taxpayer_period(db, row)
        log(db, user, "tax.taxpayer_period.delete", label, "")
        db.commit()
    except tax_policy.TaxPolicyError as e:
        db.rollback()
        raise HTTPException(400, str(e))
    return {"ok": True}


class TaxConfigIn(BaseModel):
    small_scale_monthly_threshold: float


@router.get("/config")
def get_tax_config(db=Depends(get_db), user=Depends(current_user)):
    cfg = tax_policy.get_tax_config(db)
    return {
        "small_scale_monthly_threshold": from_cents(cfg.small_scale_monthly_threshold),
        "default_small_scale_monthly_threshold": from_cents(tax_policy.DEFAULT_SMALL_SCALE_MONTHLY_THRESHOLD),
    }


@router.put("/config")
def save_tax_config(body: TaxConfigIn, db=Depends(get_db), user=Depends(current_user)):
    try:
        cfg = tax_policy.save_tax_config(db, body.model_dump())
        log(db, user, "tax.config.update", "small_scale_monthly_threshold", f"{cfg.small_scale_monthly_threshold/100:.2f}")
        db.commit()
    except tax_policy.TaxPolicyError as e:
        db.rollback()
        raise HTTPException(400, str(e))
    db.refresh(cfg)
    return {
        "small_scale_monthly_threshold": from_cents(cfg.small_scale_monthly_threshold),
        "default_small_scale_monthly_threshold": from_cents(tax_policy.DEFAULT_SMALL_SCALE_MONTHLY_THRESHOLD),
    }