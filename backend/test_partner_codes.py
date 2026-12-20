"""往来单位编码唯一性回归测试：创建、编辑、忽略大小写/空格、自动生成、数据库唯一索引。"""
import os
import tempfile

os.environ["ACCUCOUNT_DATA"] = tempfile.mkdtemp(prefix="accucount-partner-")
os.environ.pop("ACCUCOUNT_DB_URL", None)
os.environ.pop("CNERP_DB_URL", None)
os.environ.pop("CNERP_DATA", None)

from fastapi.testclient import TestClient
from sqlalchemy import create_engine

from app.db import engine
from app.main import app
from app.migrate import _ensure_partner_code_unique_index

PASSED = 0


def ok(msg):
    global PASSED
    PASSED += 1
    print(f"  ✓ {msg}")


def check(resp, code=200):
    assert resp.status_code == code, f"期望 HTTP {code}，实际 {resp.status_code}：{resp.text}"
    return resp.json()


def err(resp, *keywords):
    assert resp.status_code == 400, f"期望 HTTP 400，实际 {resp.status_code}：{resp.text}"
    detail = resp.json().get("detail", "")
    for kw in keywords:
        assert kw in detail, f"错误提示应包含「{kw}」，实际：{detail}"
    return detail


def payload(ptype, code, name, **extra):
    return {"ptype": ptype, "code": code, "name": name, "tax_rate": 1300, **extra}


with TestClient(app) as client:
    admin = {"Authorization": "Bearer " + check(client.post(
        "/api/login", json={"username": "admin", "password": "admin123"}))["token"]}

    a = check(client.post("/api/partners", headers=admin,
                          json=payload("customer", "Z999", "编码测试客户A")))
    assert a["code"] == "Z999"
    ok("创建客户 Z999 成功")

    # 1. 同类型重复编码应被拒绝
    err(client.post("/api/partners", headers=admin,
                    json=payload("customer", "Z999", "重复编码客户")), "往来单位编码", "已存在", "编码测试客户A")
    ok("同类型重复编码被拒绝并指出占用单位")

    # 2. 跨类型同样全局唯一
    err(client.post("/api/partners", headers=admin,
                    json=payload("supplier", "Z999", "供应商也用Z999")), "往来单位编码", "已存在")
    ok("客户与供应商之间编码也保持全局唯一")

    # 3. 忽略大小写与首尾空格
    err(client.post("/api/partners", headers=admin,
                    json=payload("customer", "z999", "小写编码客户")), "往来单位编码", "已存在")
    err(client.post("/api/partners", headers=admin,
                    json=payload("customer", "  Z999  ", "带空格编码客户")), "往来单位编码", "已存在")
    b = check(client.post("/api/partners", headers=admin,
                          json=payload("customer", "  Z998  ", "编码测试客户B")))
    assert b["code"] == "Z998", f"编码应去除首尾空格，实际：{b['code']!r}"
    ok("编码比较忽略大小写与首尾空格，保存时自动去空格")

    # 4. 留空编码自动生成且不冲突
    g1 = check(client.post("/api/partners", headers=admin, json=payload("customer", "", "自动编码客户1")))
    g2 = check(client.post("/api/partners", headers=admin, json=payload("customer", "", "自动编码客户2")))
    assert g1["code"] and g2["code"] and g1["code"] != g2["code"], (g1, g2)
    assert g1["code"].startswith("CU") and g2["code"].startswith("CU"), (g1["code"], g2["code"])
    ok(f"留空编码自动生成且不冲突：{g1['code']} / {g2['code']}")

    # 5. 编辑改为他方编码应被拒绝，数据库保持原值
    err(client.put(f"/api/partners/{b['id']}", headers=admin,
                   json=payload("customer", "Z999", "编码测试客户B")), "往来单位编码", "已存在")
    err(client.put(f"/api/partners/{b['id']}", headers=admin,
                   json=payload("customer", "z999", "编码测试客户B")), "往来单位编码", "已存在")
    rows = check(client.get("/api/partners", headers=admin))
    assert next(x for x in rows if x["id"] == b["id"])["code"] == "Z998"
    ok("编辑改为已占用编码被拒绝，原编码保持不变")

    # 6. 编辑保留自身编码应允许
    a2 = check(client.put(f"/api/partners/{a['id']}", headers=admin,
                          json=payload("customer", "Z999", "编码测试客户A改名", phone="13800000000")))
    assert a2["code"] == "Z999" and a2["name"] == "编码测试客户A改名"
    ok("编辑保留自身编码正常保存")

    # 7. 同类型重名校验（编辑路径也生效）
    err(client.put(f"/api/partners/{b['id']}", headers=admin,
                   json=payload("customer", "Z998", "编码测试客户A改名")), "已存在")
    ok("编辑改名撞同类型名称被拒绝")

    # 8. 数据库唯一索引已建立（阻止绕过接口的并发/直写重复）
    with engine.connect() as conn:
        indexes = [r[1] for r in conn.exec_driver_sql("PRAGMA index_list('partner')").fetchall()]
    assert "uq_partner_code_ci" in indexes, indexes
    ok("伙伴表已建立大小写不敏感的唯一索引 uq_partner_code_ci")

# 9. 历史库若已有重复编码，迁移应跳过建索引而不阻断启动；清理重复后再补建索引
mem = create_engine("sqlite://")
with mem.begin() as conn:
    conn.exec_driver_sql("CREATE TABLE partner (id INTEGER PRIMARY KEY, code TEXT)")
    conn.exec_driver_sql("INSERT INTO partner (id, code) VALUES (1, 'Z999'), (2, ' z999 ')")
    assert _ensure_partner_code_unique_index(conn) is False
    idx = [r[1] for r in conn.exec_driver_sql("PRAGMA index_list('partner')").fetchall()]
    assert "uq_partner_code_ci" not in idx
with mem.begin() as conn:
    conn.exec_driver_sql("DELETE FROM partner WHERE id = 2")
    assert _ensure_partner_code_unique_index(conn) is True
    idx = [r[1] for r in conn.exec_driver_sql("PRAGMA index_list('partner')").fetchall()]
    assert "uq_partner_code_ci" in idx
ok("历史重复编码时迁移跳过建索引不阻断启动，清理后可补建")

print(f"\n全部通过：{PASSED} 项检查")