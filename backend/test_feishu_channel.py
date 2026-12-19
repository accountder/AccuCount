"""飞书收票渠道端到端测试。

用本地模拟飞书 OpenAPI 服务端验证：
1. 配置读取/保存/校验、只读权限、测试连接
2. HTTP 回调校验（Verification Token、URL challenge、Encrypt Key 解密与签名）
3. 文字消息、XML 文件、图片、富文本(post) 收票入收件箱并解析入发票台账
4. 消息幂等去重、发送人 open_id 白名单、不支持类型/格式的友好回复
5. 飞书回复（含处理结果摘要）与关闭回复开关
"""
import base64
import hashlib
import io
import json
import os
import re
import tempfile
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

os.environ["ACCUCOUNT_DATA"] = tempfile.mkdtemp(prefix="accucount-feishu-")
os.environ.pop("ACCUCOUNT_DB_URL", None)
os.environ.pop("CNERP_DB_URL", None)
os.environ.pop("CNERP_DATA", None)
for _k in list(os.environ):
    if _k.startswith("ACCUCOUNT_FEISHU_"):
        os.environ.pop(_k, None)

APP_ID = "cli_test_app"
APP_SECRET = "secret_test_123"

XML_BYTES = """<?xml version="1.0" encoding="UTF-8"?>
<EInvoice>
  <Header>
    <Fphm>26120000000000000003</Fphm>
    <Fpdm></Fpdm>
    <Kprq>2026-12-09</Kprq>
    <Fplx>电子发票（增值税专用发票）</Fplx>
  </Header>
  <XsfMc>武汉办公设备有限公司</XsfMc>
  <XsfNsrsbh>91420100SELLER009</XsfNsrsbh>
  <GmfMc>财务公司</GmfMc>
  <GmfNsrsbh>91420000TESTCOMPANY</GmfNsrsbh>
  <HjJe>800.00</HjJe>
  <HjSe>104.00</HjSe>
  <Jshj>904.00</Jshj>
  <Sl>13%</Sl>
  <Bz>办公耗材采购</Bz>
  <InvoiceLine>
    <ItemName>办公耗材</ItemName>
    <Amount>800.00</Amount>
    <TaxAmount>104.00</TaxAmount>
    <TaxRate>13%</TaxRate>
  </InvoiceLine>
</EInvoice>
""".encode("utf-8")

STRUCTURED_TEXT = """发票号码：26120000000000000099
开票日期：2026-12-10
发票种类：增值税专用发票
销售方：武汉办公用品有限公司
购买方：财务公司
合计金额：300.00
合计税额：39.00
价税合计：339.00"""

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"fake-png-data"


class MockFeishuHandler(BaseHTTPRequestHandler):
    server_version = "MockFeishu/1.0"

    def log_message(self, fmt, *args):
        return

    def _json(self, code, payload):
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _bytes(self, code, data, content_type="application/octet-stream"):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(n) if n else b""

    def _authed(self):
        return self.headers.get("Authorization") == "Bearer t-mock-token"

    def do_POST(self):
        raw = self._body()
        if self.path == "/open-apis/auth/v3/tenant_access_token/internal":
            data = json.loads(raw or b"{}")
            self.server.token_calls += 1
            if data.get("app_id") == APP_ID and data.get("app_secret") == APP_SECRET:
                return self._json(200, {"code": 0, "msg": "ok", "tenant_access_token": "t-mock-token", "expire": 7200})
            return self._json(200, {"code": 10003, "msg": "invalid app_id or app_secret"})
        m = re.match(r"^/open-apis/im/v1/messages/([^/]+)/reply$", urlparse(self.path).path)
        if m:
            if not self._authed():
                return self._json(401, {"code": 99991663, "msg": "invalid token"})
            data = json.loads(raw or b"{}")
            self.server.replies.append({
                "message_id": unquote(m.group(1)), "msg_type": data.get("msg_type"),
                "text": json.loads(data.get("content") or "{}").get("text", ""),
                "uuid": data.get("uuid", ""),
            })
            return self._json(200, {"code": 0, "msg": "ok", "data": {"message_id": "om_reply"}})
        return self._json(404, {"code": 404, "msg": "not found"})

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        if path == "/open-apis/bot/v3/info":
            if not self._authed():
                return self._json(401, {"code": 99991663, "msg": "invalid token"})
            return self._json(200, {"code": 0, "msg": "ok", "bot": {"app_name": "AccuCount 测试机器人", "open_id": "ou_bot"}})
        m = re.match(r"^/open-apis/im/v1/messages/([^/]+)/resources/([^/]+)$", path)
        if m:
            if not self._authed():
                return self._json(401, {"code": 99991663, "msg": "invalid token"})
            msg_id, key = unquote(m.group(1)), unquote(m.group(2))
            q = parse_qs(parsed.query)
            self.server.downloads.append({"message_id": msg_id, "key": key, "type": (q.get("type") or [""])[0]})
            if key == "file_invoice_xml":
                return self._bytes(200, XML_BYTES, "application/xml")
            if key in ("img_1", "img_2"):
                return self._bytes(200, PNG_BYTES, "image/png")
            if key == "file_zip":
                return self._bytes(200, b"PK\x03\x04fake-zip", "application/zip")
            return self._json(404, {"code": 234001, "msg": "resource not found"})
        return self._json(404, {"code": 404, "msg": "not found"})


