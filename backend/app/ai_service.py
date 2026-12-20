"""AI 财税域服务层：收件箱、批量导入、发票台账、凭证草稿、核对与规则。

路由层只做 HTTP 参数/响应转换；业务不变量都在这里维护：
- 发票唯一键 = (invoice_type, invoice_code, invoice_number)；
- 附件保存在 data/intake/ 下，数据库只存相对路径和 SHA-256；
- 草稿生成只负责「进项 + 费用票据」，存货/销售/固定资产走各自业务模块；
- 发票「已入账」完全由 invoice_voucher_link -> voucher.status 派生；
- 确认草稿时创建正式凭证（source=ai, status=draft），由人工在凭证页审核入账。
"""
from __future__ import annotations

import hashlib
import re
import uuid
from datetime import date, datetime
from pathlib import Path

from sqlalchemy import case, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import ai_parsers, calc, tax_policy
from .ai_rules import (
    CATEGORIES,
    DIRECTIONS,
    ENTRY_STATUSES,
    INVOICE_TYPES,
    match_rule,
    rule_out,
    validate_rule_data,
    RuleValidationError,
)
from .db import DATA_DIR, SessionLocal
from .models import BOOKED_STATUSES, Account, AuditLog, Company, Period, Voucher, VoucherLine
from .models_ai import (
    AccountingRule,
    IntakeItem,
    IntakeJob,
    IntakeMessage,
    Invoice,
    InvoiceAttachment,
    InvoiceDraft,
    InvoiceDraftLine,
    InvoiceImportBatch,
    InvoiceLine,
    InvoiceVoucherLink,
)
from .util import from_cents, period_of

INVOICE_STATUS_LABELS = {"normal": "正常", "red": "红字", "void": "作废"}
INTAKE_STATUS_LABELS = {
    "queued": "排队中", "processing": "处理中", "done": "已完成", "partial": "部分异常", "failed": "失败",
}
ITEM_STATUS_LABELS = {
    "pending": "待处理", "imported": "已入台账", "duplicate": "重复跳过",
    "needs_review": "待补充要素", "failed": "识别失败",
}
DRAFT_STATUS_LABELS = {"pending": "待确认", "confirmed": "已生成凭证", "cancelled": "已取消"}
SOURCE_LABELS = {
    "web": "网页上传", "feishu": "飞书", "wecom": "企业微信", "wechat": "微信",
    "api": "开放 API", "email": "邮箱", "excel": "Excel 导入", "csv": "CSV 导入",
    "xml": "XML 导入", "pdf": "PDF 识别", "text": "文字识别", "manual": "手工补录",
}
CHANNELS = {"web", "feishu", "wecom", "wechat", "api", "email"}


class AiError(ValueError):
    """业务错误；路由层按 status_code 转为 HTTP 错误。"""

    status_code = 400


class AiNotFound(AiError):
    status_code = 404


class AiConflict(AiError):
    status_code = 409


class AiRuleSkip(AiError):
    """当前发票不适合直接生成 AI 凭证草稿（应走其他业务模块）。"""


# ------------------------------------------------------------------ 基础工具
def _audit(db: Session, user, action: str, target="", detail: str = "") -> None:
    username = user.get("username", "") if isinstance(user, dict) else str(user or "")
    db.add(AuditLog(user=username, action=action, target=str(target), detail=detail))


def get_company(db: Session) -> Company:
    comp = db.scalar(select(Company).limit(1))
    if not comp:
        raise AiError("尚未建账，无法使用 AI 财税模块")
    return comp


def _intake_root() -> Path:
    return Path(DATA_DIR) / "intake"


def _safe_filename(name: str) -> str:
    raw = Path(str(name or "file")).name
    raw = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", raw).strip(" .")
    if not raw:
        raw = "file"
    stem, dot, ext = raw.rpartition(".")
    if not dot:
        return raw[:120]
    ext = "." + ext.lower()
    return ((stem or "file")[:100] + ext)[:120]


def save_intake_file(content: bytes, filename: str, subdir: str = "messages") -> dict:
    """安全保存附件到 data/intake/<subdir>/<uuid>/<filename>，返回相对路径与摘要。"""
    if len(content) > ai_parsers.MAX_UPLOAD_BYTES:
        raise AiError("文件超过 20MB 上限")
    safe_name = _safe_filename(filename)
    ext = Path(safe_name).suffix.lower()
    folder = _intake_root() / subdir / uuid.uuid4().hex[:16]
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / safe_name
    root = _intake_root().resolve()
    if not target.resolve().is_relative_to(root):
        raise AiError("附件路径不合法")
    target.write_bytes(content)
    rel = target.resolve().relative_to(Path(DATA_DIR).resolve()).as_posix()
    return {
        "filename": safe_name,
        "stored_path": rel,
        "size_bytes": len(content),
        "sha256": hashlib.sha256(content).hexdigest(),
        "ext": ext,
    }


def resolve_stored_path(rel_path: str) -> Path:
    root = _intake_root().resolve()
    p = (Path(DATA_DIR) / rel_path).resolve()
    if not p.is_relative_to(root):
        raise AiError("附件路径不合法")
    return p


# ------------------------------------------------------------------ 发票构造与序列化
def _infer_direction_category(cand: dict, company: Company) -> tuple[str, str, list[str]]:
    warnings: list[str] = []
    direction = (cand.get("direction") or "").strip()
    if direction not in DIRECTIONS:
        buyer = (cand.get("buyer_tax_no") or "").upper()
        seller = (cand.get("seller_tax_no") or "").upper()
        comp_tax = (company.tax_no or "").upper()
        if comp_tax and buyer == comp_tax:
            direction = "input"
        elif comp_tax and seller == comp_tax:
            direction = "output"
        else:
            direction = "input"
            warnings.append("未匹配到本公司税号，默认按进项处理，请复核进销项方向")
    category = (cand.get("category") or "").strip()
    if category not in CATEGORIES:
        category = "inventory_sales" if direction == "output" else "expense"
    return direction, category, warnings


def _candidate_identity(cand: dict) -> tuple[str, str, str]:
    return (
        str(cand.get("invoice_type") or "normal"),
        str(cand.get("invoice_code") or ""),
        str(cand.get("invoice_number") or "").upper(),
    )


def _make_invoice(cand: dict, company: Company, *, source: str, created_by: str = "",
                  source_batch_id: int | None = None, source_intake_id: int = 0,
                  source_item_id: int = 0) -> Invoice:
    direction, category, infer_warnings = _infer_direction_category(cand, company)
    warnings = list(cand.get("warnings") or []) + infer_warnings
    raw_data = dict(cand.get("raw_data") or {})
    raw_data["_warnings"] = warnings
    inv_date = date.fromisoformat(cand["invoice_date"])
    inv = Invoice(
        invoice_type=cand.get("invoice_type") or "normal",
        invoice_type_raw=(cand.get("invoice_type_raw") or "")[:80],
        invoice_code=(cand.get("invoice_code") or "")[:20],
        invoice_number=(cand.get("invoice_number") or "").upper()[:30],
        invoice_date=inv_date,
        period=period_of(inv_date),
        seller_name=(cand.get("seller_name") or "")[:200],
        seller_tax_no=(cand.get("seller_tax_no") or "")[:40],
        buyer_name=(cand.get("buyer_name") or "")[:200],
        buyer_tax_no=(cand.get("buyer_tax_no") or "")[:40],
        amount_cents=int(cand.get("amount_cents") or 0),
        tax_cents=int(cand.get("tax_cents") or 0),
        total_cents=int(cand.get("total_cents") or 0),
        tax_rate=int(cand.get("tax_rate") or 0),
        direction=direction,
        category=category,
        invoice_status=cand.get("invoice_status") or "normal",
        source=source,
        source_batch_id=source_batch_id,
        source_intake_id=int(source_intake_id or 0),
        source_item_id=int(source_item_id or 0),
        remark=(cand.get("remark") or "")[:300],
        raw_data=raw_data,
        created_by=created_by,
    )
    for i, l in enumerate(cand.get("lines") or [], 1):
        inv.lines.append(InvoiceLine(
            line_no=i,
            item_name=(l.get("item_name") or "")[:200],
            spec=(l.get("spec") or "")[:120],
            unit=(l.get("unit") or "")[:20],
            qty=int(l.get("qty") or 0),
            unit_price_cents=int(l.get("unit_price_cents") or 0),
            amount_cents=int(l.get("amount_cents") or 0),
            tax_rate=int(l.get("tax_rate") or 0),
            tax_cents=int(l.get("tax_cents") or 0),
            remark=(l.get("remark") or "")[:200],
        ))
    return inv


