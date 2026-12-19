"""AI 财税域 HTTP 接口（/api/ai）。

路由层只做参数解析与调用服务层；权限由 api_access_guard 统一守卫：
未登录 401，viewer 的所有写请求 403。
"""
from __future__ import annotations

import re
from typing import Optional

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, Query, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from .. import ai_service, feishu_service, tax_policy
from ..ai_rules import (
    CATEGORIES,
    DIRECTIONS,
    ENTRY_STATUSES,
    INVOICE_TYPES,
    RuleValidationError,
)
from ..api import api_access_guard, voucher_out
from ..auth import current_user
from ..db import get_db
from ..models import BOOKED_STATUSES, Account, AuditLog, Period, Voucher
from ..models_ai import AccountingRule, IntakeMessage, Invoice, InvoiceDraft, InvoiceImportBatch, InvoiceVoucherLink
from ..util import to_cents

router = APIRouter(prefix="/api/ai", dependencies=[Depends(api_access_guard)])


# ------------------------------------------------------------------ 元数据
@router.get("/meta")
def ai_meta(db=Depends(get_db), user=Depends(current_user)):
    comp = ai_service.get_company(db)
    taxpayer = tax_policy.effective_taxpayer_type(db)
    periods = db.scalars(select(Period).order_by(Period.code)).all()
    accounts = db.scalars(
        select(Account).where(Account.enabled.is_(True), Account.is_leaf.is_(True)).order_by(Account.code)
    ).all()
    intake_total = int(db.scalar(select(func.count()).select_from(IntakeMessage)) or 0)
    intake_pending = int(db.scalar(
        select(func.count()).select_from(IntakeMessage).where(IntakeMessage.status.in_(("queued", "processing")))
    ) or 0)
    invoice_total = int(db.scalar(select(func.count()).select_from(Invoice)) or 0)
    booked_sub = (
        select(InvoiceVoucherLink.invoice_id)
        .join(Voucher, Voucher.id == InvoiceVoucherLink.voucher_id)
        .where(Voucher.status.in_(BOOKED_STATUSES))
    )
    unbooked = int(db.scalar(
        select(func.count()).select_from(Invoice)
        .where(Invoice.invoice_status != "void", Invoice.id.not_in(booked_sub))
    ) or 0)
    pending_drafts = int(db.scalar(
        select(func.count()).select_from(InvoiceDraft).where(InvoiceDraft.status == "pending")
    ) or 0)
    rules_enabled = int(db.scalar(
        select(func.count()).select_from(AccountingRule).where(AccountingRule.enabled.is_(True))
    ) or 0)
    return {
        "company": {
            "id": comp.id, "name": comp.name, "tax_no": comp.tax_no,
            "taxpayer_type": taxpayer,
            "taxpayer_type_label": tax_policy.TAXPAYER_TYPES.get(taxpayer, taxpayer),
        },
        "counts": {
            "invoices": invoice_total,
            "unbooked": unbooked,
            "pending_drafts": pending_drafts,
            "intake": intake_total,
            "intake_pending": intake_pending,
            "rules_enabled": rules_enabled,
        },
        "periods": [{"code": p.code, "status": p.status} for p in periods],
        "accounts": [{
            "id": a.id, "code": a.code, "name": a.name, "cat": a.cat,
            "aux_types": a.aux_types or "",
        } for a in accounts],
        "options": {
            "invoice_types": INVOICE_TYPES,
            "directions": DIRECTIONS,
            "categories": CATEGORIES,
            "entry_statuses": ENTRY_STATUSES,
            "intake_statuses": ai_service.INTAKE_STATUS_LABELS,
            "item_statuses": ai_service.ITEM_STATUS_LABELS,
            "draft_statuses": ai_service.DRAFT_STATUS_LABELS,
            "sources": ai_service.SOURCE_LABELS,
        },
    }