mock = ThreadingHTTPServer(("127.0.0.1", 0), MockFeishuHandler)
mock.replies = []
mock.downloads = []
mock.token_calls = 0
threading.Thread(target=mock.serve_forever, daemon=True).start()
os.environ["ACCUCOUNT_FEISHU_API_BASE"] = f"http://127.0.0.1:{mock.server_port}"

from fastapi.testclient import TestClient  # noqa: E402
from Crypto.Cipher import AES  # noqa: E402
from Crypto.Util.Padding import pad  # noqa: E402

from app.main import app  # noqa: E402
from app import feishu_service  # noqa: E402

PASSED = 0


def ok(msg):
    global PASSED
    PASSED += 1
    print(f"  ✓ {msg}")


def check(resp, code=200):
    assert resp.status_code == code, f"期望 HTTP {code}，实际 {resp.status_code}：{resp.text}"
    return resp.json()


def event_text(message_id, text, open_id="ou_user_1", token="vtoken123", msg_type="text", content=None):
    return {
        "token": token,
        "header": {"event_type": "im.message.receive_v1", "event_id": "ev_" + message_id, "token": token},
        "event": {
            "sender": {"sender_type": "user", "sender_id": {"open_id": open_id}},
            "message": {
                "message_id": message_id, "chat_id": "oc_chat_1", "chat_type": "p2p",
                "message_type": msg_type, "create_time": "1766200000000",
                "content": json.dumps(content if content is not None else {"text": text}, ensure_ascii=False),
            },
        },
    }


def post_event(client, body):
    return client.post("/api/channels/feishu/events", json=body)


