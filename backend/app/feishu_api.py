"""飞书开放平台 OpenAPI 客户端。

只使用企业自建应用的 tenant_access_token：
- 获取 tenant_access_token 并缓存到过期前；
- 校验机器人能力（/open-apis/bot/v3/info）；
- 下载消息里的文件 / 图片资源；
- 回复文本消息（支持幂等 uuid）。

本地测试可通过环境变量 ACCUCOUNT_FEISHU_API_BASE 指向模拟服务端。
"""
from __future__ import annotations

import json
import os
import threading
import time
import uuid
from typing import Any
from urllib.parse import quote

import httpx

DEFAULT_BASE = "https://open.feishu.cn"
MAX_RESOURCE_BYTES = 20 * 1024 * 1024

AUTH_ERROR_CODES = {99991661, 99991663, 99991664, 99991668, 99991672}


class FeishuAPIError(RuntimeError):
    """飞书 OpenAPI 调用失败，可直接展示给用户。"""


def api_base() -> str:
    return (os.environ.get("ACCUCOUNT_FEISHU_API_BASE") or DEFAULT_BASE).rstrip("/")


def _friendly_error(code: Any, msg: str) -> str:
    text = str(msg or "未知错误")
    if code in (10003, 10014):
        return "App ID 或 App Secret 不正确，请到飞书开放平台核对应用凭证"
    if code in (99991663, 99991664, 99991661):
        return f"飞书访问凭证无效或已过期：{text}（code {code}）"
    if "bot" in text.lower() and ("not" in text.lower() or "未" in text):
        return f"应用凭证有效，但机器人能力不可用：{text}"
    if "permission" in text.lower() or "scope" in text.lower() or "权限" in text:
        return f"应用缺少接口权限：{text}（请在飞书开放平台开通 im:message / im:resource 相关权限并发布版本）"
    return f"{text}（code {code}）" if code not in (None, 0) else text