# ------------------------------------------------------------------ 收件箱
@router.get("/intake")
def list_intake(status: str | None = None, page: int = Query(1, ge=1), size: int = Query(30, ge=1, le=100),
                db=Depends(get_db), user=Depends(current_user)):
    return ai_service.list_intake(db, status=status, page=page, size=size)


# ------------------------------------------------------------------ 飞书渠道
class FeishuConfigIn(BaseModel):
    enabled: bool = True
    mode: str = "long_connection"
    app_id: str = ""
    app_secret: str = ""
    verification_token: str = ""
    encrypt_key: str = ""
    reply_enabled: bool = True
    allowed_senders: list[str] = Field(default_factory=list)


class FeishuTestIn(BaseModel):
    app_id: str = ""
    app_secret: str = ""


@router.get("/feishu/status")
def feishu_status(user=Depends(current_user)):
    return feishu_service.public_status()


@router.post("/feishu/test")
def feishu_test(body: FeishuTestIn, user=Depends(current_user)):
    return feishu_service.test_connection(body.app_id, body.app_secret)


@router.put("/feishu/config")
def feishu_save_config(body: FeishuConfigIn, db=Depends(get_db), user=Depends(current_user)):
    try:
        cfg = feishu_service.save_config(body.model_dump(), user)
    except feishu_service.FeishuConfigError as e:
        raise HTTPException(400, str(e))
    db.add(AuditLog(
        user=user.get("username", ""), action="ai.feishu.config", target="feishu",
        detail=f"enabled={cfg['enabled']} mode={cfg['mode']} reply={cfg['reply_enabled']} allowed={len(cfg['allowed_senders'])}",
    ))
    db.commit()
    return feishu_service.public_status()


@router.post("/intake", status_code=201)
async def create_intake_upload(
    background_tasks: BackgroundTasks,
    files: list[UploadFile] | None = File(default=None),
    text: str = Form(""),
    channel: str = Form("web"),
    external_id: str = Form(""),
    sender: str = Form(""),
    subject: str = Form(""),
    db=Depends(get_db), user=Depends(current_user),
):
    incoming: list[tuple[str, bytes, str]] = []
    for f in files or []:
        content = await f.read()
        incoming.append((f.filename or "file", content, f.content_type or ""))
        await f.close()
    msg, job = ai_service.create_intake(
        db, channel=channel, text=text, files=incoming, user=user,
        external_id=external_id, sender=sender, subject=subject,
    )
    background_tasks.add_task(ai_service.process_intake_job, job.id)
    data = ai_service.get_intake_detail(db, msg.id)
    data["job_id"] = job.id
    return data


class IntakeTextIn(BaseModel):
    text: str = ""
    channel: str = "web"
    external_id: str = ""
    sender: str = ""
    subject: str = ""
    raw_payload: dict | None = None


@router.post("/intake/text", status_code=201)
def create_intake_text(background_tasks: BackgroundTasks, body: IntakeTextIn,
                       db=Depends(get_db), user=Depends(current_user)):
    msg, job = ai_service.create_intake(
        db, channel=body.channel, text=body.text, files=[], user=user,
        external_id=body.external_id, sender=body.sender, subject=body.subject,
        raw_payload=body.raw_payload,
    )
    background_tasks.add_task(ai_service.process_intake_job, job.id)
    data = ai_service.get_intake_detail(db, msg.id)
    data["job_id"] = job.id
    return data


@router.get("/intake/{intake_id}")
def get_intake(intake_id: int, db=Depends(get_db), user=Depends(current_user)):
    return ai_service.get_intake_detail(db, intake_id)


@router.post("/intake/{intake_id}/reprocess")
def reprocess_intake(intake_id: int, background_tasks: BackgroundTasks,
                     db=Depends(get_db), user=Depends(current_user)):
    msg, job = ai_service.enqueue_reprocess(db, intake_id, user)
    background_tasks.add_task(ai_service.process_intake_job, job.id)
    data = ai_service.get_intake_detail(db, intake_id)
    data["job_id"] = job.id
    return data


