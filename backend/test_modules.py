"""功能模块开关底座端到端测试。

覆盖：默认值、接口权限、核心模块锁定、依赖约束与自动启用、API 403 拦截、
历史数据保留、审计日志、飞书长连接联动、跨应用实例持久化。
所有写入使用独立临时 ACCUCOUNT_DATA，不触碰真实账套。
"""
import os
import tempfile

os.environ["ACCUCOUNT_DATA"] = tempfile.mkdtemp(prefix="accucount-modules-")
os.environ["ACCUCOUNT_FEISHU_DISABLE_WORKER"] = "1"
os.environ.pop("ACCUCOUNT_DB_URL", None)
os.environ.pop("CNERP_DB_URL", None)
os.environ.pop("CNERP_DATA", None)

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import func, select  # noqa: E402

from app import feishu_service  # noqa: E402
from app import modules as module_service  # noqa: E402
from app.db import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402
from app.models import Asset, AuditLog  # noqa: E402
from app.models_inventory import Item  # noqa: E402
from app.models_modules import FeatureSetting  # noqa: E402

ALL_CODES = ["core", "inventory", "trade", "manufacturing", "assets", "ai_tax", "ai_tax.feishu"]

PASSED = 0


def ok(msg):
    global PASSED
    PASSED += 1
    print(f"  ✓ {msg}")


def chk(resp, code=200):
    assert resp.status_code == code, f"期望 HTTP {code}，实际 {resp.status_code}：{resp.text}"
    return resp.json() if resp.content else None


def login(client, username, password):
    return {"Authorization": "Bearer " + chk(client.post(
        "/api/login", json={"username": username, "password": password}))["token"]}


def count(model):
    with SessionLocal() as db:
        return int(db.scalar(select(func.count()).select_from(model)) or 0)


def feature_row(code):
    with SessionLocal() as db:
        return db.scalar(select(FeatureSetting).where(FeatureSetting.module_code == code))


def module_audits(target=None):
    with SessionLocal() as db:
        stmt = select(AuditLog).where(AuditLog.action.like("module.%"))
        if target:
            stmt = stmt.where(AuditLog.target == target)
        return db.scalars(stmt.order_by(AuditLog.id)).all()


# 路径匹配边界（最长前缀优先，不能误伤同名前缀）
assert module_service.module_for_path("/api/ai/feishu/status") == "ai_tax.feishu"
assert module_service.module_for_path("/api/channels/feishu/events") == "ai_tax.feishu"
assert module_service.module_for_path("/api/ai/meta") == "ai_tax"
assert module_service.module_for_path("/api/assets/meta") == "assets"
assert module_service.module_for_path("/api/assetsfoo") is None
assert module_service.module_for_path("/api/modules/core") is None
ok("路径归属规则最长前缀优先，不误伤核心接口")

ASSET_BODY = {
    "name": "开关测试资产", "category": "电子设备", "original_value": 1000,
    "in_service_date": "2026-01-05",
}

calls = []
orig_stop = feishu_service.manager.stop
orig_restart = feishu_service.manager.restart

