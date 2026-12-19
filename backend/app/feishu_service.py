"""飞书收票渠道：配置、状态、事件解析、入收件箱与回复。

接入方式：
- long_connection（默认，推荐本机/内网部署）：由子进程 feishu_worker 使用飞书官方 SDK
  建立 WebSocket 长连接接收 im.message.receive_v1 事件，无需公网回调地址；
- webhook：飞书服务器把事件推送到 /api/channels/feishu/events，需要公网 HTTPS 与
  Verification Token / Encrypt Key。

两种方式共用同一套事件处理：校验发送人白名单 → 下载消息附件 → 进入 AI 收件箱 →
同步解析 → 在飞书里回复处理结果。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import mimetypes
import os
import re
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

from sqlalchemy import select

from . import ai_parsers, ai_service
from . import modules as module_service
from .db import DATA_DIR, SessionLocal
from .feishu_api import FeishuAPI, FeishuAPIError
from .models_ai import IntakeMessage

log = logging.getLogger("accucount.feishu")

MODES = {"long_connection": "长连接（推荐）", "webhook": "事件回调"}
RUNTIME_LABELS = {
    "unconfigured": "未配置",
    "disabled": "已停用",
    "connecting": "连接中",
    "connected": "已连接",
    "error": "连接异常",
    "webhook": "事件回调模式",
    "stopped": "已停止",
}
DEFAULT_CONFIG = {
    "enabled": False,
    "mode": "long_connection",
    "app_id": "",
    "app_secret": "",
    "verification_token": "",
    "encrypt_key": "",
    "reply_enabled": True,
    "allowed_senders": [],
    "updated_at": "",
    "updated_by": "",
}

_CONFIG_LOCK = threading.Lock()
_STATUS_LOCK = threading.Lock()


class FeishuConfigError(ValueError):
    """配置不合法，可直接返回给前端。"""


class FeishuWebhookError(Exception):
    def __init__(self, message: str, status_code: int = 401):
        super().__init__(message)
        self.status_code = status_code


class FeishuUnsupported(Exception):
    """消息类型或附件不受支持，需要回复给发送人。"""


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def config_path() -> Path:
    return Path(DATA_DIR) / "feishu_config.json"


def status_path() -> Path:
    return Path(DATA_DIR) / "feishu_status.json"


def _atomic_write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _read_json(path: Path) -> dict:
    try:
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
    except Exception:
        log.warning("读取 %s 失败", path, exc_info=True)
    return {}


def _env_config() -> dict:
    """容器化部署可用环境变量提供只读默认配置（没有配置文件时生效）。"""
    def flag(name: str, default: bool) -> bool:
        v = os.environ.get(name)
        if v is None:
            return default
        return v.strip().lower() in ("1", "true", "yes", "on")

    allowed_raw = os.environ.get("ACCUCOUNT_FEISHU_ALLOWED_SENDERS", "")
    allowed = [x.strip() for x in re.split(r"[,;\s]+", allowed_raw) if x.strip()]
    app_id = os.environ.get("ACCUCOUNT_FEISHU_APP_ID", "").strip()
    app_secret = os.environ.get("ACCUCOUNT_FEISHU_APP_SECRET", "").strip()
    enabled_env = os.environ.get("ACCUCOUNT_FEISHU_ENABLED")
    enabled = bool(app_id and app_secret) if enabled_env is None else flag("ACCUCOUNT_FEISHU_ENABLED", False)
    mode = (os.environ.get("ACCUCOUNT_FEISHU_MODE") or "long_connection").strip()
    if mode not in MODES:
        mode = "long_connection"
    return {
        **DEFAULT_CONFIG,
        "enabled": enabled,
        "mode": mode,
        "app_id": app_id,
        "app_secret": app_secret,
        "verification_token": os.environ.get("ACCUCOUNT_FEISHU_VERIFICATION_TOKEN", "").strip(),
        "encrypt_key": os.environ.get("ACCUCOUNT_FEISHU_ENCRYPT_KEY", "").strip(),
        "reply_enabled": flag("ACCUCOUNT_FEISHU_REPLY_ENABLED", True),
        "allowed_senders": allowed,
        "updated_by": "env",
    }


def _normalize_config(raw: dict, source: str = "file") -> dict:
    cfg = dict(DEFAULT_CONFIG)
    cfg.update({k: raw.get(k) for k in DEFAULT_CONFIG if k in raw and raw.get(k) is not None})
    cfg["enabled"] = bool(cfg.get("enabled"))
    cfg["reply_enabled"] = bool(cfg.get("reply_enabled", True))
    cfg["mode"] = cfg.get("mode") if cfg.get("mode") in MODES else "long_connection"
    for key in ("app_id", "app_secret", "verification_token", "encrypt_key", "updated_at", "updated_by"):
        cfg[key] = str(cfg.get(key) or "").strip()
    allowed = cfg.get("allowed_senders") or []
    if not isinstance(allowed, list):
        allowed = [x.strip() for x in re.split(r"[,;\s]+", str(allowed)) if x.strip()]
    cfg["allowed_senders"] = list(dict.fromkeys(str(x).strip() for x in allowed if str(x).strip()))
    cfg["_source"] = source
    return cfg


def load_config() -> dict:
    """读取配置：data/feishu_config.json 优先，其次环境变量。"""
    path = config_path()
    if path.exists():
        raw = _read_json(path)
        if raw:
            return _normalize_config(raw, "file")
    return _normalize_config(_env_config(), "env" if (os.environ.get("ACCUCOUNT_FEISHU_APP_ID") or "").strip() else "none")


def _public_config(cfg: dict) -> dict:
    return {
        "enabled": bool(cfg.get("enabled")),
        "configured": bool(cfg.get("app_id") and cfg.get("app_secret")),
        "mode": cfg.get("mode") or "long_connection",
        "mode_label": MODES.get(cfg.get("mode"), cfg.get("mode")),
        "app_id": cfg.get("app_id") or "",
        "has_secret": bool(cfg.get("app_secret")),
        "reply_enabled": bool(cfg.get("reply_enabled", True)),
        "allowed_senders": list(cfg.get("allowed_senders") or []),
        "webhook": {
            "path": "/api/channels/feishu/events",
            "has_verification_token": bool(cfg.get("verification_token")),
            "has_encrypt_key": bool(cfg.get("encrypt_key")),
        },
        "updated_at": cfg.get("updated_at") or "",
        "updated_by": cfg.get("updated_by") or "",
        "source": cfg.get("_source") or "none",
    }


def save_config(data: dict, user: dict) -> dict:
    """保存配置（不修改密钥时 App Secret 可留空），然后重启长连接进程。"""
    existing = load_config()
    app_id = str(data.get("app_id") or "").strip()[:80]
    secret_input = str(data.get("app_secret") or "").strip()[:300]
    mode = str(data.get("mode") or "long_connection").strip()
    if mode not in MODES:
        raise FeishuConfigError("接入方式不合法")
    enabled = bool(data.get("enabled"))
    if not app_id:
        raise FeishuConfigError("请填写飞书 App ID")
    if secret_input:
        app_secret = secret_input
    elif existing.get("app_id") == app_id and existing.get("app_secret"):
        app_secret = existing["app_secret"]
    else:
        raise FeishuConfigError("请填写飞书 App Secret")
    verification_token = str(data.get("verification_token") or "").strip()[:200]
    if not verification_token and existing.get("app_id") == app_id and existing.get("verification_token"):
        verification_token = existing["verification_token"]
    encrypt_key = str(data.get("encrypt_key") or "").strip()[:200]
    if not encrypt_key and existing.get("app_id") == app_id and existing.get("encrypt_key"):
        encrypt_key = existing["encrypt_key"]
    if enabled and mode == "webhook" and not (verification_token or encrypt_key):
        raise FeishuConfigError("事件回调模式需要至少填写 Verification Token 或 Encrypt Key，用于校验请求来源")
    allowed_raw = data.get("allowed_senders") or []
    if not isinstance(allowed_raw, list):
        allowed_raw = re.split(r"[,;\s]+", str(allowed_raw))
    allowed = list(dict.fromkeys(str(x).strip()[:80] for x in allowed_raw if str(x).strip()))[:200]
    cfg = {
        "enabled": enabled,
        "mode": mode,
        "app_id": app_id,
        "app_secret": app_secret,
        "verification_token": verification_token,
        "encrypt_key": encrypt_key,
        "reply_enabled": bool(data.get("reply_enabled", True)),
        "allowed_senders": allowed,
        "updated_at": _now(),
        "updated_by": str((user or {}).get("username") or "system")[:40],
    }
    with _CONFIG_LOCK:
        _atomic_write(config_path(), cfg)
    manager.restart()
    return cfg


def reset_runtime_status(*, state: str = "connecting", clear_error: bool = True) -> None:
    with _STATUS_LOCK:
        prev = _read_json(status_path())
        data = {k: prev.get(k) for k in ("last_event_at", "last_event_id", "last_event_summary", "last_reply_error")}
        data.update({
            "state": state,
            "pid": os.getpid(),
            "started_at": _now(),
            "connected_at": "",
            "updated_at": _now(),
        })
        if clear_error:
            data["last_error"] = ""
        else:
            data["last_error"] = prev.get("last_error") or ""
        _atomic_write(status_path(), data)


def write_runtime_status(**fields) -> None:
    with _STATUS_LOCK:
        data = _read_json(status_path())
        data.update(fields)
        data["updated_at"] = _now()
        data.setdefault("pid", os.getpid())
        _atomic_write(status_path(), data)


def read_runtime_status() -> dict:
    return _read_json(status_path())


# ------------------------------------------------------------------ 长连接进程管理
class FeishuManager:
    def __init__(self) -> None:
        self._proc: subprocess.Popen | None = None
        self._log_file = None
        self._lock = threading.RLock()

    def _log_path(self) -> Path:
        return Path(DATA_DIR) / "feishu_worker.log"

    def _stop_locked(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is not None:
            try:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait(timeout=2)
            except Exception:
                log.warning("停止飞书长连接进程失败", exc_info=True)
        if self._log_file is not None:
            try:
                self._log_file.close()
            except Exception:
                pass
            self._log_file = None

    def _start_locked(self) -> None:
        if not module_service.is_enabled("ai_tax.feishu"):
            return
        cfg = load_config()
        if not (cfg.get("enabled") and cfg.get("app_id") and cfg.get("app_secret") and cfg.get("mode") == "long_connection"):
            return
        if os.environ.get("ACCUCOUNT_FEISHU_DISABLE_WORKER") == "1":
            return
        reset_runtime_status(state="connecting")
        backend_dir = Path(__file__).resolve().parent.parent
        log_path = self._log_path()
        try:
            if log_path.exists() and log_path.stat().st_size > 2_000_000:
                log_path.unlink()
        except Exception:
            pass
        try:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            self._log_file = open(log_path, "ab", buffering=0)
            env = os.environ.copy()
            env["PYTHONUNBUFFERED"] = "1"
            env["ACCUCOUNT_FEISHU_WORKER"] = "1"
            cmd = [sys.executable, "-u", "-m", "app.feishu_worker"]
            self._proc = subprocess.Popen(
                cmd, cwd=str(backend_dir), env=env,
                stdout=self._log_file, stderr=subprocess.STDOUT,
            )
        except Exception as e:
            log.error("启动飞书长连接进程失败", exc_info=True)
            self._proc = None
            write_runtime_status(state="error", last_error=f"启动长连接进程失败：{e}") 
            return
        # 给子进程一点启动时间，若立即退出则把退出原因写进状态
        time.sleep(0.2)
        proc = self._proc
        if proc is not None and proc.poll() is not None:
            code = proc.returncode
            self._stop_locked()
            write_runtime_status(state="error", last_error=f"飞书长连接进程启动失败（退出码 {code}），请检查 App ID / Secret 或服务日志")

    def start(self) -> None:
        with self._lock:
            self._stop_locked()
            self._start_locked()

    def stop(self) -> None:
        with self._lock:
            had = self._proc is not None
            self._stop_locked()
            if had:
                write_runtime_status(state="stopped")

    def restart(self) -> None:
        with self._lock:
            self._stop_locked()
            cfg = load_config()
            if cfg.get("enabled") and cfg.get("mode") == "long_connection" and cfg.get("app_id") and cfg.get("app_secret"):
                self._start_locked()
            else:
                prev = read_runtime_status()
                state = "disabled" if not cfg.get("enabled") else (
                    "webhook" if cfg.get("mode") == "webhook" else "stopped"
                )
                with _STATUS_LOCK:
                    prev.update({"state": state, "updated_at": _now(), "last_error": ""})
                    _atomic_write(status_path(), prev)

    def status(self, cfg: dict | None = None) -> dict:
        cfg = cfg or load_config()
        configured = bool(cfg.get("app_id") and cfg.get("app_secret"))
        base = {
            "running": False, "pid": None, "started_at": "", "connected_at": "",
            "last_event_at": "", "last_event_id": "", "last_event_summary": "",
            "last_error": "", "last_reply_error": "", "detail": "",
        }
        if not configured:
            state = "unconfigured"
            detail = "填写飞书 App ID 与 App Secret 后即可启用"
        elif not cfg.get("enabled"):
            state = "disabled"
            detail = "渠道已保存但未启用"
        elif cfg.get("mode") == "webhook":
            stored = read_runtime_status()
            state = "webhook"
            detail = "事件回调模式：飞书服务器会推送消息到 /api/channels/feishu/events"
            base.update({k: stored.get(k, "") for k in ("last_event_at", "last_event_id", "last_event_summary", "last_reply_error")})
        else:
            with self._lock:
                proc = self._proc
                running = proc is not None and proc.poll() is None
                if running:
                    stored = read_runtime_status()
                    state = stored.get("state") or "connecting"
                    if state not in ("connecting", "connected", "error"):
                        state = "connecting"
                    base.update({
                        "running": True,
                        "pid": proc.pid,
                        "started_at": stored.get("started_at") or "",
                        "connected_at": stored.get("connected_at") or "",
                        "last_event_at": stored.get("last_event_at") or "",
                        "last_event_id": stored.get("last_event_id") or "",
                        "last_event_summary": stored.get("last_event_summary") or "",
                        "last_error": stored.get("last_error") or "",
                        "last_reply_error": stored.get("last_reply_error") or "",
                    })
                    detail = "WebSocket 长连接运行中" if state == "connected" else (
                        "正在连接飞书开放平台…" if state == "connecting" else "连接异常，SDK 正在自动重试，请检查 App ID / Secret 与网络"
                    )
                else:
                    stored = read_runtime_status()
                    if os.environ.get("ACCUCOUNT_FEISHU_DISABLE_WORKER") == "1":
                        state = "stopped"
                        detail = "当前环境已禁用长连接子进程（仅使用事件回调或测试）"
                    else:
                        state = "error" if stored.get("last_error") or stored.get("state") == "error" else "stopped"
                        detail = "长连接未运行，请保存配置或重启服务以重新连接"
                    base.update({
                        "last_event_at": stored.get("last_event_at") or "",
                        "last_event_id": stored.get("last_event_id") or "",
                        "last_event_summary": stored.get("last_event_summary") or "",
                        "last_error": stored.get("last_error") or "",
                        "last_reply_error": stored.get("last_reply_error") or "",
                    })
        base.update({"state": state, "state_label": RUNTIME_LABELS.get(state, state), "detail": detail})
        return base


manager = FeishuManager()


def public_status() -> dict:
    cfg = load_config()
    out = _public_config(cfg)
    out["runtime"] = manager.status(cfg)
    return out


def test_connection(app_id: str = "", app_secret: str = "") -> dict:
    cfg = load_config()
    aid = (app_id or "").strip() or cfg.get("app_id") or ""
    secret = (app_secret or "").strip()
    if not secret and aid == (cfg.get("app_id") or ""):
        secret = cfg.get("app_secret") or ""
    if not aid or not secret:
        return {"ok": False, "message": "请先填写 App ID 与 App Secret"}
    try:
        info = FeishuAPI(aid, secret).test_connection()
        name = info.get("app_name") or ""
        msg = f"连接成功{f'：{name}' if name else ''}，应用凭证与机器人能力均正常"
        return {"ok": True, "message": msg, "app_name": name}
    except FeishuAPIError as e:
        return {"ok": False, "message": str(e)}


# ------------------------------------------------------------------ 事件解析
def _parse_json_content(content) -> dict:
    if isinstance(content, dict):
        return content
    try:
        data = json.loads(str(content or "{}"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _clean_text(text: str) -> str:
    return re.sub(r"@_user_\d+", "", str(text or "")).strip()


def _guess_mime(filename: str, default: str = "application/octet-stream") -> str:
    mime, _ = mimetypes.guess_type(filename or "")
    return mime or default


def _image_ext(data: bytes, content_type: str = "") -> str:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data.startswith(b"GIF87a") or data.startswith(b"GIF89a"):
        return ".gif"
    if data.startswith(b"BM"):
        return ".bmp"
    ct = (content_type or "").lower()
    if "png" in ct:
        return ".png"
    if "jpeg" in ct or "jpg" in ct:
        return ".jpg"
    return ".png"


def message_already_ingested(message_id: str) -> IntakeMessage | None:
    if not message_id:
        return None
    db = SessionLocal()
    try:
        return db.scalar(select(IntakeMessage).where(
            IntakeMessage.channel == "feishu",
            IntakeMessage.external_id == message_id[:120],
        ))
    finally:
        db.close()


def extract_message_inputs(payload: dict, api: FeishuAPI) -> tuple[str, list[tuple[str, bytes, str]]]:
    """把飞书消息转换成收件箱的 text + files。"""
    message_id = str(payload.get("message_id") or "")
    mtype = str(payload.get("message_type") or "")
    content = _parse_json_content(payload.get("content"))
    text = ""
    files: list[tuple[str, bytes, str]] = []

    def add_file(filename: str, data: bytes, mime: str = ""):
        ext = Path(filename).suffix.lower()
        if ext not in ai_parsers.ALLOWED_EXTENSIONS:
            raise FeishuUnsupported(
                f"暂不支持文件「{filename}」的格式（{ext or '无扩展名'}），"
                "请发送 PDF / XML / Excel / CSV / TXT / OFD / 图片"
            )
        if len(data) > ai_parsers.MAX_UPLOAD_BYTES:
            raise FeishuUnsupported(f"文件「{filename}」超过 20MB 上限")
        files.append((filename, data, mime or _guess_mime(filename)))

    if mtype == "text":
        raw = content.get("text")
        if raw is None:
            raw = payload.get("content") if isinstance(payload.get("content"), str) else ""
        text = _clean_text(raw)
        if not text:
            raise FeishuUnsupported("没有读到文字内容，请直接发送发票文件或票据要素文字")
    elif mtype == "file":
        file_key = str(content.get("file_key") or "")
        filename = str(content.get("file_name") or "").strip() or f"feishu_file_{file_key[-8:] or 'x'}"
        if not file_key:
            raise FeishuUnsupported("飞书文件消息缺少 file_key，无法下载")
        data = api.download_message_resource(message_id, file_key, "file")
        add_file(filename, data)
    elif mtype == "image":
        image_key = str(content.get("image_key") or "")
        if not image_key:
            raise FeishuUnsupported("飞书图片消息缺少 image_key，无法下载")
        data = api.download_message_resource(message_id, image_key, "image")
        ext = _image_ext(data)
        add_file(f"feishu_image_{message_id[-8:] or 'x'}{ext}", data)
    elif mtype == "post":
        # 富文本：{"title": "...", "content": [[{"tag":"text","text":"..."},{"tag":"img","image_key":"..."}]]}
        # 也可能带语言包装：{"zh_cn": {"title": ..., "content": [...]}}
        body = content
        if "content" not in body and isinstance(body.get("zh_cn"), dict):
            body = body["zh_cn"]
        elif "content" not in body:
            for v in body.values():
                if isinstance(v, dict) and "content" in v:
                    body = v
                    break
        lines: list[str] = []
        title = _clean_text(body.get("title") or "")
        if title:
            lines.append(title)
        for para in body.get("content") or []:
            if not isinstance(para, list):
                continue
            parts: list[str] = []
            for el in para:
                if not isinstance(el, dict):
                    continue
                tag = el.get("tag")
                if tag in ("text", "a", "md"):
                    parts.append(str(el.get("text") or ""))
                elif tag == "at":
                    parts.append(" " + str(el.get("user_name") or el.get("user_id") or "") + " ")
                elif tag == "code_block":
                    parts.append(str(el.get("text") or ""))
                elif tag == "img":
                    key = str(el.get("image_key") or "")
                    if key:
                        try:
                            data = api.download_message_resource(message_id, key, "image")
                            ext = _image_ext(data)
                            add_file(f"feishu_image_{key[-8:]}{ext}", data)
                        except FeishuAPIError:
                            lines.append("[图片下载失败]")
            line = _clean_text("".join(parts))
            if line:
                lines.append(line)
        text = "\n".join(lines).strip()
        if not text and not files:
            raise FeishuUnsupported("富文本消息里没有可识别的文字或图片")
    elif mtype in ("media", "audio", "sticker", "interactive", "share_chat", "share_user"):
        raise FeishuUnsupported(
            "暂不支持该类型消息，请直接发送发票文件（PDF/XML/Excel/CSV/TXT/OFD/图片）或票据文字内容"
        )
    else:
        raise FeishuUnsupported(f"暂不支持消息类型 {mtype or '未知'}，请发送发票文件或文字内容")

    if len(files) > 20:
        raise FeishuUnsupported("单条消息附件超过 20 个，已拒绝")
    return text, files


def _safe_reply(api: FeishuAPI, message_id: str, text: str, cfg: dict) -> str:
    """回复失败不影响收票主流程；返回 sent / skipped / failed:...。"""
    if not cfg.get("reply_enabled", True):
        return "skipped"
    try:
        api.reply_text(message_id, text)
        return "sent"
    except Exception as e:
        log.warning("飞书回复失败：%s", e)
        try:
            write_runtime_status(last_reply_error=str(e)[:300])
        except Exception:
            pass
        return f"failed: {e}"


def format_intake_reply(detail: dict) -> str:
    lines = [f"已收到票据：AI 财税收件箱 #{detail.get('id')}（{detail.get('status_label') or detail.get('status')}）"]
    items = detail.get("items") or []
    for it in items[:10]:
        name = it.get("filename") if it.get("kind") == "file" else "文字内容"
        name = name or "未命名内容"
        st = it.get("status")
        pd = it.get("parsed_data") or {}
        if st == "imported":
            extra = f"，重复跳过 {pd.get('duplicates')} 张" if pd.get("duplicates") else ""
            errs = pd.get("errors") or []
            tail = f"；另有 {len(errs)} 条问题" if errs else ""
            lines.append(f"• {name}：已入台账，新增 {pd.get('inserted', 0)} 张发票{extra}{tail}")
        elif st == "duplicate":
            lines.append(f"• {name}：发票已在台账中，已跳过重复入账")
        elif st == "needs_review":
            lines.append(f"• {name}：需补充要素或等待 OCR，请到 AccuCount 核对")
        else:
            err = str(it.get("error") or "").strip()
            lines.append(f"• {name}：{it.get('status_label') or st}" + (f"（{err[:120]}）" if err else ""))
    if len(items) > 10:
        lines.append(f"… 另有 {len(items) - 10} 项明细")
    if detail.get("status") in ("done", "partial"):
        lines.append("请到 AccuCount 的「发票台账」核对并生成凭证草稿。")
    if detail.get("error"):
        lines.append(f"说明：{str(detail.get('error'))[:200]}")
    return "\n".join(lines)[:1500]


def _payload_for_raw(payload: dict) -> dict:
    return {
        "message_id": payload.get("message_id") or "",
        "chat_id": payload.get("chat_id") or "",
        "chat_type": payload.get("chat_type") or "",
        "message_type": payload.get("message_type") or "",
        "sender_open_id": payload.get("sender_open_id") or "",
        "create_time": payload.get("create_time") or "",
    }


def handle_event_payload(payload: dict, source: str = "webhook") -> dict:
    """处理一条消息事件：入收件箱、同步解析、在飞书回复结果。

    该函数线程安全，可供长连接子进程与 HTTP 回调后台任务共用；永不向调用方抛异常。
    """
    message_id = str(payload.get("message_id") or "")
    sender_open_id = str(payload.get("sender_open_id") or "")
    mtype = str(payload.get("message_type") or "")
    summary = ""
    try:
        cfg = load_config()
        if not cfg.get("enabled"):
            return {"ok": False, "reason": "disabled"}
        if not message_id:
            return {"ok": False, "reason": "missing_message_id"}
        existing = message_already_ingested(message_id)
        if existing:
            summary = f"重复消息已忽略（已有收件箱 #{existing.id}）"
            write_runtime_status(last_event_at=_now(), last_event_id=message_id, last_event_summary=summary)
            return {"ok": True, "duplicate": True, "intake_id": existing.id, "summary": summary}

        api = FeishuAPI(cfg["app_id"], cfg["app_secret"])
        allowed = cfg.get("allowed_senders") or []
        if allowed and sender_open_id not in allowed:
            summary = "发送人不在白名单，已忽略"
            reply = (
                "当前飞书账号不在 AccuCount 收票白名单内。\n"
                f"请把以下 open_id 发给管理员加入白名单：{sender_open_id or '（未知）'}"
            )
            _safe_reply(api, message_id, reply, cfg)
            write_runtime_status(last_event_at=_now(), last_event_id=message_id, last_event_summary=summary)
            return {"ok": False, "reason": "forbidden_sender", "summary": summary}

        try:
            text, files = extract_message_inputs(payload, api)
        except FeishuUnsupported as e:
            summary = f"消息未受理：{str(e)[:120]}"
            _safe_reply(api, message_id, f"未能收票：{e}", cfg)
            write_runtime_status(last_event_at=_now(), last_event_id=message_id, last_event_summary=summary)
            return {"ok": False, "reason": "unsupported", "message": str(e), "summary": summary}
        except FeishuAPIError as e:
            summary = f"下载飞书附件失败：{str(e)[:120]}"
            _safe_reply(api, message_id, f"票据接收失败：{e}", cfg)
            write_runtime_status(last_event_at=_now(), last_event_id=message_id, last_event_summary=summary, last_error=str(e)[:300])
            return {"ok": False, "reason": "download_failed", "message": str(e), "summary": summary}

        subject = f"飞书消息 · {payload.get('chat_type') or 'chat'}"
        db = SessionLocal()
        try:
            try:
                msg, job = ai_service.create_intake(
                    db, channel="feishu", text=text, files=files, user={"username": "feishu"},
                    external_id=message_id, sender=sender_open_id, subject=subject,
                    raw_payload=_payload_for_raw(payload),
                )
            except ai_service.AiError as e:
                summary = f"入收件箱失败：{str(e)[:120]}"
                _safe_reply(api, message_id, f"票据接收失败：{e}", cfg)
                write_runtime_status(last_event_at=_now(), last_event_id=message_id, last_event_summary=summary)
                return {"ok": False, "reason": "intake_rejected", "message": str(e), "summary": summary}
            intake_id, job_id = msg.id, job.id
        finally:
            db.close()

        # 同步处理：收票消息需要把结果回复到飞书，长连接线程里单独起线程执行不阻塞心跳
        ai_service.process_intake_job(job_id)
        db2 = SessionLocal()
        try:
            detail = ai_service.get_intake_detail(db2, intake_id)
        finally:
            db2.close()
        reply_text = format_intake_reply(detail)
        reply_status = _safe_reply(api, message_id, reply_text, cfg)
        summary = f"收件箱 #{intake_id} · {detail.get('status_label')} · {detail.get('item_count')} 项"
        write_runtime_status(
            last_event_at=_now(), last_event_id=message_id, last_event_summary=summary,
            last_error="", last_reply_error="" if reply_status in ("sent", "skipped") else reply_status[:300],
        )
        log.info("飞书收票成功 intake=%s source=%s reply=%s", intake_id, source, reply_status)
        return {
            "ok": True, "intake_id": intake_id, "status": detail.get("status"),
            "summary": summary, "reply": reply_status, "reply_text": reply_text,
        }
    except Exception as e:  # 兜底：单个事件失败不能拖垮长连接或回调
        log.exception("处理飞书事件异常 message_id=%s", message_id)
        try:
            write_runtime_status(last_event_at=_now(), last_event_id=message_id,
                                 last_event_summary=f"处理异常：{str(e)[:120]}", last_error=str(e)[:300])
        except Exception:
            pass
        return {"ok": False, "reason": "exception", "message": str(e), "summary": summary}


# ------------------------------------------------------------------ HTTP 回调校验
def _decrypt_payload(encrypt_b64: str, encrypt_key: str) -> dict:
    from Crypto.Cipher import AES
    from Crypto.Util.Padding import unpad

    key = hashlib.sha256(encrypt_key.encode("utf-8")).digest()
    try:
        raw = base64.b64decode(encrypt_b64)
        iv, cipher_text = raw[:16], raw[16:]
        plain = unpad(AES.new(key, AES.MODE_CBC, iv).decrypt(cipher_text), 16)
        data = json.loads(plain.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("payload is not object")
        return data
    except Exception as e:
        raise FeishuWebhookError(f"飞书回调内容解密失败：{e}", 400) from e


def verify_and_parse_webhook(headers: dict, raw_body: bytes, cfg: dict) -> dict:
    """校验飞书 HTTP 回调（Token 或 Encrypt Key 签名）并返回事件 JSON。"""
    h = {str(k).lower(): str(v) for k, v in (headers or {}).items()}
    try:
        body = json.loads(raw_body.decode("utf-8"))
        if not isinstance(body, dict):
            raise ValueError("not object")
    except Exception as e:
        raise FeishuWebhookError("请求体不是合法 JSON", 400) from e
    encrypt_key = str(cfg.get("encrypt_key") or "")
    token_cfg = str(cfg.get("verification_token") or "")
    if not token_cfg and not encrypt_key:
        raise FeishuWebhookError("飞书回调未配置校验 Token / Encrypt Key，已拒绝", 403)
    if "encrypt" in body:
        if not encrypt_key:
            raise FeishuWebhookError("飞书回调已加密，但未配置 Encrypt Key", 401)
        ts = h.get("x-lark-request-timestamp", "")
        nonce = h.get("x-lark-request-nonce", "")
        sig = h.get("x-lark-signature", "")
        if ts and nonce and sig:
            base = ts + nonce + encrypt_key + raw_body.decode("utf-8")
            expected = hashlib.sha256(base.encode("utf-8")).hexdigest()
            if not hmac.compare_digest(expected, sig):
                raise FeishuWebhookError("飞书回调签名校验失败", 401)
        return _decrypt_payload(str(body.get("encrypt") or ""), encrypt_key)
    if token_cfg:
        token = body.get("token") or (body.get("header") or {}).get("token") or h.get("x-lark-request-token", "")
        if not hmac.compare_digest(str(token or ""), token_cfg):
            raise FeishuWebhookError("Verification Token 校验失败", 401)
    return body


def normalize_webhook_event(body: dict) -> dict | None:
    """把飞书 v2 事件体转换为长连接共用的消息 payload。"""
    if body.get("type") == "url_verification":
        return None
    header = body.get("header") if isinstance(body.get("header"), dict) else {}
    if header.get("event_type") != "im.message.receive_v1":
        return None
    event = body.get("event") if isinstance(body.get("event"), dict) else {}
    msg = event.get("message") if isinstance(event.get("message"), dict) else {}
    sender = event.get("sender") if isinstance(event.get("sender"), dict) else {}
    sid = sender.get("sender_id") if isinstance(sender.get("sender_id"), dict) else {}
    if not msg.get("message_id"):
        return None
    return {
        "message_id": str(msg.get("message_id") or ""),
        "chat_id": str(msg.get("chat_id") or ""),
        "chat_type": str(msg.get("chat_type") or ""),
        "message_type": str(msg.get("message_type") or ""),
        "content": msg.get("content") or "",
        "create_time": str(msg.get("create_time") or ""),
        "sender_open_id": str(sid.get("open_id") or ""),
        "sender_type": str(sender.get("sender_type") or ""),
    }