def _find_existing(db: Session, identity: tuple[str, str, str]) -> Invoice | None:
    itype, code, number = identity
    return db.scalar(select(Invoice).where(
        Invoice.invoice_type == itype,
        Invoice.invoice_code == code,
        Invoice.invoice_number == number,
    ))


def _existing_identities(db: Session, candidates: list[dict]) -> set[tuple[str, str, str]]:
    numbers = sorted({str(c.get("invoice_number") or "").upper() for c in candidates if c.get("invoice_number")})
    found: set[tuple[str, str, str]] = set()
    for i in range(0, len(numbers), 400):
        chunk = numbers[i:i + 400]
        for itype, code, number in db.execute(
            select(Invoice.invoice_type, Invoice.invoice_code, Invoice.invoice_number)
            .where(Invoice.invoice_number.in_(chunk))
        ).all():
            found.add((itype, code, number))
    return found


def _invoice_warnings(inv: Invoice) -> list[str]:
    raw = inv.raw_data or {}
    return list(raw.get("_warnings") or [])


def _entry_states(db: Session, invoices: list[Invoice]) -> dict[int, dict]:
    ids = [i.id for i in invoices]
    if not ids:
        return {}
    links = {l.invoice_id: l for l in db.scalars(
        select(InvoiceVoucherLink).where(InvoiceVoucherLink.invoice_id.in_(ids))
    ).all()}
    vids = [l.voucher_id for l in links.values() if l.voucher_id]
    vouchers = {v.id: v for v in db.scalars(select(Voucher).where(Voucher.id.in_(vids))).all()} if vids else {}
    drafts = {d.invoice_id: d for d in db.scalars(
        select(InvoiceDraft).where(InvoiceDraft.invoice_id.in_(ids))
    ).all()}

    out: dict[int, dict] = {}
    for inv in invoices:
        link = links.get(inv.id)
        voucher = vouchers.get(link.voucher_id) if link else None
        active_voucher = voucher if voucher and voucher.status != "void" else None
        draft = drafts.get(inv.id)
        if active_voucher:
            if active_voucher.status in BOOKED_STATUSES:
                code = "booked"
            elif active_voucher.status == "draft":
                code = "voucher_draft"
            else:
                code = "booked"
        elif draft and draft.status == "pending":
            code = "draft_ready"
        else:
            code = "unbooked"
        can_generate = (
            inv.direction == "input" and inv.category == "expense" and inv.invoice_status != "void"
            and code in ("unbooked", "draft_ready")
        )
        out[inv.id] = {
            "entry_status": code,
            "entry_status_label": ENTRY_STATUSES.get(code, code),
            "can_generate_draft": can_generate,
            "draft_id": draft.id if draft else None,
            "draft_status": draft.status if draft else None,
            "draft_status_label": DRAFT_STATUS_LABELS.get(draft.status, "") if draft else "",
            "voucher_id": active_voucher.id if active_voucher else None,
            "voucher_no": f"{active_voucher.word}-{active_voucher.seq:04d}" if active_voucher else "",
            "voucher_status": active_voucher.status if active_voucher else "",
            "voucher_period": active_voucher.period if active_voucher else "",
        }
    return out


def invoice_out(inv: Invoice, state: dict | None = None) -> dict:
    state = state or {}
    return {
        "id": inv.id,
        "invoice_type": inv.invoice_type,
        "invoice_type_label": INVOICE_TYPES.get(inv.invoice_type, inv.invoice_type),
        "invoice_type_raw": inv.invoice_type_raw,
        "invoice_code": inv.invoice_code,
        "invoice_number": inv.invoice_number,
        "invoice_date": inv.invoice_date.isoformat() if inv.invoice_date else "",
        "period": inv.period,
        "seller_name": inv.seller_name,
        "seller_tax_no": inv.seller_tax_no,
        "buyer_name": inv.buyer_name,
        "buyer_tax_no": inv.buyer_tax_no,
        "amount": from_cents(inv.amount_cents),
        "tax_amount": from_cents(inv.tax_cents),
        "total_amount": from_cents(inv.total_cents),
        "tax_rate": inv.tax_rate,
        "direction": inv.direction,
        "direction_label": DIRECTIONS.get(inv.direction, inv.direction),
        "category": inv.category,
        "category_label": CATEGORIES.get(inv.category, inv.category),
        "invoice_status": inv.invoice_status,
        "invoice_status_label": INVOICE_STATUS_LABELS.get(inv.invoice_status, inv.invoice_status),
        "source": inv.source,
        "source_label": SOURCE_LABELS.get(inv.source, inv.source),
        "source_batch_id": inv.source_batch_id,
        "source_intake_id": inv.source_intake_id,
        "remark": inv.remark,
        "warnings": _invoice_warnings(inv),
        "created_by": inv.created_by,
        "created_at": inv.created_at.isoformat() if inv.created_at else "",
        "updated_at": inv.updated_at.isoformat() if inv.updated_at else "",
        **state,
    }


def _account_map(db: Session) -> dict[int, Account]:
    return {a.id: a for a in db.scalars(select(Account)).all()}


def draft_out(db: Session, draft: InvoiceDraft, *, inv: Invoice | None = None,
              accounts: dict[int, Account] | None = None, state: dict | None = None) -> dict:
    inv = inv or db.get(Invoice, draft.invoice_id)
    accounts = accounts if accounts is not None else _account_map(db)
    if state is None:
        state = _entry_states(db, [inv]).get(inv.id, {}) if inv else {}
    lines = []
    for l in draft.lines:
        acc = accounts.get(l.account_id)
        lines.append({
            "id": l.id,
            "line_no": l.line_no,
            "summary": l.summary,
            "account_id": l.account_id,
            "account_code": acc.code if acc else "",
            "account_name": acc.name if acc else "",
            "debit": from_cents(l.debit_cents),
            "credit": from_cents(l.credit_cents),
            "aux_type": l.aux_type,
            "aux_name": l.aux_name,
            "tax_rate": l.tax_rate,
            "remark": l.remark,
        })
    return {
        "id": draft.id,
        "invoice_id": draft.invoice_id,
        "status": draft.status,
        "status_label": DRAFT_STATUS_LABELS.get(draft.status, draft.status),
        "rule_id": draft.rule_id,
        "rule_name": draft.rule_name,
        "confidence": draft.confidence,
        "warnings": list(draft.warnings or []),
        "total_debit": from_cents(draft.total_debit_cents),
        "total_credit": from_cents(draft.total_credit_cents),
        "voucher_id": draft.voucher_id,
        "voucher_no": state.get("voucher_no", ""),
        "voucher_status": state.get("voucher_status", ""),
        "confirmed_by": draft.confirmed_by,
        "confirmed_at": draft.confirmed_at.isoformat() if draft.confirmed_at else "",
        "created_by": draft.created_by,
        "created_at": draft.created_at.isoformat() if draft.created_at else "",
        "updated_at": draft.updated_at.isoformat() if draft.updated_at else "",
        "lines": lines,
        "invoice": invoice_out(inv, state) if inv else None,
    }


def batch_out(batch: InvoiceImportBatch) -> dict:
    return {
        "id": batch.id,
        "filename": batch.filename,
        "format": batch.format,
        "status": batch.status,
        "total_rows": batch.total_rows,
        "inserted_count": batch.inserted_count,
        "duplicate_count": batch.duplicate_count,
        "error_count": batch.error_count,
        "errors": list(batch.errors or [])[:100],
        "sha256": batch.sha256,
        "created_by": batch.created_by,
        "created_at": batch.created_at.isoformat() if batch.created_at else "",
        "completed_at": batch.completed_at.isoformat() if batch.completed_at else "",
    }