# ------------------------------------------------------------------ 批量导入
@router.post("/import/preview")
async def preview_import(file: UploadFile = File(...), db=Depends(get_db), user=Depends(current_user)):
    content = await file.read()
    await file.close()
    return ai_service.preview_import(db, file.filename or "import.xlsx", content)


@router.post("/import/commit")
async def commit_import(file: UploadFile = File(...), db=Depends(get_db), user=Depends(current_user)):
    content = await file.read()
    await file.close()
    filename = file.filename or "import.xlsx"
    meta = ai_service.save_intake_file(content, filename, "imports")
    try:
        batch = ai_service.commit_import(
            db, filename, content, stored_path=meta["stored_path"], sha256=meta["sha256"], user=user
        )
    except Exception:
        try:
            ai_service.resolve_stored_path(meta["stored_path"]).unlink(missing_ok=True)
        except Exception:
            pass
        raise
    return ai_service.batch_out(batch)


@router.get("/import/batches")
def list_import_batches(limit: int = Query(50, ge=1, le=200), db=Depends(get_db), user=Depends(current_user)):
    rows = db.scalars(
        select(InvoiceImportBatch).order_by(InvoiceImportBatch.id.desc()).limit(limit)
    ).all()
    return {"rows": [ai_service.batch_out(b) for b in rows]}


# ------------------------------------------------------------------ 发票台账
@router.get("/invoices")
def list_invoices(
    period: str | None = None, period_from: str | None = None, period_to: str | None = None,
    direction: str | None = None, category: str | None = None, invoice_type: str | None = None,
    entry_status: str | None = None, q: str | None = None,
    page: int = Query(1, ge=1), size: int = Query(50, ge=1, le=200),
    db=Depends(get_db), user=Depends(current_user),
):
    return ai_service.list_invoices(
        db, period=period, period_from=period_from, period_to=period_to, direction=direction,
        category=category, invoice_type=invoice_type, entry_status=entry_status, q=q,
        page=page, size=size,
    )


class ManualInvoiceIn(BaseModel):
    invoice_type: str = "normal"
    invoice_type_raw: str = ""
    invoice_code: str = ""
    invoice_number: str
    invoice_date: str
    seller_name: str = ""
    seller_tax_no: str = ""
    buyer_name: str = ""
    buyer_tax_no: str = ""
    amount: float = 0
    tax_amount: float = 0
    total_amount: float = 0
    tax_rate: int = 0
    direction: str = "input"
    category: str = "expense"
    invoice_status: str = "normal"
    remark: str = ""


@router.post("/invoices", status_code=201)
def create_invoice(body: ManualInvoiceIn, db=Depends(get_db), user=Depends(current_user)):
    data = body.model_dump()
    data.update({
        "amount_cents": to_cents(body.amount),
        "tax_cents": to_cents(body.tax_amount),
        "total_cents": to_cents(body.total_amount),
    })
    return ai_service.create_manual_invoice(db, data, user)


class InvoicePatchIn(BaseModel):
    direction: Optional[str] = None
    category: Optional[str] = None
    remark: Optional[str] = None


@router.get("/invoices/{invoice_id}")
def get_invoice(invoice_id: int, db=Depends(get_db), user=Depends(current_user)):
    return ai_service.get_invoice_detail(db, invoice_id)


@router.put("/invoices/{invoice_id}")
def update_invoice(invoice_id: int, body: InvoicePatchIn, db=Depends(get_db), user=Depends(current_user)):
    return ai_service.update_invoice(db, invoice_id, body.model_dump(exclude_unset=True), user)


@router.delete("/invoices/{invoice_id}")
def delete_invoice(invoice_id: int, db=Depends(get_db), user=Depends(current_user)):
    ai_service.delete_invoice(db, invoice_id, user)
    return {"ok": True}