class FeishuAPI:
    def __init__(self, app_id: str, app_secret: str, *, base_url: str | None = None, timeout: float = 20.0):
        self.app_id = (app_id or "").strip()
        self.app_secret = (app_secret or "").strip()
        self.base_url = (base_url or api_base()).rstrip("/")
        self.timeout = timeout
        self._token = ""
        self._token_expire_at = 0.0
        self._lock = threading.Lock()

    # ------------------------------------------------------------ 基础请求
    def _raw(self, method: str, path: str, *, params: dict | None = None,
             json_body: dict | None = None, headers: dict | None = None) -> httpx.Response:
        url = self.base_url + path
        try:
            with httpx.Client(timeout=self.timeout) as client:
                return client.request(method, url, params=params, json=json_body, headers=headers or {})
        except httpx.HTTPError as e:
            raise FeishuAPIError(f"连接飞书开放平台失败：{e}") from e

    @staticmethod
    def _json(resp: httpx.Response) -> dict:
        try:
            data = resp.json()
        except Exception as e:
            raise FeishuAPIError(f"飞书返回了无法解析的响应（HTTP {resp.status_code}）") from e
        if not isinstance(data, dict):
            raise FeishuAPIError("飞书返回格式异常")
        if resp.status_code >= 400 and data.get("code") in (None, 0):
            raise FeishuAPIError(f"飞书接口 HTTP {resp.status_code}")
        return data

    def _raise_for_code(self, data: dict) -> None:
        code = data.get("code")
        if code not in (None, 0):
            raise FeishuAPIError(_friendly_error(code, str(data.get("msg") or data.get("message") or "")))

    # ------------------------------------------------------------ 凭证
    def tenant_token(self, *, force: bool = False) -> str:
        with self._lock:
            if not force and self._token and time.time() < self._token_expire_at:
                return self._token
            if not self.app_id or not self.app_secret:
                raise FeishuAPIError("尚未配置飞书 App ID / App Secret")
            resp = self._raw("POST", "/open-apis/auth/v3/tenant_access_token/internal", json_body={
                "app_id": self.app_id, "app_secret": self.app_secret,
            })
            data = self._json(resp)
            if data.get("code") not in (None, 0):
                raise FeishuAPIError(_friendly_error(data.get("code"), str(data.get("msg") or "")))
            token = str(data.get("tenant_access_token") or "")
            if not token:
                raise FeishuAPIError("飞书未返回 tenant_access_token")
            expire = int(data.get("expire") or 7200)
            self._token = token
            self._token_expire_at = time.time() + max(60, expire - 180)
            return token

    def _auth_request(self, method: str, path: str, *, params: dict | None = None,
                      json_body: dict | None = None, retry_auth: bool = True) -> httpx.Response:
        token = self.tenant_token()
        resp = self._raw(method, path, params=params, json_body=json_body, headers={
            "Authorization": f"Bearer {token}",
        })
        if resp.status_code == 401 and retry_auth:
            token = self.tenant_token(force=True)
            resp = self._raw(method, path, params=params, json_body=json_body, headers={
                "Authorization": f"Bearer {token}",
            })
        return resp

    # ------------------------------------------------------------ 能力测试
    def test_connection(self) -> dict:
        """验证 App 凭证与机器人能力，返回应用名等信息。"""
        self.tenant_token(force=True)
        resp = self._auth_request("GET", "/open-apis/bot/v3/info")
        data = self._json(resp)
        if resp.status_code >= 400 or data.get("code") not in (None, 0):
            code = data.get("code") if data.get("code") not in (None, 0) else resp.status_code
            raise FeishuAPIError(_friendly_error(code, str(data.get("msg") or f"HTTP {resp.status_code}")))
        bot = data.get("bot") if isinstance(data.get("bot"), dict) else {}
        app_name = str(bot.get("app_name") or data.get("app_name") or "").strip()
        open_id = str(bot.get("open_id") or "").strip()
        return {"ok": True, "app_name": app_name, "bot_open_id": open_id}

    # ------------------------------------------------------------ 消息资源
    def download_message_resource(self, message_id: str, file_key: str, resource_type: str = "file") -> bytes:
        if not message_id or not file_key:
            raise FeishuAPIError("消息缺少 message_id 或资源 key")
        if resource_type not in ("file", "image"):
            raise FeishuAPIError("不支持的资源类型")
        path = (
            f"/open-apis/im/v1/messages/{quote(message_id, safe='')}"
            f"/resources/{quote(file_key, safe='')}"
        )
        resp = self._auth_request("GET", path, params={"type": resource_type})
        if resp.status_code >= 400:
            try:
                data = resp.json()
                raise FeishuAPIError(_friendly_error(data.get("code") or resp.status_code, str(data.get("msg") or "")))
            except FeishuAPIError:
                raise
            except Exception:
                raise FeishuAPIError(f"下载飞书文件失败（HTTP {resp.status_code}）")
        ctype = (resp.headers.get("content-type") or "").lower()
        if "application/json" in ctype:
            data = self._json(resp)
            self._raise_for_code(data)
            raise FeishuAPIError("飞书未返回文件内容")
        content = resp.content
        if len(content) > MAX_RESOURCE_BYTES:
            raise FeishuAPIError("文件超过 20MB 上限")
        return content

    # ------------------------------------------------------------ 回复消息
    def reply_text(self, message_id: str, text: str) -> None:
        if not message_id:
            raise FeishuAPIError("缺少要回复的消息 ID")
        content = json.dumps({"text": (text or "")[:4000]}, ensure_ascii=False)
        # 同一消息的回复使用确定性 uuid，避免重试时重复发送
        uid = str(uuid.uuid5(uuid.NAMESPACE_URL, f"accucount-reply:{message_id}"))
        path = f"/open-apis/im/v1/messages/{quote(message_id, safe='')}/reply"
        resp = self._auth_request("POST", path, json_body={
            "msg_type": "text", "content": content, "uuid": uid,
        })
        data = self._json(resp)
        if resp.status_code >= 400 or data.get("code") not in (None, 0):
            code = data.get("code") if data.get("code") not in (None, 0) else resp.status_code
            raise FeishuAPIError(_friendly_error(code, str(data.get("msg") or f"HTTP {resp.status_code}")))