def intake_out(msg: IntakeMessage, *, with_items: bool = True) -> dict:
    data = {
        "id": msg.id,
        "channel": msg.channel,
        "channel_label": SOURCE_LABELS.get(msg.channel, msg.channel),
        "external_id": msg.external_id,
        "sender": msg.sender,
        "subject": msg.subject,
        "text": msg.text[:2000] if msg.text else "",
        "status": msg.status,
        "status_label": INTAKE_STATUS_LABELS.get(msg.status, msg.status),
        "item_count": msg.item_count,
        "error": msg.error,
        "created_by": msg.created_by,
        "created_at": msg.created_at.isoformat() if msg.created_at else "",
        "updated_at": msg.updated_at.isoformat() if msg.updated_at else "",
    }
    if with_items:
        data["items"] = [{
            "id": it.id,
            "kind": it.kind,
            "filename": it.filename,
            "mime": it.mime,
            "size_bytes": it.size_bytes,
            "sha256": it.sha256,
            "text": (it.text or "")[:2000],
            "status": it.status,
            "status_label": ITEM_STATUS_LABELS.get(it.status, it.status),
            "parser": it.parser,
            "confidence": it.confidence,
            "invoice_id": it.invoice_id,
            "parsed_data": it.parsed_data,
            "error": it.error,
            "created_at": it.created_at.isoformat() if it.created_at else "",
        } for it in msg.items]
    return data


# ------------------------------------------------------------------ 批量导入
MAPPING_LABELS = {
    "invoice_type": "发票种类", "invoice_code": "发票代码", "invoice_number": "发票号码",
    "invoice_date": "开票日期", "seller_name": "销售方名称", "seller_tax_no": "销售方税号",
    "buyer_name": "购买方名称", "buyer_tax_no": "购买方税号", "amount_cents": "金额",
    "tax_cents": "税额", "total_cents": "价税合计", "tax_rate": "税率",
    "item_name": "项目名称", "remark": "备注", "direction": "进销项",
    "category": "费用类别", "invoice_status": "发票状态", "spec": "规格型号",
    "unit": "单位", "qty": "数量", "unit_price": "单价",
}


def preview_import(db: Session, filename: str, content: bytes) -> dict:
    company = get_company(db)
    try:
        parsed = ai_parsers.parse_tabular(filename, content)
    except ai_parsers.ParseError as e:
        raise AiError(str(e))
    existing = _existing_identities(db, parsed["candidates"])
    seen: set[tuple[str, str, str]] = set()
    rows = []
    db_dups = file_dups = 0
    for cand in parsed["candidates"]:
        ident = _candidate_identity(cand)
        db_dup = ident in existing
        file_dup = ident in seen
        if db_dup:
            db_dups += 1
        elif file_dup:
            file_dups += 1
        seen.add(ident)
        direction, category, infer_warnings = _infer_direction_category(cand, company)
        row_no = (cand.get("raw_data") or {}).get("_row")
        rows.append({
            "row": row_no,
            "invoice_type": cand["invoice_type"],
            "invoice_type_label": INVOICE_TYPES.get(cand["invoice_type"], cand["invoice_type"]),
            "invoice_code": cand["invoice_code"],
            "invoice_number": cand["invoice_number"],
            "invoice_date": cand["invoice_date"],
            "seller_name": cand["seller_name"],
            "buyer_name": cand["buyer_name"],
            "amount": from_cents(cand["amount_cents"]),
            "tax_amount": from_cents(cand["tax_cents"]),
            "total_amount": from_cents(cand["total_cents"]),
            "direction": direction,
            "direction_label": DIRECTIONS.get(direction, direction),
            "category": category,
            "category_label": CATEGORIES.get(category, category),
            "invoice_status": cand["invoice_status"],
            "db_duplicate": db_dup,
            "file_duplicate": file_dup,
            "will_import": not db_dup and not file_dup,
            "warnings": list(cand.get("warnings") or []) + infer_warnings,
        })
    return {
        "filename": filename,
        "format": parsed["format"],
        "header_row": parsed["header_row"],
        "columns": parsed["columns"],
        "mapping": [
            {"field": k, "label": MAPPING_LABELS.get(k, k), "column": v}
            for k, v in parsed["mapping"].items()
        ],
        "total_rows": parsed["total_rows"],
        "valid_count": len(parsed["candidates"]),
        "error_count": len(parsed["errors"]),
        "existing_duplicate_count": db_dups,
        "file_duplicate_count": file_dups,
        "will_import_count": len(parsed["candidates"]) - db_dups - file_dups,
        "errors": parsed["errors"][:200],
        "preview": rows[:100],
        "confidence": parsed["confidence"],
    }


def commit_import(db: Session, filename: str, content: bytes, *, stored_path: str, sha256: str,
                  user: dict) -> InvoiceImportBatch:
    company = get_company(db)
    try:
        parsed = ai_parsers.parse_tabular(filename, content)
    except ai_parsers.ParseError as e:
        raise AiError(str(e))

    batch = InvoiceImportBatch(
        filename=_safe_filename(filename), stored_path=stored_path, sha256=sha256,
        format=parsed["format"], status="imported", total_rows=parsed["total_rows"],
        created_by=user.get("username", ""), created_at=datetime.now(),
    )
    db.add(batch)
    db.flush()

    existing = _existing_identities(db, parsed["candidates"])
    seen: set[tuple[str, str, str]] = set()
    errors: list[dict] = list(parsed["errors"])
    inserted = duplicates = 0
    for idx, cand in enumerate(parsed["candidates"], 1):
        ident = _candidate_identity(cand)
        row_no = (cand.get("raw_data") or {}).get("_row") or idx
        if ident in existing or ident in seen:
            duplicates += 1
            continue
        try:
            inv = _make_invoice(
                cand, company, source=parsed["format"], created_by=user.get("username", ""),
                source_batch_id=batch.id,
            )
            db.add(inv)
            seen.add(ident)
            inserted += 1
        except Exception as e:  # 单行构造失败只记录错误，不拖垮整批
            errors.append({"row": row_no, "message": f"导入失败：{e}"})
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise AiConflict("导入过程中发现并发重复数据，本批次已回滚，请重新提交")

    batch.inserted_count = inserted
    batch.duplicate_count = duplicates
    batch.error_count = len(errors)
    batch.errors = errors[:500]
    batch.total_rows = parsed["total_rows"]
    batch.status = "imported" if (inserted > 0 or duplicates > 0) else "failed"
    batch.completed_at = datetime.now()
    _audit(db, user, "ai.import.commit", f"batch:{batch.id}",
           f"{batch.filename}: +{inserted} 重复{duplicates} 错误{batch.error_count}")
    db.commit()
    db.refresh(batch)
    return batch


