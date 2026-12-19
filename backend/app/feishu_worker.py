"""飞书长连接收票子进程。

由主进程 app.feishu_service.manager 按配置启停：
    python -u -m app.feishu_worker

使用飞书官方 SDK 建立 WebSocket 长连接接收 im.message.receive_v1 事件，
无需公网回调地址；收到消息后交给 feishu_service.handle_event_payload 入收件箱并回复。
连接状态写入 data/feishu_status.json 供主进程页面展示。
"""
from __future__ import annotations

import logging
import sys
import threading
import traceback


def _payload_from_sdk(data) -> dict | None:
    event = getattr(data, "event", None)
    msg = getattr(event, "message", None) if event is not None else None
    sender = getattr(event, "sender", None) if event is not None else None
    if msg is None:
        return None
    sid = getattr(sender, "sender_id", None) if sender is not None else None
    return {
        "message_id": str(getattr(msg, "message_id", "") or ""),
        "chat_id": str(getattr(msg, "chat_id", "") or ""),
        "chat_type": str(getattr(msg, "chat_type", "") or ""),
        "message_type": str(getattr(msg, "message_type", "") or ""),
        "content": getattr(msg, "content", "") or "",
        "create_time": str(getattr(msg, "create_time", "") or ""),
        "sender_open_id": str(getattr(sid, "open_id", "") or "") if sid is not None else "",
        "sender_type": str(getattr(sender, "sender_type", "") or "") if sender is not None else "",
    }


def main() -> int:
    from . import feishu_service

    cfg = feishu_service.load_config()
    if not (cfg.get("enabled") and cfg.get("app_id") and cfg.get("app_secret")):
        feishu_service.write_runtime_status(state="disabled", last_error="")
        return 0
    if cfg.get("mode") != "long_connection":
        feishu_service.write_runtime_status(state="webhook", last_error="")
        return 0

    try:
        import lark_oapi as lark
        from lark_oapi.core.log import logger as lark_logger
    except Exception as e:
        feishu_service.write_runtime_status(state="error", last_error=f"未安装 lark-oapi：{e}")
        print(f"lark-oapi import failed: {e}", file=sys.stderr)
        return 2

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
        stream=sys.stderr,
        force=True,
    )

    class StatusLogHandler(logging.Handler):
        def emit(self, record):
            try:
                msg = record.getMessage()
            except Exception:
                return
            low = msg.lower()
            try:
                if "connected to" in low:
                    feishu_service.write_runtime_status(state="connected", connected_at=feishu_service._now(), last_error="")
                elif "disconnected to" in low or "trying to reconnect" in low:
                    feishu_service.write_runtime_status(state="connecting")
                elif "connect failed" in low:
                    feishu_service.write_runtime_status(state="error", last_error=msg[:300])
                elif "handle message failed" in low or "receive message loop exit" in low:
                    feishu_service.write_runtime_status(last_error=msg[:300])
            except Exception:
                pass

    status_handler = StatusLogHandler()
    status_handler.setLevel(logging.INFO)
    lark_logger.addHandler(status_handler)

    def on_message(data):
        payload = _payload_from_sdk(data)
        if not payload or not payload.get("message_id"):
            return
        # 每条消息单独线程处理，避免下载/解析/回复阻塞 SDK 心跳与后续事件
        threading.Thread(
            target=feishu_service.handle_event_payload,
            args=(payload, "long_connection"),
            name=f"feishu-msg-{payload['message_id'][-8:]}",
            daemon=True,
        ).start()

    dispatcher = (
        lark.EventDispatcherHandler.builder("", "")
        .register_p2_im_message_receive_v1(on_message)
        .build()
    )
    ws_client = lark.ws.Client(
        cfg["app_id"], cfg["app_secret"],
        log_level=lark.LogLevel.INFO,
        event_handler=dispatcher,
    )

    def on_connected():
        feishu_service.write_runtime_status(state="connected", connected_at=feishu_service._now(), last_error="")

    ws_client.on_reconnected = on_connected
    feishu_service.reset_runtime_status(state="connecting")
    print("feishu long connection starting...", file=sys.stderr)
    try:
        ws_client.start()
    except Exception as e:
        feishu_service.write_runtime_status(state="error", last_error=f"长连接启动失败：{str(e)[:300]}")
        traceback.print_exc()
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())