@router.post("/invoices/{invoice_id}/generate-draft")
def generate_invoice_draft(invoice_id: int, db=Depends(get_db), user=Depends(current_user)):
    result = ai_service.generate_drafts(db, [invoice_id], user)
    if result["generated"]:
        return ai_service.get_draft_detail(db, result["generated"][0]["draft_id"])
    item = result["skipped"][0] if result["skipped"] else {"reason": "生成失败", "code": 400}
    raise HTTPException(int(item.get("code") or 400), item["reason"])


# ------------------------------------------------------------------ 凭证草稿
@router.get("/drafts")
def list_drafts(status: str | None = None, period: str | None = None, q: str | None = None,
                page: int = Query(1, ge=1), size: int = Query(50, ge=1, le=200),
                db=Depends(get_db), user=Depends(current_user)):
    return ai_service.list_drafts(db, status=status, period=period, q=q, page=page, size=size)


class DraftGenerateIn(BaseModel):
    invoice_ids: list[int] = Field(default_factory=list)


@router.post("/drafts/generate")
def generate_drafts(body: DraftGenerateIn, db=Depends(get_db), user=Depends(current_user)):
    return ai_service.generate_drafts(db, body.invoice_ids, user)


@router.get("/drafts/{draft_id}")
def get_draft(draft_id: int, db=Depends(get_db), user=Depends(current_user)):
    return ai_service.get_draft_detail(db, draft_id)


class DraftConfirmIn(BaseModel):
    vdate: Optional[str] = None


@router.post("/drafts/{draft_id}/confirm")
def confirm_draft(draft_id: int, body: DraftConfirmIn | None = None,
                  db=Depends(get_db), user=Depends(current_user)):
    draft, voucher = ai_service.confirm_draft(db, draft_id, user, body.vdate if body else None)
    return {
        "draft": ai_service.get_draft_detail(db, draft.id),
        "voucher": voucher_out(db, voucher),
    }


# ------------------------------------------------------------------ 核对中心
@router.get("/reconcile")
def reconcile(period: str, db=Depends(get_db), user=Depends(current_user)):
    if not re.match(r"^\d{4}-\d{2}$", period or ""):
        raise HTTPException(400, "期间格式应为 YYYY-MM")
    return ai_service.reconcile_summary(db, period)


# ------------------------------------------------------------------ AI 规则
@router.get("/rules")
def list_rules(db=Depends(get_db), user=Depends(current_user)):
    return {"rows": ai_service.list_rules(db)}


class RuleIn(BaseModel):
    code: str
    name: str
    priority: int = 0
    enabled: bool = True
    direction: str = ""
    category: str = ""
    keyword: str = ""
    debit_account_id: int
    credit_account_id: int
    is_default: bool = False
    remark: str = ""


class RulePatchIn(BaseModel):
    code: Optional[str] = None
    name: Optional[str] = None
    priority: Optional[int] = None
    enabled: Optional[bool] = None
    direction: Optional[str] = None
    category: Optional[str] = None
    keyword: Optional[str] = None
    debit_account_id: Optional[int] = None
    credit_account_id: Optional[int] = None
    is_default: Optional[bool] = None
    remark: Optional[str] = None


@router.post("/rules", status_code=201)
def create_rule(body: RuleIn, db=Depends(get_db), user=Depends(current_user)):
    return ai_service.create_rule(db, body.model_dump(), user)


@router.put("/rules/{rule_id}")
def update_rule(rule_id: int, body: RulePatchIn, db=Depends(get_db), user=Depends(current_user)):
    return ai_service.update_rule(db, rule_id, body.model_dump(exclude_unset=True), user)


@router.delete("/rules/{rule_id}")
def delete_rule(rule_id: int, db=Depends(get_db), user=Depends(current_user)):
    ai_service.delete_rule(db, rule_id, user)
    return {"ok": True}