# ------------------------------------------------------------------ 发票台账
def list_invoices(db: Session, *, period: str | None = None, period_from: str | None = None,
                  period_to: str | None = None, direction: str | None = None,
                  category: str | None = None, invoice_type: str | None = None,
                  entry_status: str | None = None, q: str | None = None,
                  page: int = 1, size: int = 50) -> dict:
    stmt = select(Invoice)
    if period:
        stmt = stmt.where(Invoice.period == period)
    if period_from:
        stmt = stmt.where(Invoice.period >= period_from)
    if period_to:
        stmt = stmt.where(Invoice.period <= period_to)
    if direction:
        stmt = stmt.where(Invoice.direction == direction)
    if category:
        stmt = stmt.where(Invoice.category == category)
    if invoice_type:
        stmt = stmt.where(Invoice.invoice_type == invoice_type)
    if q:
        like = f"%{q}%"
        stmt = stmt.where(
            Invoice.invoice_number.like(like) | Invoice.invoice_code.like(like)
            | Invoice.seller_name.like(like) | Invoice.buyer_name.like(like)
            | Invoice.remark.like(like)
        )
    stmt = stmt.order_by(Invoice.invoice_date.desc(), Invoice.id.desc())
    total = int(db.scalar(select(func.count()).select_from(stmt.subquery())) or 0)

    # 需要按派生状态筛选时，先取出候选并计算状态；常规场景数据量有限时也可接受。
    if entry_status:
        all_rows = list(db.scalars(stmt).all())
        states = _entry_states(db, all_rows)
        filtered = [(inv, states[inv.id]) for inv in all_rows if states[inv.id]["entry_status"] == entry_status]
        total = len(filtered)
        page_rows = filtered[(page - 1) * size: page * size]
    else:
        rows = list(db.scalars(stmt.offset((page - 1) * size).limit(size)).all())
        states = _entry_states(db, rows)
        page_rows = [(inv, states[inv.id]) for inv in rows]

    # 汇总按当前筛选条件（不受分页影响），用 SQL 聚合，不把整表对象读进内存
    def _q_filters(stmt):
        if period:
            stmt = stmt.where(Invoice.period == period)
        if period_from:
            stmt = stmt.where(Invoice.period >= period_from)
        if period_to:
            stmt = stmt.where(Invoice.period <= period_to)
        if direction:
            stmt = stmt.where(Invoice.direction == direction)
        if category:
            stmt = stmt.where(Invoice.category == category)
        if invoice_type:
            stmt = stmt.where(Invoice.invoice_type == invoice_type)
        if q:
            like = f"%{q}%"
            stmt = stmt.where(
                Invoice.invoice_number.like(like) | Invoice.invoice_code.like(like)
                | Invoice.seller_name.like(like) | Invoice.buyer_name.like(like)
                | Invoice.remark.like(like)
            )
        return stmt

    sum_stmt = _q_filters(select(
        func.count(Invoice.id),
        func.coalesce(func.sum(Invoice.amount_cents), 0),
        func.coalesce(func.sum(Invoice.tax_cents), 0),
        func.coalesce(func.sum(Invoice.total_cents), 0),
        func.coalesce(func.sum(case((Invoice.direction == "input", Invoice.total_cents), else_=0)), 0),
        func.coalesce(func.sum(case((Invoice.direction == "output", Invoice.total_cents), else_=0)), 0),
    ).select_from(Invoice).where(Invoice.invoice_status != "void"))
    s_count, s_amount, s_tax, s_total, s_input, s_output = db.execute(sum_stmt).one()
    summary = {
        "count": int(s_count or 0),
        "amount": from_cents(int(s_amount or 0)),
        "tax_amount": from_cents(int(s_tax or 0)),
        "total_amount": from_cents(int(s_total or 0)),
        "input_total": from_cents(int(s_input or 0)),
        "output_total": from_cents(int(s_output or 0)),
    }
    return {
        "total": total, "page": page, "size": size,
        "summary": summary,
        "rows": [invoice_out(inv, st) for inv, st in page_rows],
    }


def get_invoice_detail(db: Session, invoice_id: int) -> dict:
    inv = db.get(Invoice, invoice_id)
    if not inv:
        raise AiNotFound("发票不存在")
    state = _entry_states(db, [inv]).get(inv.id, {})
    data = invoice_out(inv, state)
    data["lines"] = [{
        "id": l.id, "line_no": l.line_no, "item_name": l.item_name, "spec": l.spec,
        "unit": l.unit, "qty": (l.qty or 0) / 1000, "unit_price": from_cents(l.unit_price_cents),
        "amount": from_cents(l.amount_cents), "tax_rate": l.tax_rate,
        "tax_amount": from_cents(l.tax_cents), "remark": l.remark,
    } for l in inv.lines]
    data["attachments"] = [{
        "id": a.id, "filename": a.filename, "mime": a.mime, "size_bytes": a.size_bytes,
        "sha256": a.sha256, "created_at": a.created_at.isoformat() if a.created_at else "",
    } for a in inv.attachments]
    draft = db.scalar(select(InvoiceDraft).where(InvoiceDraft.invoice_id == inv.id))
    data["draft"] = draft_out(db, draft, inv=inv, state=state) if draft else None
    return data


def create_manual_invoice(db: Session, data: dict, user: dict) -> dict:
    company = get_company(db)
    number = str(data.get("invoice_number") or "").strip().upper()
    if not number:
        raise AiError("发票号码不能为空")
    try:
        inv_date = date.fromisoformat(str(data.get("invoice_date") or "")[:10])
    except ValueError:
        raise AiError("开票日期格式不正确，应为 YYYY-MM-DD")
    amount = int(data.get("amount_cents") or 0)
    tax = int(data.get("tax_cents") or 0)
    total = int(data.get("total_cents") or 0)
    if not total and not amount and not tax:
        raise AiError("金额不能全为零")
    if total == 0 and (amount or tax):
        total = amount + tax
    if amount == 0 and tax == 0:
        amount = total - tax
    if abs((amount + tax) - total) > 1:
        raise AiError("金额勾稽不符：不含税金额 + 税额 应等于价税合计")
    invoice_type = data.get("invoice_type") or "normal"
    if invoice_type not in INVOICE_TYPES:
        raise AiError("未知发票种类")
    invoice_code = str(data.get("invoice_code") or "").strip()
    ident = (invoice_type, invoice_code, number)
    if _find_existing(db, ident):
        raise AiConflict(f"发票 {invoice_code or '数电'} {number} 已存在，不能重复录入")
    direction = data.get("direction") or "input"
    if direction not in DIRECTIONS:
        raise AiError("方向只能为 input 或 output")
    category = data.get("category") or ("inventory_sales" if direction == "output" else "expense")
    if category not in CATEGORIES:
        raise AiError("未知票据分类")
    inv = Invoice(
        invoice_type=invoice_type, invoice_type_raw=data.get("invoice_type_raw") or "",
        invoice_code=invoice_code[:20], invoice_number=number[:30], invoice_date=inv_date,
        period=period_of(inv_date), seller_name=(data.get("seller_name") or "")[:200],
        seller_tax_no=(data.get("seller_tax_no") or "").strip().upper()[:40],
        buyer_name=(data.get("buyer_name") or "")[:200],
        buyer_tax_no=(data.get("buyer_tax_no") or "").strip().upper()[:40],
        amount_cents=amount, tax_cents=tax, total_cents=total,
        tax_rate=int(data.get("tax_rate") or 0), direction=direction, category=category,
        invoice_status=data.get("invoice_status") or ("red" if total < 0 else "normal"),
        source="manual", remark=(data.get("remark") or "")[:300],
        raw_data={"_warnings": []}, created_by=user.get("username", ""),
    )
    db.add(inv)
    db.flush()
    _audit(db, user, "ai.invoice.create", f"invoice:{inv.id}", f"{invoice_code} {number}")
    db.commit()
    db.refresh(inv)
    return get_invoice_detail(db, inv.id)


def update_invoice(db: Session, invoice_id: int, data: dict, user: dict) -> dict:
    inv = db.get(Invoice, invoice_id)
    if not inv:
        raise AiNotFound("发票不存在")
    state = _entry_states(db, [inv])[inv.id]
    new_direction = data.get("direction", inv.direction)
    new_category = data.get("category", inv.category)
    if new_direction not in DIRECTIONS:
        raise AiError("方向只能为 input（进项）或 output（销项）")
    if new_category not in CATEGORIES:
        raise AiError("未知票据分类")
    if (new_direction != inv.direction or new_category != inv.category) and state["entry_status"] in ("voucher_draft", "booked"):
        raise AiConflict("该发票已关联凭证，不能修改进销项方向或票据分类；请先处理关联凭证")
    changed = new_direction != inv.direction or new_category != inv.category
    inv.direction = new_direction
    inv.category = new_category
    if "remark" in data:
        inv.remark = str(data.get("remark") or "")[:300]
    if changed:
        # 分类/方向变化后，旧的待确认草稿不再适用，直接清掉避免误确认
        old_draft = db.scalar(select(InvoiceDraft).where(
            InvoiceDraft.invoice_id == inv.id, InvoiceDraft.status == "pending"
        ))
        if old_draft:
            db.delete(old_draft)
    db.flush()
    _audit(db, user, "ai.invoice.update", f"invoice:{inv.id}",
           f"direction={inv.direction} category={inv.category}")
    db.commit()
    return get_invoice_detail(db, inv.id)


