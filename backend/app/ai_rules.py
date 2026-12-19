"""AI 财税记账规则：默认规则种子、匹配与校验。"""
from __future__ import annotations

import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import Account
from .models_ai import AccountingRule, Invoice

DIRECTIONS = {"input": "进项", "output": "销项"}
CATEGORIES = {
    "expense": "费用票据",
    "inventory_purchase": "存货采购",
    "inventory_sales": "销售发票",
    "fixed_asset": "固定资产",
    "other": "其他",
}
INVOICE_TYPES = {
    "special": "增值税专用发票",
    "normal": "增值税普通发票",
    "other": "其他发票",
}
ENTRY_STATUSES = {
    "unbooked": "未生成凭证",
    "draft_ready": "草稿待确认",
    "voucher_draft": "凭证待审核",
    "booked": "已入账",
}

# code, name, priority, keyword, debit code, credit code, is_default, remark
DEFAULT_RULES = [
    ("EXP_OFFICE", "办公费", 100, "办公|文具|打印|耗材|纸张|硒鼓|墨盒", "5602.03", "2202", False,
     "办公用品、耗材、打印等"),
    ("EXP_TRAVEL", "差旅费", 100, "差旅|住宿|酒店|机票|火车票|客运|出行|过路费|加油", "5602.04", "2202", False,
     "差旅住宿、交通票据"),
    ("EXP_ENTERTAIN", "业务招待费", 100, "餐饮|招待|宴请|餐费", "5602.05", "2202", False,
     "餐饮、招待支出"),
    ("EXP_UTILITIES", "水电费", 100, "水费|电费|水电|燃气|物业", "5602.08", "2202", False,
     "水电燃气物业"),
    ("EXP_INTERMEDIARY", "中介服务费", 100, "咨询|律师|审计|代理|中介|鉴证", "5602.07", "2202", False,
     "咨询、审计、法律服务"),
    ("EXP_RND", "研究费用", 100, "研发|研究|试验|技术服务|检测", "5602.06", "2202", False,
     "研发、检测、技术服务"),
    ("EXP_BANK_FEE", "财务手续费", 100, "手续费|银行费用|账户管理费", "5603.02", "2202", False,
     "银行手续费、账户管理费"),
    ("EXP_FREIGHT", "运输费", 90, "运输|物流|快递|运费", "5601.02", "2202", False,
     "销售运输、物流快递"),
    ("EXP_AD", "广告宣传费", 90, "广告|推广|宣传|营销", "5601.03", "2202", False,
     "广告、推广、营销服务"),
    ("EXP_DEFAULT", "管理费用-其他（默认规则）", 0, "", "5602.09", "2202", True,
     "未命中关键词的费用票据兜底，生成草稿时会提示复核"),
]


def _account_by_code(db: Session, code: str) -> Account | None:
    return db.scalar(select(Account).where(Account.code == code))


def seed_default_rules(db: Session) -> int:
    """幂等补齐默认规则；只添加缺失 code，不覆盖用户对规则的修改。"""
    existing = {r.code for r in db.scalars(select(AccountingRule)).all()}
    added = 0
    for code, name, priority, keyword, debit_code, credit_code, is_default, remark in DEFAULT_RULES:
        if code in existing:
            continue
        debit = _account_by_code(db, debit_code)
        credit = _account_by_code(db, credit_code)
        if not debit or not credit:
            continue
        db.add(AccountingRule(
            code=code, name=name, priority=priority, enabled=True,
            direction="", category="", keyword=keyword,
            debit_account_id=debit.id, credit_account_id=credit.id,
            is_default=is_default, remark=remark, created_by="system",
        ))
        added += 1
    if added:
        db.flush()
    return added


def split_keywords(keyword: str | None) -> list[str]:
    return [k.strip() for k in re.split(r"[|,，、;；\n]+", keyword or "") if k.strip()]


def rule_matches_text(rule: AccountingRule, text: str) -> bool:
    haystack = (text or "").lower()
    for kw in split_keywords(rule.keyword):
        if kw.lower() in haystack:
            return True
    return False


def rule_scope_matches(rule: AccountingRule, invoice: Invoice) -> bool:
    if rule.direction and rule.direction != invoice.direction:
        return False
    if rule.category and rule.category != invoice.category:
        return False
    return True


