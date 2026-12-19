"""功能模块注册表与运行时开关。

设计原则：
- 代码里维护唯一模块目录（MODULE_DEFS），前后端都以 /api/modules 返回为准；
- 没有 feature_setting 记录时沿用 default_enabled，首期默认全部启用，升级不改变现有行为；
- 启用子模块会一并启用它依赖的模块；停用仍被依赖的模块会被拒绝，并提示先停用哪些模块；
- 停用只写 enabled=False，不删表、不删历史数据，也不要求重启服务；
- 有效状态同时考虑依赖链，避免数据库被外部修改后出现「父停子开」。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select

from .db import SessionLocal
from .models import AuditLog, Company
from .models_modules import FeatureSetting


class ModuleError(ValueError):
    """模块开关操作不合法，status_code 可直接作为 HTTP 状态码。"""

    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


@dataclass(frozen=True)
class ModuleDef:
    code: str
    name: str
    description: str
    group: str = "业务核算"
    requires: tuple[str, ...] = ()
    default_enabled: bool = True
    locked: bool = False
    kind: str = "module"  # core / module / submodule
    order: int = 0


MODULE_DEFS: tuple[ModuleDef, ...] = (
    ModuleDef(
        code="core",
        name="基础记账",
        description="凭证、账簿、报表、往来、增值税、期末结账与系统管理，是系统运行的基础。",
        group="基础能力",
        locked=True,
        kind="core",
        order=10,
    ),
    ModuleDef(
        code="inventory",
        name="库存管理",
        description="存货档案、仓库、出入库、盘点调拨、库存流水与四种计价方法。",
        group="业务核算",
        order=20,
    ),
    ModuleDef(
        code="trade",
        name="采购与销售",
        description="采购订单、入库、发票、付款核销；销售订单、发货、开票、收款与退货。",
        group="业务核算",
        requires=("inventory",),
        order=30,
    ),
    ModuleDef(
        code="manufacturing",
        name="生产管理",
        description="BOM、生产工单、领料、费用归集、完工入库与工单成本卡。",
        group="业务核算",
        requires=("inventory",),
        order=40,
    ),
    ModuleDef(
        code="assets",
        name="固定资产",
        description="固定资产卡片、折旧计提、资产处置与折旧测算。",
        group="业务核算",
        order=50,
    ),
    ModuleDef(
        code="ai_tax",
        name="AI 财税",
        description="票据收件箱、批量导入、发票台账、凭证草稿、核对中心与 AI 规则。",
        group="智能财税",
        order=60,
    ),
    ModuleDef(
        code="ai_tax.feishu",
        name="飞书收票",
        description="同事在飞书发送票据文件或文字，自动进入 AI 收件箱识别并回复结果。",
        group="智能财税",
        requires=("ai_tax",),
        kind="submodule",
        order=70,
    ),
)

MODULE_BY_CODE: dict[str, ModuleDef] = {m.code: m for m in MODULE_DEFS}
GROUP_LABELS = ("基础能力", "业务核算", "智能财税")

# 最长前缀优先：/api/ai/feishu 必须先于 /api/ai 匹配。
PATH_RULES: tuple[tuple[str, str], ...] = (
    ("/api/ai/feishu", "ai_tax.feishu"),
    ("/api/channels/feishu", "ai_tax.feishu"),
    ("/api/ai", "ai_tax"),
    ("/api/inventory", "inventory"),
    ("/api/trade", "trade"),
    ("/api/manufacturing", "manufacturing"),
    ("/api/assets", "assets"),
)


def module_for_path(path: str) -> str | None:
    """按 API 路径判断所属模块；未命中表示基础能力，不做开关拦截。"""
    p = (path or "").split("?", 1)[0].rstrip("/") or "/"
    for prefix, code in PATH_RULES:
        if p == prefix or p.startswith(prefix + "/"):
            return code
    return None


def _company_id(db) -> int | None:
    return db.scalar(select(Company.id).order_by(Company.id).limit(1))


def _stored_rows(db, company_id: int | None) -> dict[str, FeatureSetting]:
    if not company_id:
        return {}
    rows = db.scalars(
        select(FeatureSetting).where(FeatureSetting.company_id == company_id)
    ).all()
    return {r.module_code: r for r in rows}


def _effective_map(stored: dict[str, FeatureSetting]) -> dict[str, bool]:
    result: dict[str, bool] = {}

    def resolve(code: str) -> bool:
        if code in result:
            return result[code]
        definition = MODULE_BY_CODE.get(code)
        if not definition:
            return False
        row = stored.get(code)
        enabled = bool(row.enabled) if row is not None else bool(definition.default_enabled)
        if definition.locked:
            enabled = True
        if enabled:
            enabled = all(resolve(req) for req in definition.requires)
        result[code] = enabled
        return enabled

    for definition in MODULE_DEFS:
        resolve(definition.code)
    return result


def _depends_on(code: str, ancestor: str) -> bool:
    """code 是否直接或间接依赖 ancestor。"""
    definition = MODULE_BY_CODE.get(code)
    if not definition:
        return False
    for req in definition.requires:
        if req == ancestor or _depends_on(req, ancestor):
            return True
    return False


def _required_closure(code: str) -> list[str]:
    """返回 code 的全部依赖（不含自身），按注册表顺序排列，保证被依赖项在前。"""
    needed: set[str] = set()

    def walk(c: str) -> None:
        for req in MODULE_BY_CODE[c].requires:
            if req not in needed:
                needed.add(req)
                walk(req)

    if code in MODULE_BY_CODE:
        walk(code)
    return [m.code for m in MODULE_DEFS if m.code in needed]


def _open_db(db):
    if db is not None:
        return db, False
    return SessionLocal(), True


def enabled_codes(db=None) -> list[str]:
    own = False
    if db is None:
        db, own = _open_db(None)
    try:
        stored = _stored_rows(db, _company_id(db))
        effective = _effective_map(stored)
        return [m.code for m in MODULE_DEFS if effective.get(m.code)]
    finally:
        if own:
            db.close()


def is_enabled(code: str, db=None) -> bool:
    if code not in MODULE_BY_CODE:
        return False
    return code in enabled_codes(db)


def catalog(db=None) -> list[dict]:
    own = False
    if db is None:
        db, own = _open_db(None)
    try:
        stored = _stored_rows(db, _company_id(db))
        effective = _effective_map(stored)
        out = []
        for m in sorted(MODULE_DEFS, key=lambda x: x.order):
            row = stored.get(m.code)
            out.append({
                "code": m.code,
                "name": m.name,
                "description": m.description,
                "group": m.group,
                "requires": list(m.requires),
                "kind": m.kind,
                "locked": m.locked,
                "default_enabled": m.default_enabled,
                "enabled": bool(effective.get(m.code)),
                "updated_at": row.updated_at.isoformat(timespec="seconds") if row and row.updated_at else "",
                "updated_by": row.updated_by if row else "",
            })
        return out
    finally:
        if own:
            db.close()


def state_payload(db=None) -> dict:
    own = False
    if db is None:
        db, own = _open_db(None)
    try:
        return {"modules": catalog(db), "enabled_codes": enabled_codes(db)}
    finally:
        if own:
            db.close()


def _upsert(db, stored: dict[str, FeatureSetting], company_id: int, code: str,
            enabled: bool, actor: str) -> FeatureSetting:
    row = stored.get(code)
    now = datetime.now()
    if row is None:
        row = FeatureSetting(
            company_id=company_id,
            module_code=code,
            enabled=enabled,
            settings_json="{}",
            updated_by=actor,
            updated_at=now,
        )
        db.add(row)
        stored[code] = row
    else:
        row.enabled = enabled
        row.updated_by = actor
        row.updated_at = now
    return row


def set_module(db, code: str, enabled: bool, actor: str) -> dict:
    """设置模块开关（不提交事务，由调用方统一 commit/rollback）。

    返回 {changed, changed_codes, auto_enabled, enabled}；
    changed_codes 为有效状态发生变化的全部模块代码（依赖自动启用也会列出）。
    """
    definition = MODULE_BY_CODE.get(code)
    if not definition:
        raise ModuleError("功能模块不存在", 404)
    if definition.locked and not enabled:
        raise ModuleError(f"「{definition.name}」是必选模块，不能停用")

    company_id = _company_id(db)
    if not company_id:
        raise ModuleError("尚未建账，无法修改功能模块")

    stored = _stored_rows(db, company_id)
    before = _effective_map(stored)

    auto_enabled: list[str] = []
    if enabled:
        # 依赖优先启用：目标模块本身当前未生效时，把缺失的依赖一并启用。
        if not before.get(code, False):
            for req in _required_closure(code):
                if not before.get(req, False):
                    _upsert(db, stored, company_id, req, True, actor)
                    auto_enabled.append(req)
            _upsert(db, stored, company_id, code, True, actor)
        else:
            # 有效状态已经为开（可能来自默认值），无需写覆盖记录。
            pass
    else:
        dependents = [
            m.name for m in sorted(MODULE_DEFS, key=lambda x: x.order)
            if m.code != code and before.get(m.code) and _depends_on(m.code, code)
        ]
        if dependents:
            raise ModuleError(
                f"「{definition.name}」正被以下已启用模块依赖，请先停用：{'、'.join(dependents)}"
            )
        if before.get(code, False):
            _upsert(db, stored, company_id, code, False, actor)

    db.flush()
    after = _effective_map(stored)
    changed_codes = [m.code for m in MODULE_DEFS if before.get(m.code) != after.get(m.code)]
    for changed in changed_codes:
        d = MODULE_BY_CODE[changed]
        action = "module.enable" if after[changed] else "module.disable"
        suffix = f"（随「{definition.name}」自动启用）" if changed in auto_enabled else ""
        db.add(AuditLog(
            user=actor,
            action=action,
            target=changed,
            detail=f"{d.name} {'已启用' if after[changed] else '已停用'}{suffix}",
        ))

    return {
        "changed": bool(changed_codes),
        "changed_codes": changed_codes,
        "auto_enabled": [c for c in changed_codes if c in auto_enabled],
        "enabled": bool(after.get(code, False)),
    }