def delete_invoice(db: Session, invoice_id: int, user: dict) -> None:
    inv = db.get(Invoice, invoice_id)
    if not inv:
        raise AiNotFound("发票不存在")
    state = _entry_states(db, [inv])[inv.id]
    if state["entry_status"] in ("voucher_draft", "booked"):
        raise AiConflict("该发票已关联凭证，不能删除；请先在凭证页处理关联凭证")
    # 先清掉草稿/关联残留，再删除发票（SQLite 外键级联兜底）
    for link in db.scalars(select(InvoiceVoucherLink).where(InvoiceVoucherLink.invoice_id == inv.id)).all():
        db.delete(link)
    for draft in db.scalars(select(InvoiceDraft).where(InvoiceDraft.invoice_id == inv.id)).all():
        db.delete(draft)
    label = f"{inv.invoice_code} {inv.invoice_number}".strip()
    db.delete(inv)
    _audit(db, user, "ai.invoice.delete", f"invoice:{invoice_id}", label)
    db.commit()


# ------------------------------------------------------------------ 凭证草稿
def _active_voucher_for_invoice(db: Session, invoice_id: int) -> tuple[InvoiceVoucherLink | None, Voucher | None]:
    link = db.scalar(select(InvoiceVoucherLink).where(InvoiceVoucherLink.invoice_id == invoice_id))
    if not link:
        return None, None
    voucher = db.get(Voucher, link.voucher_id)
    if voucher and voucher.status != "void":
        return link, voucher
    return link, None


def _account_required(db: Session, account_id: int, label: str) -> Account:
    acc = db.get(Account, account_id)
    if not acc:
        raise AiError(f"{label}不存在（ID={account_id}）")
    if not acc.enabled:
        raise AiError(f"{label}「{acc.code} {acc.name}」已停用")
    if not acc.is_leaf:
        raise AiError(f"{label}「{acc.code} {acc.name}」不是明细科目")
    return acc


def _build_draft_lines(db: Session, invoice: Invoice, rule: AccountingRule, taxpayer: str,
                       accounts: dict[int, Account], is_default: bool = False) -> tuple[list[dict], list[str], int]:
    warnings = list(_invoice_warnings(invoice))
    debit_acc = _account_required(db, rule.debit_account_id, "规则借方科目")
    credit_acc = _account_required(db, rule.credit_account_id, "规则贷方科目")
    summary = f"{rule.name}·{invoice.seller_name or invoice.invoice_number}"[:200]
    aux_type = "supplier" if "supplier" in (credit_acc.aux_types or "") else ""
    aux_name = invoice.seller_name[:120] if aux_type else ""

    deductible = (
        taxpayer == "general" and invoice.invoice_type == "special"
        and invoice.tax_cents != 0 and invoice.invoice_status != "void"
    )
    lines: list[dict] = []
    if deductible:
        input_acc = db.scalar(select(Account).where(Account.code == "2221.01.01"))
        if not input_acc or not input_acc.enabled or not input_acc.is_leaf:
            raise AiError("进项税额科目 2221.01.01 未配置或不可用")
        if invoice.amount_cents:
            lines.append({
                "summary": summary, "account_id": debit_acc.id,
                "debit_cents": invoice.amount_cents, "credit_cents": 0,
                "aux_type": "", "aux_name": "", "tax_rate": 0,
            })
        if invoice.tax_cents:
            lines.append({
                "summary": f"进项税额·{invoice.seller_name or invoice.invoice_number}"[:200],
                "account_id": input_acc.id, "debit_cents": invoice.tax_cents, "credit_cents": 0,
                "aux_type": "", "aux_name": "", "tax_rate": invoice.tax_rate,
            })
        lines.append({
            "summary": summary, "account_id": credit_acc.id,
            "debit_cents": 0, "credit_cents": invoice.total_cents,
            "aux_type": aux_type, "aux_name": aux_name, "tax_rate": 0,
        })
    else:
        lines.append({
            "summary": summary, "account_id": debit_acc.id,
            "debit_cents": invoice.total_cents, "credit_cents": 0,
            "aux_type": "", "aux_name": "", "tax_rate": 0,
        })
        lines.append({
            "summary": summary, "account_id": credit_acc.id,
            "debit_cents": 0, "credit_cents": invoice.total_cents,
            "aux_type": aux_type, "aux_name": aux_name, "tax_rate": 0,
        })
        if invoice.tax_cents:
            if taxpayer != "general":
                warnings.append("当前期间不是一般纳税人，进项税额不可抵扣，已按价税合计计入费用")
            elif invoice.invoice_type != "special":
                warnings.append("非增值税专用发票，进项税额不可抵扣，已按价税合计计入费用")

    if is_default:
        warnings.append("未命中具体费用关键词，已套用默认规则，请复核费用科目")
    try:
        period_row = db.scalar(select(Period).where(Period.code == invoice.period))
        if not period_row:
            warnings.append(f"发票所属期间 {invoice.period} 不存在，确认入账时需调整记账日期或启用期间")
        elif period_row.status == "closed":
            warnings.append(f"发票所属期间 {invoice.period} 已结账，确认入账时需调整记账日期或反结账")
    except Exception:
        pass

    payload = _normalize_signed_payload(
        [{"account_id": x["account_id"], "debit": x["debit_cents"], "credit": x["credit_cents"]} for x in lines]
    )
    ok, msg = calc.validate_voucher_lines(payload)
    if not ok:
        raise AiError(f"规则生成的分录不合法：{msg}")
    confidence = 85 if not rule.is_default and not warnings else (70 if not rule.is_default else 50)
    return lines, warnings, confidence


def _normalize_signed_payload(lines: list[dict]) -> list[dict]:
    """把带符号草稿行（红字为负）转换为正式凭证的「单边正数」借贷方向。

    草稿列表保留负数便于用户辨认红字；正式凭证行统一用相反方向正数，
    保证「凭证行金额非负、单边有值」这一底线不因红字发票被破坏。
    """
    out = []
    for x in lines:
        d = int(x.get("debit", 0) or 0)
        c = int(x.get("credit", 0) or 0)
        out.append({
            "account_id": x["account_id"],
            "debit": (d if d > 0 else 0) + (-c if c < 0 else 0),
            "credit": (c if c > 0 else 0) + (-d if d < 0 else 0),
        })
    return out


def generate_draft(db: Session, invoice_id: int, user: dict | None = None) -> InvoiceDraft:
    invoice = db.get(Invoice, invoice_id)
    if not invoice:
        raise AiNotFound("发票不存在")
    if invoice.invoice_status == "void":
        raise AiRuleSkip("作废发票不能生成凭证草稿")
    if invoice.direction != "input":
        raise AiRuleSkip("销项发票请通过「销售管理 → 销售发票」生成凭证，AI 草稿只处理进项费用票据")
    if invoice.category != "expense":
        reason = {
            "inventory_purchase": "存货采购发票请通过采购管理/库存模块生成凭证，以保证存货成本与进项税勾稽",
            "fixed_asset": "固定资产发票请通过固定资产模块建卡入账",
        }.get(invoice.category, "该票据分类不适用 AI 费用草稿，请先调整为「费用票据」")
        raise AiRuleSkip(reason)

    _, active_voucher = _active_voucher_for_invoice(db, invoice.id)
    if active_voucher:
        raise AiConflict(f"该发票已关联有效凭证 {active_voucher.word}-{active_voucher.seq:04d}，不能重复生成草稿")

    rule, is_default = match_rule(db, invoice)
    if not rule:
        raise AiError("未匹配到记账规则，请到「AI 规则」配置启用的默认规则")

    taxpayer = tax_policy.effective_taxpayer_type(db, invoice.invoice_date)
    accounts = _account_map(db)
    lines, warnings, confidence = _build_draft_lines(db, invoice, rule, taxpayer, accounts, is_default=is_default)

    draft = db.scalar(select(InvoiceDraft).where(InvoiceDraft.invoice_id == invoice.id))
    if draft is None:
        draft = InvoiceDraft(invoice_id=invoice.id, created_by=(user or {}).get("username", "") if isinstance(user, dict) else "")
        db.add(draft)
    elif draft.status == "confirmed":
        # 凭证已删除/作废后允许重新生成
        draft.voucher_id = None
        draft.confirmed_by = ""
        draft.confirmed_at = None
    draft.status = "pending"
    draft.rule_id = rule.id
    draft.rule_name = rule.name
    draft.confidence = confidence
    draft.warnings = warnings
    draft.total_debit_cents = sum(x["debit_cents"] for x in lines)
    draft.total_credit_cents = sum(x["credit_cents"] for x in lines)
    draft.voucher_id = None
    draft.lines.clear()
    db.flush()
    for i, l in enumerate(lines, 1):
        draft.lines.append(InvoiceDraftLine(
            line_no=i, summary=l["summary"], account_id=l["account_id"],
            debit_cents=l["debit_cents"], credit_cents=l["credit_cents"],
            aux_type=l["aux_type"], aux_name=l["aux_name"], tax_rate=l["tax_rate"],
        ))
    db.flush()
    return draft


