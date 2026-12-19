"""飞书事件回调入口（不依赖登录态，靠 Token / Encrypt Key 校验来源）。

路径：POST /api/channels/feishu/events
- 长连接模式不需要调用本接口；
- 公网部署使用事件回调时，在飞书开放平台把请求地址设为：
  https://<你的域名>/api/channels/feishu/events
"""
from __future__ import annotations

from fastapi import APIRouter, BackgroundTasks, Request
from fastapi.responses import JSONResponse

from .. import feishu_service
from .. import modules as module_service

router = APIRouter(prefix="/api/channels/feishu")


@router.post("/events")
async def feishu_events(request: Request, background_tasks: BackgroundTasks):
    if not module_service.is_enabled("ai_tax.feishu"):
        return JSONResponse({"detail": "飞书收票模块未启用"}, status_code=403)
    raw_body = await request.body()
    cfg = feishu_service.load_config()
    if not cfg.get("enabled"):
        return JSONResponse({"detail": "飞书渠道未启用"}, status_code=403)
    try:
        body = feishu_service.verify_and_parse_webhook(dict(request.headers), raw_body, cfg)
    except feishu_service.FeishuWebhookError as e:
        return JSONResponse({"detail": str(e)}, status_code=e.status_code)

    if body.get("type") == "url_verification":
        return {"challenge": body.get("challenge", "")}

    payload = feishu_service.normalize_webhook_event(body)
    if not payload:
        # 非消息事件（如进入会话、成员变更等）直接确认，避免飞书重试
        return {"code": 0, "msg": "ignored"}

    existing = feishu_service.message_already_ingested(payload["message_id"])
    if existing:
        return {"code": 0, "msg": "duplicate skipped", "intake_id": existing.id}

    # 先快速返回 200，再在后台下载附件、解析入台账并回复飞书，避免飞书 3 秒超时重试
    background_tasks.add_task(feishu_service.handle_event_payload, payload, "webhook")
    return {"code": 0, "msg": "ok"}