with TestClient(app) as client:
    admin = login(client, "admin", "admin123")

    # 1. 默认全部启用，行为与升级前一致
    meta = chk(client.get("/api/meta", headers=admin))
    assert meta["modules"] == ALL_CODES, meta["modules"]
    st = chk(client.get("/api/modules", headers=admin))
    assert st["enabled_codes"] == ALL_CODES
    assert [m["code"] for m in st["modules"]] == ALL_CODES
    by_code = {m["code"]: m for m in st["modules"]}
    assert by_code["core"]["locked"] is True and by_code["core"]["kind"] == "core"
    assert by_code["core"]["enabled"] is True
    assert by_code["trade"]["requires"] == ["inventory"]
    assert by_code["manufacturing"]["requires"] == ["inventory"]
    assert by_code["ai_tax.feishu"]["requires"] == ["ai_tax"]
    assert by_code["ai_tax.feishu"]["kind"] == "submodule"
    assert count(FeatureSetting) == 0
    ok("默认全部启用，模块目录/依赖/核心锁定元数据正确")

    assert client.get("/api/modules").status_code == 401
    chk(client.post("/api/users", headers=admin, json={
        "username": "module_acct", "password": "AcctPass123", "role": "accountant", "enabled": True,
    }))
    chk(client.post("/api/users", headers=admin, json={
        "username": "module_view", "password": "ViewPass123", "role": "viewer", "enabled": True,
    }))
    acct = login(client, "module_acct", "AcctPass123")
    viewer = login(client, "module_view", "ViewPass123")
    assert chk(client.get("/api/modules", headers=acct))["enabled_codes"] == ALL_CODES
    assert chk(client.get("/api/modules", headers=viewer))["enabled_codes"] == ALL_CODES
    r = chk(client.put("/api/modules/assets", headers=acct, json={"enabled": False}), 403)
    assert "无此权限" in r["detail"]
    chk(client.put("/api/modules/assets", headers=viewer, json={"enabled": False}), 403)
    assert "assets" in chk(client.get("/api/meta", headers=admin))["modules"]
    assert feature_row("assets") is None
    ok("未登录 401；会计/只读可查看目录但不能修改，拒绝路径无持久化副作用")

    # 2. 业务数据与资产模块：停用隐藏 + API 403 + 历史数据保留
    chk(client.post("/api/inventory/items", headers=admin, json={
        "code": "MOD-ITEM-1", "name": "开关测试存货", "category": "goods", "uom": "个",
    }))
    chk(client.post("/api/assets", headers=admin, json={**ASSET_BODY, "code": "FA-MOD-1"}))
    assert count(Asset) == 1 and count(Item) == 1

    r = chk(client.put("/api/modules/core", headers=admin, json={"enabled": False}), 400)
    assert "必选" in r["detail"]
    assert feature_row("core") is None
    ok("基础记账为必选模块，停用请求被拒绝且不落库")

    r = chk(client.put("/api/modules/assets", headers=admin, json={"enabled": False}))
    assert r["module"]["enabled"] is False and r["changed"] is True
    assert r["changed_codes"] == ["assets"] and r["auto_enabled"] == []
    assert "assets" not in r["enabled_codes"]
    assert "assets" not in chk(client.get("/api/meta", headers=admin))["modules"]
    for headers in (admin, acct, viewer):
        g = chk(client.get("/api/assets", headers=headers), 403)
        assert "固定资产" in g["detail"] and "功能模块" in g["detail"]
    p = chk(client.post("/api/assets", headers=admin, json={**ASSET_BODY, "code": "FA-MOD-2"}), 403)
    assert "固定资产" in p["detail"]
    assert count(Asset) == 1 and feature_row("assets").enabled is False
    assert chk(client.get("/api/accounts", headers=admin)) is not None
    audits = module_audits("assets")
    assert len(audits) == 1 and audits[0].action == "module.disable" and audits[0].user == "admin"
    assert "已停用" in audits[0].detail
    # 幂等：重复停用不产生新记录/审计
    r = chk(client.put("/api/modules/assets", headers=admin, json={"enabled": False}))
    assert r["changed"] is False and r["changed_codes"] == [] and r["auto_enabled"] == []
    assert len(module_audits("assets")) == 1
    ok("停用固定资产后菜单数据与所有角色 API 均 403，写请求被拦且数据未删除，审计与幂等正确")

    r = chk(client.put("/api/modules/assets", headers=admin, json={"enabled": True}))
    assert r["module"]["enabled"] is True and r["changed_codes"] == ["assets"]
    assets = chk(client.get("/api/assets", headers=admin))
    assert len(assets) == 1 and assets[0]["code"] == "FA-MOD-1"
    assert [a.action for a in module_audits("assets")] == ["module.disable", "module.enable"]
    ok("重新启用后原有固定资产立即可见，启停均有审计记录")

    # 3. 依赖：停父被拒；停子后可停父；启用子自动启用依赖
    r = chk(client.put("/api/modules/inventory", headers=admin, json={"enabled": False}), 400)
    assert "采购与销售" in r["detail"] and "生产管理" in r["detail"]
    assert "inventory" in chk(client.get("/api/meta", headers=admin))["modules"]
    assert feature_row("inventory") is None
    ok("库存被采购销售/生产依赖时不能直接停用，错误提示列出依赖方")

    chk(client.put("/api/modules/manufacturing", headers=admin, json={"enabled": False}))
    chk(client.put("/api/modules/trade", headers=admin, json={"enabled": False}))
    r = chk(client.put("/api/modules/inventory", headers=admin, json={"enabled": False}))
    assert r["module"]["enabled"] is False
    enabled = chk(client.get("/api/meta", headers=admin))["modules"]
    assert "inventory" not in enabled and "trade" not in enabled and "manufacturing" not in enabled
    for path in ("/api/inventory/meta", "/api/inventory/items", "/api/trade/meta", "/api/manufacturing/meta"):
        g = chk(client.get(path, headers=admin), 403)
        assert "模块已停用" in g["detail"]
    assert count(Item) == 1
    ok("依次停用生产/购销后可停用库存；库存/购销/制造 API 403，存货历史数据保留")

    r = chk(client.put("/api/modules/trade", headers=admin, json={"enabled": True}))
    assert r["auto_enabled"] == ["inventory"] and set(r["changed_codes"]) == {"inventory", "trade"}
    assert r["module"]["enabled"] is True
    enabled = chk(client.get("/api/meta", headers=admin))["modules"]
    assert "inventory" in enabled and "trade" in enabled and "manufacturing" not in enabled
    assert chk(client.get("/api/trade/meta", headers=admin)) is not None
    rows = chk(client.get("/api/inventory/items", headers=admin))["rows"]
    assert len(rows) == 1 and rows[0]["code"] == "MOD-ITEM-1"
    chk(client.get("/api/manufacturing/meta", headers=admin), 403)
    inv_audits = module_audits("inventory")
    assert any("自动启用" in a.detail and "采购与销售" in a.detail for a in inv_audits)
    r = chk(client.put("/api/modules/manufacturing", headers=admin, json={"enabled": True}))
    assert r["auto_enabled"] == [] and r["module"]["enabled"] is True
    ok("启用购销自动启用库存依赖并记录审计；原存货档案恢复可见，未启用的生产仍 403")

    # 4. AI 财税与飞书子功能：联动长连接进程
    feishu_service.manager.stop = lambda: (calls.append("stop"), orig_stop())[1]
    feishu_service.manager.restart = lambda: (calls.append("restart"), orig_restart())[1]

    r = chk(client.put("/api/modules/ai_tax", headers=admin, json={"enabled": False}), 400)
    assert "飞书收票" in r["detail"]
    assert "ai_tax" in chk(client.get("/api/meta", headers=admin))["modules"]
    ok("AI 财税被飞书收票依赖时不能直接停用")

    r = chk(client.put("/api/modules/ai_tax.feishu", headers=admin, json={"enabled": False}))
    assert r["module"]["enabled"] is False and calls == ["stop"]
    g = chk(client.get("/api/ai/feishu/status", headers=admin), 403)
    assert "飞书收票" in g["detail"]
    ev = chk(client.post("/api/channels/feishu/events", json={"type": "url_verification", "challenge": "x"}), 403)
    assert "飞书收票模块未启用" in ev["detail"]
    assert chk(client.get("/api/ai/meta", headers=admin)) is not None
    ok("停用飞书收票会停止长连接子进程、拦截渠道状态/配置 API 与公开事件回调，AI 其他功能不受影响")

    r = chk(client.put("/api/modules/ai_tax", headers=admin, json={"enabled": False}))
    assert r["module"]["enabled"] is False
    g = chk(client.get("/api/ai/meta", headers=admin), 403)
    assert "AI 财税" in g["detail"]
    chk(client.get("/api/ai/intake", headers=admin), 403)
    assert chk(client.get("/api/accounts", headers=admin)) is not None
    ok("停用 AI 财税后全部 AI API 403，记账核心不受影响")

    r = chk(client.put("/api/modules/ai_tax", headers=admin, json={"enabled": True}))
    assert r["module"]["enabled"] is True and "ai_tax.feishu" not in r["enabled_codes"]
    assert chk(client.get("/api/ai/meta", headers=admin)) is not None
    chk(client.get("/api/ai/feishu/status", headers=admin), 403)
    assert chk(client.post("/api/channels/feishu/events", json={}), 403)["detail"] == "飞书收票模块未启用"
    ok("重新启用 AI 财税不会自动恢复已单独停用的飞书子功能")

    r = chk(client.put("/api/modules/ai_tax.feishu", headers=admin, json={"enabled": True}))
    assert r["module"]["enabled"] is True and calls == ["stop", "restart"]
    assert chk(client.get("/api/ai/feishu/status", headers=admin))["configured"] is False
    assert chk(client.post("/api/channels/feishu/events", json={}), 403)["detail"] == "飞书渠道未启用"
    ok("重新启用飞书收票会校验模块并重启长连接管理器，事件入口恢复为渠道自身校验")

    # 最后再次停用飞书收票，用于验证跨应用实例的持久化
    r = chk(client.put("/api/modules/ai_tax.feishu", headers=admin, json={"enabled": False}))
    assert r["module"]["enabled"] is False and calls == ["stop", "restart", "stop"]

    feishu_service.manager.stop = orig_stop
    feishu_service.manager.restart = orig_restart

    enabled_before_restart = chk(client.get("/api/meta", headers=admin))["modules"]
    assert enabled_before_restart == [c for c in ALL_CODES if c != "ai_tax.feishu"]
    assert len(module_audits()) >= 7

# 5. 新应用实例（模拟服务重启）仍读取同一持久化状态
with TestClient(app) as client2:
    admin2 = login(client2, "admin", "admin123")
    meta2 = chk(client2.get("/api/meta", headers=admin2))
    assert meta2["modules"] == enabled_before_restart
    st2 = chk(client2.get("/api/modules", headers=admin2))
    m2 = {m["code"]: m for m in st2["modules"]}
    assert m2["ai_tax.feishu"]["enabled"] is False
    assert m2["ai_tax.feishu"]["updated_by"] == "admin" and m2["ai_tax.feishu"]["updated_at"]
    assert all(m2[c]["enabled"] for c in ALL_CODES if c != "ai_tax.feishu")
    chk(client2.get("/api/ai/feishu/status", headers=admin2), 403)
    rows = chk(client2.get("/api/inventory/items", headers=admin2))["rows"]
    assert len(rows) == 1 and rows[0]["code"] == "MOD-ITEM-1"
    assert feature_row("ai_tax.feishu").enabled is False
    ok("重启新应用实例后模块开关、审计与业务数据保持一致")

print(f"\n全部通过：{PASSED} 项检查", flush=True)