try:
    with TestClient(app) as client:
        admin = {"Authorization": "Bearer " + check(client.post(
            "/api/login", json={"username": "admin", "password": "admin123"}))["token"]}
        check(client.put("/api/company", headers=admin, json={
            "name": "财务公司", "tax_no": "91420000TESTCOMPANY", "taxpayer_type": "general",
        }))

        # 1. 默认状态 / 权限
        st = check(client.get("/api/ai/feishu/status", headers=admin))
        assert st["configured"] is False and st["enabled"] is False
        assert st["runtime"]["state"] == "unconfigured"
        assert post_event(client, {"type": "url_verification", "challenge": "x", "token": "bad"}).status_code == 403
        ok("飞书渠道默认未配置；未启用时回调接口拒绝请求")

        check(client.post("/api/users", headers=admin, json={
            "username": "feishu_viewer", "password": "viewer123", "name": "只读用户", "role": "viewer",
        }))
        viewer = {"Authorization": "Bearer " + check(client.post(
            "/api/login", json={"username": "feishu_viewer", "password": "viewer123"}))["token"]}
        assert check(client.get("/api/ai/feishu/status", headers=viewer))["configured"] is False
        assert client.put("/api/ai/feishu/config", headers=viewer, json={"app_id": APP_ID}).status_code == 403
        ok("只读角色可查看渠道状态，但保存配置返回 403")

        # 2. 测试连接
        bad = check(client.post("/api/ai/feishu/test", headers=admin, json={"app_id": APP_ID, "app_secret": "wrong"}))
        assert bad["ok"] is False and "不正确" in bad["message"]
        good = check(client.post("/api/ai/feishu/test", headers=admin, json={"app_id": APP_ID, "app_secret": APP_SECRET}))
        assert good["ok"] is True and good["app_name"] == "AccuCount 测试机器人"
        assert mock.token_calls >= 2
        ok("测试连接：错误凭证返回明确错误，正确凭证验证机器人能力成功")

        # 3. 保存配置校验与状态
        err = check(client.put("/api/ai/feishu/config", headers=admin, json={
            "enabled": True, "mode": "webhook", "app_id": APP_ID, "app_secret": APP_SECRET,
            "verification_token": "", "encrypt_key": "",
        }), 400)
        assert "Verification Token" in err["detail"]
        err = check(client.put("/api/ai/feishu/config", headers=admin, json={
            "enabled": True, "mode": "webhook", "app_id": "cli_other", "app_secret": "",
        }), 400)
        assert "App Secret" in err["detail"]
        saved = check(client.put("/api/ai/feishu/config", headers=admin, json={
            "enabled": True, "mode": "webhook", "app_id": APP_ID, "app_secret": APP_SECRET,
            "verification_token": "vtoken123", "encrypt_key": "", "reply_enabled": True,
            "allowed_senders": [],
        }))
        assert saved["configured"] is True and saved["enabled"] is True and saved["mode"] == "webhook"
        assert saved["runtime"]["state"] == "webhook" and saved["has_secret"] is True
        assert APP_SECRET not in json.dumps(saved) and "feishu" in saved["webhook"]["path"]
        raw = open(feishu_service.config_path(), "r", encoding="utf-8").read()
        assert APP_SECRET in raw  # 服务端配置落盘保存
        # 不传 secret 时沿用已存密钥
        kept = check(client.put("/api/ai/feishu/config", headers=admin, json={
            "enabled": True, "mode": "webhook", "app_id": APP_ID, "app_secret": "",
            "verification_token": "vtoken123", "reply_enabled": True, "allowed_senders": [],
        }))
        assert kept["has_secret"] is True and kept["app_id"] == APP_ID
        assert check(client.post("/api/ai/feishu/test", headers=admin, json={}))["ok"] is True
        ok("配置校验与保存：webhook 至少需要 Token/Encrypt Key；密钥不下发前端；留空可保留已存密钥")

        # 4. 回调校验
        bad_body = event_text("om_bad", "x", token="wrong-token")
        r = post_event(client, bad_body)
        assert r.status_code == 401 and "Token" in r.json()["detail"]
        chal = post_event(client, {"type": "url_verification", "challenge": "chal-123", "token": "vtoken123"})
        assert check(chal) == {"challenge": "chal-123"}
        ok("HTTP 回调：错误 Token 返回 401，URL 验证返回 challenge")

        # 5. 文字消息 → 收件箱 → 发票台账 → 飞书回复
        r = post_event(client, event_text("om_text_1", STRUCTURED_TEXT))
        assert check(r) == {"code": 0, "msg": "ok"}
        intakes = check(client.get("/api/ai/intake", headers=admin))
        assert intakes["total"] == 1
        row = intakes["rows"][0]
        assert row["channel"] == "feishu" and row["channel_label"] == "飞书"
        assert row["external_id"] == "om_text_1" and row["sender"] == "ou_user_1"
        assert row["status"] == "done" and row["created_by"] == "feishu"
        detail = check(client.get(f"/api/ai/intake/{row['id']}", headers=admin))
        assert detail["items"][0]["status"] == "imported" and detail["items"][0]["parsed_data"]["inserted"] == 1
        inv = check(client.get(f"/api/ai/invoices/{detail['items'][0]['invoice_id']}", headers=admin))
        assert inv["invoice_number"] == "26120000000000000099" and inv["source"] == "text"
        assert len(mock.replies) == 1
        rep = mock.replies[0]
        assert rep["message_id"] == "om_text_1" and rep["msg_type"] == "text"
        assert "已收到票据" in rep["text"] and "新增 1 张发票" in rep["text"] and "发票台账" in rep["text"]
        assert rep["uuid"]
        ok("文字消息收票：进入飞书收件箱 → 识别入发票台账 → 回复新增 1 张发票")

        # 6. 幂等去重
        dupe = post_event(client, event_text("om_text_1", STRUCTURED_TEXT))
        assert check(dupe)["msg"] == "duplicate skipped"
        assert check(client.get("/api/ai/intake", headers=admin))["total"] == 1
        assert len(mock.replies) == 1
        ok("同一 message_id 重复推送：幂等跳过，不重复入收件箱/台账/回复")

        # 7. 文件消息（XML）→ 下载附件 → 解析入台账
        post_event(client, event_text(
            "om_file_1", "", msg_type="file",
            content={"file_key": "file_invoice_xml", "file_name": "飞书电子发票.xml"},
        ))
        intakes = check(client.get("/api/ai/intake", headers=admin))
        assert intakes["total"] == 2
        file_row = next(x for x in intakes["rows"] if x["external_id"] == "om_file_1")
        detail = check(client.get(f"/api/ai/intake/{file_row['id']}", headers=admin))
        it = detail["items"][0]
        assert it["filename"] == "飞书电子发票.xml" and it["status"] == "imported" and it["parser"] == "xml"
        inv2 = check(client.get(f"/api/ai/invoices/{it['invoice_id']}", headers=admin))
        assert inv2["invoice_number"] == "26120000000000000003" and inv2["seller_name"] == "武汉办公设备有限公司"
        assert inv2["attachments"] and inv2["attachments"][0]["filename"] == "飞书电子发票.xml"
        assert any(d["key"] == "file_invoice_xml" and d["type"] == "file" for d in mock.downloads)
        assert "已收到票据" in mock.replies[-1]["text"] and "新增 1 张发票" in mock.replies[-1]["text"]
        ok("XML 文件消息：通过 OpenAPI 下载附件、归档并解析入发票台账")

        # 8. 图片消息 → 归档待 OCR
        post_event(client, event_text("om_img_1", "", msg_type="image", content={"image_key": "img_1"}))
        intakes = check(client.get("/api/ai/intake", headers=admin))
        assert intakes["total"] == 3
        img_row = next(x for x in intakes["rows"] if x["external_id"] == "om_img_1")
        img_detail = check(client.get(f"/api/ai/intake/{img_row['id']}", headers=admin))
        img_item = img_detail["items"][0]
        assert img_item["filename"] == "feishu_image_om_img_1.png"
        assert img_item["status"] == "needs_review"
        assert any(d["key"] == "img_1" and d["type"] == "image" for d in mock.downloads)
        assert "需补充要素或等待 OCR" in mock.replies[-1]["text"]
        ok("图片消息：按 image_key 下载归档为待 OCR，并回复提示")

        # 9. 富文本 post（文字 + 图片）
        post_content = {
            "title": "差旅报销",
            "content": [
                [{"tag": "text", "text": STRUCTURED_TEXT}],
                [{"tag": "img", "image_key": "img_2"}],
            ],
        }
        post_event(client, event_text("om_post_1", "", msg_type="post", content=post_content))
        intakes = check(client.get("/api/ai/intake", headers=admin))
        assert intakes["total"] == 4
        post_row = next(x for x in intakes["rows"] if x["external_id"] == "om_post_1")
        post_detail = check(client.get(f"/api/ai/intake/{post_row['id']}", headers=admin))
        assert post_detail["item_count"] == 2
        kinds = sorted(x["kind"] for x in post_detail["items"])
        assert kinds == ["file", "text"]
        assert any(x["filename"] == "feishu_image_img_2.png" for x in post_detail["items"])
        assert "需补充要素" in mock.replies[-1]["text"] and "已跳过重复入账" in mock.replies[-1]["text"]
        ok("富文本 post 消息：拆出文字与图片，文字入台账、图片归档待 OCR")

        # 10. 不支持类型 / 不支持文件格式
        post_event(client, event_text("om_media_1", "", msg_type="media", content={"file_key": "x"}))
        assert check(client.get("/api/ai/intake", headers=admin))["total"] == 4
        assert "暂不支持该类型消息" in mock.replies[-1]["text"]
        post_event(client, event_text(
            "om_zip_1", "", msg_type="file",
            content={"file_key": "file_zip", "file_name": "资料打包.zip"},
        ))
        assert check(client.get("/api/ai/intake", headers=admin))["total"] == 4
        assert "暂不支持文件" in mock.replies[-1]["text"] and ".zip" in mock.replies[-1]["text"]
        ok("不支持的消息类型/附件格式：友好回复原因，不入收件箱")

        # 11. 发送人白名单
        saved = check(client.put("/api/ai/feishu/config", headers=admin, json={
            "enabled": True, "mode": "webhook", "app_id": APP_ID, "app_secret": "",
            "verification_token": "", "encrypt_key": "", "reply_enabled": True,
            "allowed_senders": ["ou_allowed"],
        }))
        assert saved["allowed_senders"] == ["ou_allowed"]
        assert saved["webhook"]["has_verification_token"] is True  # 留空保留已存 Token
        before_intakes = len(check(client.get("/api/ai/intake", headers=admin))["rows"])
        before_replies = len(mock.replies)
        post_event(client, event_text("om_denied_1", STRUCTURED_TEXT, open_id="ou_intruder"))
        assert check(client.get("/api/ai/intake", headers=admin))["total"] == before_intakes
        assert len(mock.replies) == before_replies + 1
        assert "白名单" in mock.replies[-1]["text"] and "ou_intruder" in mock.replies[-1]["text"]
        post_event(client, event_text("om_allowed_1", STRUCTURED_TEXT + "\n备注：白名单测试", open_id="ou_allowed"))
        assert check(client.get("/api/ai/intake", headers=admin))["total"] == before_intakes + 1
        ok("发送人白名单：非白名单拒绝并回复 open_id；白名单发送人正常收票")

        # 12. 关闭自动回复
        check(client.put("/api/ai/feishu/config", headers=admin, json={
            "enabled": True, "mode": "webhook", "app_id": APP_ID, "app_secret": "",
            "verification_token": "vtoken123", "reply_enabled": False, "allowed_senders": [],
        }))
        before_replies = len(mock.replies)
        post_event(client, event_text("om_noreply_1", STRUCTURED_TEXT + "\n备注：不回复测试"))
        assert len(mock.replies) == before_replies
        ok("关闭自动回复后：仍正常收票入收件箱，但不再调用飞书回复接口")

        # 13. Encrypt Key 加密回调 + 签名校验
        check(client.put("/api/ai/feishu/config", headers=admin, json={
            "enabled": True, "mode": "webhook", "app_id": APP_ID, "app_secret": "",
            "verification_token": "vtoken123", "encrypt_key": "enc-key-123",
            "reply_enabled": True, "allowed_senders": [],
        }))
        key = hashlib.sha256(b"enc-key-123").digest()
        iv = b"1234567890abcdef"
        plain = json.dumps({"type": "url_verification", "challenge": "enc-ok"}, ensure_ascii=False).encode("utf-8")
        cipher = AES.new(key, AES.MODE_CBC, iv).encrypt(pad(plain, 16))
        raw = json.dumps({"encrypt": base64.b64encode(iv + cipher).decode()}).encode("utf-8")
        ts, nonce = "1766200000", "nonceabc"
        sig = hashlib.sha256((ts + nonce + "enc-key-123" + raw.decode("utf-8")).encode("utf-8")).hexdigest()
        r = client.post("/api/channels/feishu/events", content=raw, headers={
            "Content-Type": "application/json",
            "X-Lark-Request-Timestamp": ts, "X-Lark-Request-Nonce": nonce, "X-Lark-Signature": sig,
        })
        assert check(r) == {"challenge": "enc-ok"}
        bad_sig = client.post("/api/channels/feishu/events", content=raw, headers={
            "Content-Type": "application/json",
            "X-Lark-Request-Timestamp": ts, "X-Lark-Request-Nonce": nonce, "X-Lark-Signature": "bad-signature",
        })
        assert bad_sig.status_code == 401
        ok("Encrypt Key 加密回调：签名正确可解密 challenge，签名错误返回 401")

        # 14. 长连接事件 payload 构造
        from app import feishu_worker

        class _Obj:
            def __init__(self, **kw):
                self.__dict__.update(kw)

        sdk_event = _Obj(event=_Obj(
            message=_Obj(message_id="om_lc_1", chat_id="oc_1", chat_type="p2p", message_type="text",
                         content=json.dumps({"text": "hello"}), create_time="1"),
            sender=_Obj(sender_type="user", sender_id=_Obj(open_id="ou_lc")),
        ))
        p = feishu_worker._payload_from_sdk(sdk_event)
        assert p["message_id"] == "om_lc_1" and p["sender_open_id"] == "ou_lc" and p["message_type"] == "text"
        ok("长连接 SDK 事件模型转换为统一消息 payload")

    print(f"\n全部通过：{PASSED} 项检查")
finally:
    mock.shutdown()
    mock.server_close()