def generate_drafts(db: Session, invoice_ids: list[int], user: dict) -> dict:
    if not invoice_ids:
        raise AiError("请至少选择一张发票")
    generated, skipped = [], []
    seen_ids: set[int] = set()
    for raw_id in invoice_ids:
        iid = int(raw_id)
        if iid in seen_ids:
            continue
        seen_ids.add(iid)
        try:
            with db.begin_nested():
                draft = generate_draft(db, iid, user)
                generated.append({"invoice_id": iid, "draft_id": draft.id, "rule_name": draft.rule_name})
        except AiError as e:
            skipped.append({"invoice_id": iid, "reason": str(e), "code": e.status_code})
        except Exception as e:
            skipped.append({"invoice_id": iid, "reason": f"生成失败：{e}"})
    _audit(db, user, "ai.draft.generate", f"{len(generated)} 张发票",
           f"生成 {len(generated)} 张，跳过 {len(skipped)} 张")
    db.commit()
    return {"generated": generated, "skipped": skipped,
            "generated_count": len(generated), "skipped_count": len(skipped)}


def list_drafts(db: Session, *, status: str | None = None, period: str | None = None,
                q: str | None = None, page: int = 1, size: int = 50) -> dict:
    stmt = select(InvoiceDraft, Invoice).join(Invoice, Invoice.id == InvoiceDraft.invoice_id)
    if status:
        stmt = stmt.where(InvoiceDraft.status == status)
    if period:
        stmt = stmt.where(Invoice.period == period)
    if q:
        like = f"%{q}%"
        stmt = stmt.where(
            Invoice.invoice_number.like(like) | Invoice.seller_name.like(like)
            | InvoiceDraft.rule_name.like(like)
        )
    stmt = stmt.order_by(InvoiceDraft.id.desc())
    total = int(db.scalar(select(func.count()).select_from(stmt.subquery())) or 0)
    pairs = db.execute(stmt.offset((page - 1) * size).limit(size)).all()
    invs = [inv for _, inv in pairs]
    states = _entry_states(db, invs)
    accounts = _account_map(db)
    rows = [draft_out(db, d, inv=inv, accounts=accounts, state=states.get(inv.id, {})) for d, inv in pairs]
    return {"total": total, "page": page, "size": size, "rows": rows}


def get_draft_detail(db: Session, draft_id: int) -> dict:
    draft = db.get(InvoiceDraft, draft_id)
    if not draft:
        raise AiNotFound("凭证草稿不存在")
    return draft_out(db, draft)


def _next_voucher_seq(db: Session, period: str, word: str = "记") -> int:
    m = db.scalar(select(func.max(Voucher.seq)).where(Voucher.period == period, Voucher.word == word))
    return int(m or 0) + 1


def confirm_draft(db: Session, draft_id: int, user: dict, vdate: str | None = None) -> tuple[InvoiceDraft, Voucher]:
    draft = db.get(InvoiceDraft, draft_id)
    if not draft:
        raise AiNotFound("凭证草稿不存在")
    if draft.status != "pending":
        raise AiConflict("该草稿已确认或已取消，不能重复确认")
    inv = db.get(Invoice, draft.invoice_id)
    if not inv:
        raise AiNotFound("草稿关联的发票不存在")
    _, active_voucher = _active_voucher_for_invoice(db, inv.id)
    if active_voucher:
        raise AiConflict(f"该发票已关联有效凭证 {active_voucher.word}-{active_voucher.seq:04d}，不能重复入账")
    if not draft.lines:
        raise AiError("草稿没有分录行，无法生成凭证")

    try:
        use_date = date.fromisoformat(vdate[:10]) if vdate else inv.invoice_date
    except ValueError:
        raise AiError("记账日期格式不正确，应为 YYYY-MM-DD")
    period = period_of(use_date)
    period_row = db.scalar(select(Period).where(Period.code == period))
    if not period_row:
        raise AiError(f"会计期间 {period} 不存在，请先在「期末处理」启用该期间或调整记账日期")
    if period_row.status == "closed":
        raise AiError(f"会计期间 {period} 已结账，不能生成凭证，请调整记账日期或先反结账")

    accounts = _account_map(db)
    payload = []
    for l in draft.lines:
        acc = accounts.get(l.account_id)
        if not acc or not acc.is_leaf or not acc.enabled:
            raise AiError(f"草稿第 {l.line_no} 行科目不可用（ID={l.account_id}）")
        payload.append({"account_id": l.account_id, "debit": l.debit_cents, "credit": l.credit_cents})
    # 红字草稿以负数列示；正式凭证行翻到对侧正数，保证凭证行非负且单边有值
    voucher_payload = _normalize_signed_payload(payload)
    ok, msg = calc.validate_voucher_lines(voucher_payload)
    if not ok:
        raise AiError(msg)

    voucher = Voucher(
        period=period, vdate=use_date, word="记", seq=_next_voucher_seq(db, period, "记"),
        attachments=len(inv.attachments), status="draft",
        note=f"AI票据入账 {inv.seller_name or ''} {inv.invoice_number}".strip()[:200],
        maker=user.get("username", ""), source="ai", source_doc_type="invoice", source_doc_id=inv.id,
    )
    db.add(voucher)
    db.flush()
    for i, (l, p) in enumerate(zip(draft.lines, voucher_payload), 1):
        db.add(VoucherLine(
            voucher_id=voucher.id, line_no=i, summary=l.summary[:200], account_id=l.account_id,
            debit=p["debit"], credit=p["credit"], aux_type=l.aux_type or "",
            aux_name=(l.aux_name or "")[:120], tax_rate=l.tax_rate or 0,
        ))
    link = db.scalar(select(InvoiceVoucherLink).where(InvoiceVoucherLink.invoice_id == inv.id))
    if link is None:
        link = InvoiceVoucherLink(invoice_id=inv.id, voucher_id=voucher.id, draft_id=draft.id, link_type="ai_draft")
        db.add(link)
    else:
        link.voucher_id = voucher.id
        link.draft_id = draft.id
        link.link_type = "ai_draft"
    draft.status = "confirmed"
    draft.voucher_id = voucher.id
    draft.confirmed_by = user.get("username", "")
    draft.confirmed_at = datetime.now()
    db.flush()
    _audit(db, user, "ai.draft.confirm", f"draft:{draft.id}",
           f"生成凭证 {voucher.word}-{voucher.seq:04d}，发票 {inv.invoice_number}")
    db.commit()
    db.refresh(draft)
    db.refresh(voucher)
    return draft, voucher


