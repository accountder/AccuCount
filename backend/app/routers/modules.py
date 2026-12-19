"""功能模块开关接口（/api/modules）。

- GET  /api/modules       登录用户可读，返回模块目录与有效启用清单
- PUT  /api/modules/{code} 仅管理员可写，启停模块并写审计日志
"""
from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from .. import feishu_service
from .. import modules as module_service
from ..api import api_access_guard
from ..auth import current_user, require_role
from ..db import get_db

logger = logging.getLogger("accucount.modules")

router = APIRouter(prefix="/api/modules", dependencies=[Depends(api_access_guard)])


class ModuleToggleIn(BaseModel):
    enabled: bool


@router.get("")
def list_modules(db=Depends(get_db), user=Depends(current_user)):
    return module_service.state_payload(db)


@router.put("/{code}")
def toggle_module(code: str, body: ModuleToggleIn, db=Depends(get_db),
                  user=Depends(require_role("admin"))):
    try:
        result = module_service.set_module(db, code, body.enabled, user["username"])
        db.commit()
    except module_service.ModuleError as e:
        db.rollback()
        raise HTTPException(e.status_code, str(e))

    # 只读展示类状态之外的外部副作用在提交后执行：飞书开关同步停/启长连接子进程。
    if "ai_tax.feishu" in result["changed_codes"]:
        try:
            if module_service.is_enabled("ai_tax.feishu", db):
                feishu_service.manager.restart()
            else:
                feishu_service.manager.stop()
        except Exception:
            logger.exception("同步飞书长连接进程失败")

    payload = module_service.state_payload(db)
    current = next(m for m in payload["modules"] if m["code"] == code)
    return {
        "ok": True,
        "module": current,
        "changed": result["changed"],
        "changed_codes": result["changed_codes"],
        "auto_enabled": result["auto_enabled"],
        **payload,
    }