def match_rule(db: Session, invoice: Invoice) -> tuple[AccountingRule | None, bool]:
    """返回 (规则, 是否为默认兜底)。先按 priority 匹配关键词，再回退默认规则。"""
    rules = list(db.scalars(
        select(AccountingRule)
        .where(AccountingRule.enabled.is_(True))
        .order_by(AccountingRule.priority.desc(), AccountingRule.id.asc())
    ).all())
    text_parts = [invoice.seller_name or "", invoice.remark or ""]
    for line in invoice.lines:
        text_parts.extend([line.item_name or "", line.remark or ""])
    haystack = " ".join(text_parts)

    for rule in rules:
        if rule.is_default or not rule_scope_matches(rule, invoice):
            continue
        if split_keywords(rule.keyword) and rule_matches_text(rule, haystack):
            return rule, False
    for rule in rules:
        if rule.is_default and rule_scope_matches(rule, invoice):
            return rule, True
    return None, False


def rule_out(rule: AccountingRule, accounts: dict[int, Account] | None = None) -> dict:
    a = (accounts or {}).get(rule.debit_account_id)
    b = (accounts or {}).get(rule.credit_account_id)
    return {
        "id": rule.id,
        "code": rule.code,
        "name": rule.name,
        "priority": rule.priority,
        "enabled": bool(rule.enabled),
        "direction": rule.direction,
        "direction_label": DIRECTIONS.get(rule.direction, "不限"),
        "category": rule.category,
        "category_label": CATEGORIES.get(rule.category, "不限"),
        "keyword": rule.keyword,
        "debit_account_id": rule.debit_account_id,
        "debit_account_code": a.code if a else "",
        "debit_account_name": a.name if a else "",
        "credit_account_id": rule.credit_account_id,
        "credit_account_code": b.code if b else "",
        "credit_account_name": b.name if b else "",
        "is_default": bool(rule.is_default),
        "remark": rule.remark,
        "created_by": rule.created_by,
        "created_at": rule.created_at.isoformat() if rule.created_at else "",
        "updated_at": rule.updated_at.isoformat() if rule.updated_at else "",
    }


class RuleValidationError(ValueError):
    pass


def validate_rule_data(db: Session, data: dict, *, exclude_id: int | None = None) -> dict:
    code = str(data.get("code") or "").strip()
    name = str(data.get("name") or "").strip()
    if not code:
        raise RuleValidationError("规则编码不能为空")
    if not name:
        raise RuleValidationError("规则名称不能为空")
    dup = db.scalar(select(AccountingRule).where(AccountingRule.code == code))
    if dup and dup.id != exclude_id:
        raise RuleValidationError(f"规则编码 {code} 已存在")

    direction = str(data.get("direction") or "").strip()
    if direction and direction not in DIRECTIONS:
        raise RuleValidationError("方向只能为 input（进项）、output（销项）或留空")
    category = str(data.get("category") or "").strip()
    if category and category not in CATEGORIES:
        raise RuleValidationError("未知的票据分类")

    try:
        priority = int(data.get("priority") or 0)
    except (TypeError, ValueError):
        raise RuleValidationError("优先级必须是整数")

    accounts = {}
    for label, key in (("借方科目", "debit_account_id"), ("贷方科目", "credit_account_id")):
        try:
            aid = int(data.get(key) or 0)
        except (TypeError, ValueError):
            raise RuleValidationError(f"{label}不能为空")
        acc = db.get(Account, aid)
        if not acc:
            raise RuleValidationError(f"{label}不存在")
        if not acc.enabled:
            raise RuleValidationError(f"{label}「{acc.code} {acc.name}」已停用")
        if not acc.is_leaf:
            raise RuleValidationError(f"{label}「{acc.code} {acc.name}」不是明细科目")
        accounts[key] = aid

    is_default = bool(data.get("is_default"))
    keyword = str(data.get("keyword") or "").strip()
    if not is_default and not keyword:
        raise RuleValidationError("非默认规则必须填写至少一个匹配关键词（多个用 | 分隔）")
    if is_default:
        keyword = ""

    return {
        "code": code[:40],
        "name": name[:80],
        "priority": priority,
        "enabled": bool(data.get("enabled", True)),
        "direction": direction,
        "category": category,
        "keyword": keyword[:200],
        "debit_account_id": accounts["debit_account_id"],
        "credit_account_id": accounts["credit_account_id"],
        "is_default": is_default,
        "remark": str(data.get("remark") or "")[:200],
    }