# ------------------------------------------------------------------ 核对中心
def reconcile_summary(db: Session, period: str) -> dict:
    invoices = list(db.scalars(
        select(Invoice).where(Invoice.period == period).order_by(Invoice.invoice_date.desc(), Invoice.id.desc())
    ).all())
    active = [i for i in invoices if i.invoice_status != "void"]
    states = _entry_states(db, invoices)
    ids = [i.id for i in invoices]
    links = {l.invoice_id: l for l in db.scalars(
        select(InvoiceVoucherLink).where(InvoiceVoucherLink.invoice_id.in_(ids))
    ).all()} if ids else {}
    vids = [l.voucher_id for l in links.values() if l.voucher_id]
    vouchers = {v.id: v for v in db.scalars(select(Voucher).where(Voucher.id.in_(vids))).all()} if vids else {}
    # 凭证借方合计（用于金额一致性核对）
    voucher_totals: dict[int, int] = {}
    if vids:
        for vid, total in db.execute(
            select(VoucherLine.voucher_id, func.coalesce(func.sum(VoucherLine.debit), 0))
            .where(VoucherLine.voucher_id.in_(vids)).group_by(VoucherLine.voucher_id)
        ).all():
            voucher_totals[vid] = int(total or 0)

    buckets = {
        "ledger": {"count": 0, "total_cents": 0, "input_cents": 0, "output_cents": 0},
        "booked": {"count": 0, "total_cents": 0, "input_cents": 0, "output_cents": 0},
        "voucher_draft": {"count": 0, "total_cents": 0, "input_cents": 0, "output_cents": 0},
        "draft_ready": {"count": 0, "total_cents": 0, "input_cents": 0, "output_cents": 0},
        "unbooked": {"count": 0, "total_cents": 0, "input_cents": 0, "output_cents": 0},
    }
    mismatches = []
    unbooked_rows = []
    for inv in active:
        st = states[inv.id]
        for key in ("ledger",):
            buckets[key]["count"] += 1
            buckets[key]["total_cents"] += inv.total_cents
            buckets[key]["input_cents" if inv.direction == "input" else "output_cents"] += inv.total_cents
        es = st["entry_status"]
        if es in ("booked", "voucher_draft"):
            buckets[es]["count"] += 1
            buckets[es]["total_cents"] += inv.total_cents
            buckets[es]["input_cents" if inv.direction == "input" else "output_cents"] += inv.total_cents
            link = links.get(inv.id)
            v = vouchers.get(link.voucher_id) if link else None
            if v:
                vtotal = voucher_totals.get(v.id, 0)
                if abs(vtotal - inv.total_cents) > 1:
                    mismatches.append({
                        "invoice_id": inv.id, "invoice_number": inv.invoice_number,
                        "voucher_id": v.id, "voucher_no": f"{v.word}-{v.seq:04d}",
                        "invoice_total": from_cents(inv.total_cents),
                        "voucher_total": from_cents(vtotal),
                        "diff": from_cents(vtotal - inv.total_cents),
                    })
        elif es == "draft_ready":
            buckets["draft_ready"]["count"] += 1
            buckets["draft_ready"]["total_cents"] += inv.total_cents
            buckets["draft_ready"]["input_cents" if inv.direction == "input" else "output_cents"] += inv.total_cents
        if es in ("unbooked", "draft_ready"):
            buckets["unbooked"]["count"] += 1
            buckets["unbooked"]["total_cents"] += inv.total_cents
            buckets["unbooked"]["input_cents" if inv.direction == "input" else "output_cents"] += inv.total_cents
            if len(unbooked_rows) < 50:
                unbooked_rows.append(invoice_out(inv, st))

    issues = []
    if buckets["unbooked"]["count"]:
        issues.append({
            "level": "warning" if buckets["unbooked"]["count"] else "info",
            "code": "unbooked",
            "message": f"还有 {buckets['unbooked']['count']} 张发票未生成凭证，合计 {from_cents(buckets['unbooked']['total_cents']):,.2f} 元",
        })
    if buckets["draft_ready"]["count"]:
        issues.append({
            "level": "info", "code": "draft_ready",
            "message": f"{buckets['draft_ready']['count']} 张发票已生成草稿，待人工确认",
        })
    if buckets["voucher_draft"]["count"]:
        issues.append({
            "level": "info", "code": "voucher_draft",
            "message": f"{buckets['voucher_draft']['count']} 张发票已生成凭证草稿，待审核入账",
        })
    for m in mismatches:
        issues.append({
            "level": "error", "code": "amount_mismatch",
            "message": f"发票 {m['invoice_number']} 关联凭证 {m['voucher_no']} 金额不一致，差额 {m['diff']:,.2f} 元",
        })
    if not issues:
        issues.append({"level": "ok", "code": "balanced", "message": "本期发票台账与凭证核对一致，无待处理事项"})

    def _bucket_out(b):
        return {
            "count": b["count"],
            "total": from_cents(b["total_cents"]),
            "input_total": from_cents(b["input_cents"]),
            "output_total": from_cents(b["output_cents"]),
        }

    return {
        "period": period,
        "ledger": _bucket_out(buckets["ledger"]),
        "booked": _bucket_out(buckets["booked"]),
        "voucher_draft": _bucket_out(buckets["voucher_draft"]),
        "draft_ready": _bucket_out(buckets["draft_ready"]),
        "unbooked": _bucket_out(buckets["unbooked"]),
        "void_count": len(invoices) - len(active),
        "mismatches": mismatches,
        "issues": issues,
        "attention": bool(buckets["unbooked"]["count"] or mismatches),
        "unbooked_rows": unbooked_rows,
    }


# ------------------------------------------------------------------ 规则 CRUD
def list_rules(db: Session) -> list[dict]:
    accounts = _account_map(db)
    rules = db.scalars(
        select(AccountingRule).order_by(AccountingRule.priority.desc(), AccountingRule.id.asc())
    ).all()
    return [rule_out(r, accounts) for r in rules]


def create_rule(db: Session, data: dict, user: dict) -> dict:
    try:
        clean = validate_rule_data(db, data)
    except RuleValidationError as e:
        raise AiError(str(e))
    row = AccountingRule(**clean, created_by=user.get("username", ""))
    db.add(row)
    db.flush()
    _audit(db, user, "ai.rule.create", row.code, row.name)
    db.commit()
    db.refresh(row)
    return rule_out(row, _account_map(db))


def update_rule(db: Session, rule_id: int, data: dict, user: dict) -> dict:
    row = db.get(AccountingRule, rule_id)
    if not row:
        raise AiNotFound("规则不存在")
    merged = {
        "code": row.code, "name": row.name, "priority": row.priority, "enabled": row.enabled,
        "direction": row.direction, "category": row.category, "keyword": row.keyword,
        "debit_account_id": row.debit_account_id, "credit_account_id": row.credit_account_id,
        "is_default": row.is_default, "remark": row.remark,
    }
    merged.update({k: v for k, v in data.items() if v is not None})
    try:
        clean = validate_rule_data(db, merged, exclude_id=row.id)
    except RuleValidationError as e:
        raise AiError(str(e))
    for k, v in clean.items():
        setattr(row, k, v)
    db.flush()
    _audit(db, user, "ai.rule.update", row.code, row.name)
    db.commit()
    db.refresh(row)
    return rule_out(row, _account_map(db))


def delete_rule(db: Session, rule_id: int, user: dict) -> None:
    row = db.get(AccountingRule, rule_id)
    if not row:
        raise AiNotFound("规则不存在")
    code = row.code
    db.delete(row)
    _audit(db, user, "ai.rule.delete", code, "")
    db.commit()


# ------------------------------------------------------------------ 收件箱
def create_intake(db: Session, *, channel: str, text: str, files: list[tuple[str, bytes, str]],
                  user: dict, external_id: str = "", sender: str = "", subject: str = "",
                  raw_payload: dict | None = None) -> tuple[IntakeMessage, IntakeJob]:
    if channel not in CHANNELS:
        raise AiError("不支持的来源渠道")
    text = (text or "").strip()
    if not files and not text:
        raise AiError("请至少上传一个文件或填写文字内容")
    if len(files) > 20:
        raise AiError("单次最多上传 20 个文件")
    for filename, content, _mime in files:
        ext = Path(_safe_filename(filename)).suffix.lower()
        if ext not in ai_parsers.ALLOWED_EXTENSIONS:
            raise AiError(f"不支持的文件类型：{ext or '无扩展名'}（支持 PDF/XML/Excel/CSV/TXT/OFD/图片）")
        if len(content) > ai_parsers.MAX_UPLOAD_BYTES:
            raise AiError(f"文件「{filename}」超过 20MB 上限")

    msg = IntakeMessage(
        channel=channel, external_id=external_id[:120], sender=sender[:120],
        subject=subject[:200], text=text[:10000], raw_payload=raw_payload,
        status="queued", created_by=user.get("username", ""),
    )
    db.add(msg)
    db.flush()
    saved: list[dict] = []
    try:
        for filename, content, mime in files:
            meta = save_intake_file(content, filename, "messages")
            saved.append(meta)
            db.add(IntakeItem(
                intake_id=msg.id, kind="file", filename=meta["filename"],
                stored_path=meta["stored_path"], mime=(mime or "")[:100],
                size_bytes=meta["size_bytes"], sha256=meta["sha256"], status="pending",
            ))
        if text:
            db.add(IntakeItem(intake_id=msg.id, kind="text", text=text[:10000], status="pending"))
        db.flush()
        msg.item_count = len(files) + (1 if text else 0)
        job = IntakeJob(intake_id=msg.id, status="queued")
        db.add(job)
        db.flush()
        _audit(db, user, "ai.intake.create", f"intake:{msg.id}",
               f"{channel} 文件{len(files)} 文字{1 if text else 0}")
        db.commit()
        db.refresh(msg)
        db.refresh(job)
        return msg, job
    except Exception:
        db.rollback()
        for meta in saved:
            try:
                resolve_stored_path(meta["stored_path"]).unlink(missing_ok=True)
            except Exception:
                pass
        raise


def list_intake(db: Session, *, status: str | None = None, page: int = 1, size: int = 30) -> dict:
    stmt = select(IntakeMessage)
    if status:
        stmt = stmt.where(IntakeMessage.status == status)
    stmt = stmt.order_by(IntakeMessage.id.desc())
    total = int(db.scalar(select(func.count()).select_from(stmt.subquery())) or 0)
    rows = db.scalars(stmt.offset((page - 1) * size).limit(size)).all()
    return {"total": total, "page": page, "size": size, "rows": [intake_out(m) for m in rows]}


def get_intake_detail(db: Session, intake_id: int) -> dict:
    msg = db.get(IntakeMessage, intake_id)
    if not msg:
        raise AiNotFound("收件箱消息不存在")
    return intake_out(msg, with_items=True)


def enqueue_reprocess(db: Session, intake_id: int, user: dict) -> tuple[IntakeMessage, IntakeJob]:
    msg = db.get(IntakeMessage, intake_id)
    if not msg:
        raise AiNotFound("收件箱消息不存在")
    active = db.scalar(select(IntakeJob).where(
        IntakeJob.intake_id == intake_id, IntakeJob.status.in_(("queued", "running"))
    ))
    if active:
        raise AiConflict("该消息正在处理中，请稍后再试")
    items = [it for it in msg.items if it.status in ("pending", "failed", "needs_review")]
    if not items:
        raise AiConflict("该消息没有需要重新处理的明细")
    for it in items:
        it.status = "pending"
        it.error = ""
        it.confidence = 0
        it.parsed_data = None
        it.invoice_id = None
    msg.status = "queued"
    msg.error = ""
    job = IntakeJob(intake_id=msg.id, status="queued")
    db.add(job)
    db.flush()
    _audit(db, user, "ai.intake.reprocess", f"intake:{msg.id}", f"重置 {len(items)} 条明细")
    db.commit()
    db.refresh(job)
    return msg, job


def _process_intake_item(db: Session, item: IntakeItem, company: Company, user: dict) -> None:
    if item.kind == "text":
        res = ai_parsers.parse_text_content(item.text, "文字内容")
    else:
        path = resolve_stored_path(item.stored_path)
        if not path.exists():
            raise ai_parsers.ParseError("原始附件文件不存在，无法重新解析")
        content = path.read_bytes()
        res = ai_parsers.parse_any_file(item.filename, content)

    item.parser = res.get("format") or Path(item.filename).suffix.lstrip(".").lower()
    item.confidence = int(res.get("confidence") or 0)
    candidates = res.get("candidates") or []
    errors = list(res.get("errors") or [])
    inserted = duplicates = 0
    invoice_ids: list[int] = []
    first_dup_id: int | None = None
    for cand in candidates:
        ident = _candidate_identity(cand)
        row_no = (cand.get("raw_data") or {}).get("_row")
        try:
            with db.begin_nested():
                existing = _find_existing(db, ident)
                if existing:
                    duplicates += 1
                    first_dup_id = first_dup_id or existing.id
                else:
                    inv = _make_invoice(
                        cand, company, source=cand.get("source") or item.parser,
                        created_by=user.get("username", ""), source_intake_id=item.intake_id,
                        source_item_id=item.id,
                    )
                    if item.kind == "file":
                        inv.attachments.append(InvoiceAttachment(
                            intake_item_id=item.id, filename=item.filename, stored_path=item.stored_path,
                            mime=item.mime, size_bytes=item.size_bytes, sha256=item.sha256,
                        ))
                    db.add(inv)
                    db.flush()
                    inserted += 1
                    invoice_ids.append(inv.id)
        except Exception as e:
            errors.append({"row": row_no or len(invoice_ids) + duplicates + 1, "message": str(e)})

    item.parsed_data = {
        "candidate_count": len(candidates),
        "inserted": inserted,
        "duplicates": duplicates,
        "errors": errors[:50],
        "warnings": res.get("warnings") or [],
    }
    item.invoice_id = invoice_ids[0] if invoice_ids else first_dup_id
    if inserted > 0:
        item.status = "imported"
        item.error = f"另有 {len(errors)} 条问题：{errors[0]['message']}" if errors else ""
    elif duplicates > 0:
        item.status = "duplicate"
        item.error = "发票已在台账中，已跳过重复入账" if not errors else f"重复跳过；另有问题：{errors[0]['message']}"
    elif errors:
        item.status = "failed"
        item.error = "；".join(str(e.get("message")) for e in errors[:3])
    else:
        item.status = "failed"
        item.error = "未识别到发票数据"
    _audit(
        db, user, "ai.intake.item", f"item:{item.id}",
        f"{item.filename or '文字内容'} -> {item.status}（新增 {inserted}，重复 {duplicates}，问题 {len(errors)}）",
    )


def process_intake_job(job_id: int) -> None:
    """后台入口：按 job_id 处理收件箱消息。使用独立 Session，可安全在线程池运行。"""
    db = SessionLocal()
    job = None
    try:
        # 原子抢占，避免重复处理同一任务
        claimed = db.execute(
            update(IntakeJob).where(IntakeJob.id == job_id, IntakeJob.status == "queued")
            .values(status="running", started_at=datetime.now(), attempts=IntakeJob.attempts + 1)
        )
        db.commit()
        if not claimed.rowcount:
            return
        job = db.get(IntakeJob, job_id)
        if job.attempts > job.max_attempts:
            job.status = "failed"
            job.error = "超过最大重试次数"
            job.finished_at = datetime.now()
            db.commit()
            return
        msg = db.get(IntakeMessage, job.intake_id)
        if not msg:
            job.status = "failed"
            job.error = "收件箱消息不存在"
            job.finished_at = datetime.now()
            db.commit()
            return
        msg.status = "processing"
        msg.error = ""
        db.commit()
        company = get_company(db)
        user = {"username": msg.created_by or "system"}

        items = list(db.scalars(
            select(IntakeItem).where(IntakeItem.intake_id == msg.id).order_by(IntakeItem.id)
        ).all())
        for item in items:
            if item.status in ("imported", "duplicate"):
                continue
            try:
                _process_intake_item(db, item, company, user)
            except ai_parsers.NeedsReviewError as e:
                item.status = "needs_review"
                item.parser = e.parser or item.parser
                item.confidence = e.confidence
                item.error = str(e)
                item.parsed_data = {"hints": e.hints, "text": (e.text or "")[:1000]}
            except ai_parsers.ParseError as e:
                item.status = "failed"
                item.error = str(e)
            except Exception as e:
                item.status = "failed"
                item.error = f"处理异常：{e}"
            db.commit()

        items = list(db.scalars(
            select(IntakeItem).where(IntakeItem.intake_id == msg.id).order_by(IntakeItem.id)
        ).all())
        statuses = [it.status for it in items]
        failed_count = sum(1 for s in statuses if s == "failed")
        if statuses and failed_count == len(statuses):
            msg.status = "failed"
        elif failed_count:
            msg.status = "partial"
        else:
            msg.status = "done"
        msg.error = "；".join(it.error for it in items if it.status == "failed" and it.error)[:1000]
        job = db.get(IntakeJob, job_id)
        job.status = "done"
        job.finished_at = datetime.now()
        db.commit()
    except Exception as e:
        db.rollback()
        try:
            job = db.get(IntakeJob, job_id)
            if job:
                job.status = "failed"
                job.error = str(e)[:1000]
                job.finished_at = datetime.now()
                msg = db.get(IntakeMessage, job.intake_id)
                if msg:
                    msg.status = "failed"
                    msg.error = str(e)[:1000]
                db.commit()
        except Exception:
            db.rollback()
    finally:
        db.close()