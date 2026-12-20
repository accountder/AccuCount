"""UI 性质（property）检查与页面事件采集。

每一条都是“绝不能发生”的底线规矩，违反时返回结构化 violation，
供后续自动最小化复现使用。
"""
from __future__ import annotations

import re
import time
from typing import Any
from urllib.parse import urlparse

INIT_SCRIPT = r"""
(() => {
  if (window.__uiMonkeyHooks) return;
  window.__uiMonkeyHooks = true;
  const M = { unhandled: [], toastEvents: [] };
  window.__uiMonkey = M;
  window.addEventListener('unhandledrejection', (e) => {
    const r = e.reason;
    M.unhandled.push(String((r && r.message) || r || 'unhandled rejection').slice(0, 400));
  });
  const seen = new WeakSet();
  const classifyToast = (el) => {
    if (el.querySelector('.anticon-check-circle, .ant-message-success')) return 'success';
    if (el.querySelector('.anticon-close-circle, .anticon-close-circle-filled, .ant-message-error')) return 'error';
    if (el.querySelector('.anticon-exclamation-circle, .ant-message-warning')) return 'warning';
    if (el.querySelector('.anticon-info-circle, .ant-message-info')) return 'info';
    return 'info';
  };
  const recordToast = (el) => {
    if (!el || seen.has(el) || !el.classList || !el.classList.contains('ant-message-notice')) return;
    seen.add(el);
    const text = String(el.innerText || '').replace(/\s+/g, ' ').trim().slice(0, 180);
    M.toastEvents.push({ kind: classifyToast(el), text });
  };
  const scan = (root) => {
    if (!root || root.nodeType !== 1) return;
    if (root.classList && root.classList.contains('ant-message-notice')) recordToast(root);
    if (root.querySelectorAll) root.querySelectorAll('.ant-message-notice').forEach(recordToast);
  };
  const start = () => {
    if (!document.body || M._obs) return;
    scan(document.body);
    M._obs = new MutationObserver((muts) => {
      for (const m of muts) {
        for (const n of m.addedNodes || []) scan(n);
      }
    });
    M._obs.observe(document.body, { childList: true, subtree: true });
  };
  if (document.body) start(); else document.addEventListener('DOMContentLoaded', start);
})();
"""

CRITICAL_CONSOLE = re.compile(
    r"Uncaught|TypeError|ReferenceError|RangeError|SyntaxError|Cannot read|is not a function|"
    r"Maximum update depth|Minified React error|The above error occurred in|Cannot update a component|"
    r"Rendered (more|fewer) hooks|Invalid hook call",
    re.I,
)

CREATE_PATH_RE = re.compile(
    r"^/api/(?:vouchers(?:/\d+/copy)?|partners|accounts|assets(?:/\d+/capitalize)?|"
    r"trade/(?:orders|entries|invoices|payments|returns|red-invoices)|"
    r"inventory/(?:items|warehouses|entries)|manufacturing/(?:boms|orders)|"
    r"ai/(?:invoices|rules|intake(?:/text)?|import/commit|drafts/generate))$"
)

INSPECT_JS = r"""
() => {
  const vw = window.innerWidth, vh = window.innerHeight;
  const vis = (el) => {
    if (!el) return false;
    const r = el.getBoundingClientRect();
    if (r.width < 4 || r.height < 4) return false;
    if (r.bottom < 0 || r.right < 0 || r.top > vh || r.left > vw) return false;
    const s = getComputedStyle(el);
    if (s.display === 'none' || s.visibility === 'hidden') return false;
    if (Number(s.opacity || 1) < 0.05) return false;
    return true;
  };
  const clean = (s, n = 160) => String(s || '').replace(/\s+/g, ' ').trim().slice(0, n);
  const visibleWraps = [...document.querySelectorAll('.ant-modal-wrap')].filter((w) => {
    const s = getComputedStyle(w);
    if (s.display === 'none' || s.visibility === 'hidden') return false;
    return vis(w.querySelector('.ant-modal'));
  });
  const modals = visibleWraps.map((w) => {
    const m = w.querySelector('.ant-modal');
    const t = m.querySelector('.ant-modal-title, .ant-modal-confirm-title');
    return { title: clean(t ? t.textContent : '', 120), text: clean(m.innerText, 240) };
  });
  const drawers = [...document.querySelectorAll('.ant-drawer.ant-drawer-open')].filter((d) => {
    const c = d.querySelector('.ant-drawer-content');
    const wrap = d.querySelector('.ant-drawer-content-wrapper');
    return vis(c) || vis(wrap);
  }).map((d) => {
    const t = d.querySelector('.ant-drawer-title');
    return { title: clean(t ? t.textContent : '', 120), text: clean(d.innerText, 240) };
  });
  const popconfirms = [...document.querySelectorAll('.ant-popover.ant-popconfirm')].filter(vis).map((p) => {
    const t = p.querySelector('.ant-popconfirm-title, .ant-modal-confirm-title');
    return { title: clean(t ? t.textContent : '', 120), text: clean(p.innerText, 240) };
  });
  const alerts = [...document.querySelectorAll('.ant-alert')].filter(vis).map((a) => clean(a.innerText, 240));
  const results = [...document.querySelectorAll('.ant-result')].filter(vis).map((r) => clean(r.innerText, 240));
  const toasts = [...document.querySelectorAll('.ant-message-notice')].filter(vis).map((t) => clean(t.innerText, 160));
  const root = document.getElementById('root');
  const rootText = clean(root ? root.innerText : '', 100000);
  const bodyText = clean(document.body ? document.body.innerText : '', 100000);
  const login = !!document.querySelector('.login-card');
  const viteErr = !!document.querySelector('vite-error-overlay, #webpack-dev-server-client-overlay');
  return {
    url: location.href,
    path: location.pathname + location.search,
    title: document.title,
    rootExists: !!root,
    rootTextLen: rootText.length,
    rootTextHead: rootText.slice(0, 200),
    bodyTextLen: bodyText.length,
    login,
    viteError: viteErr,
    modals, drawers, popconfirms, alerts, results, toasts,
    h1: clean(document.querySelector('h1.page-title')?.textContent || '', 80),
  };
}
"""


def _dups(items: list[dict], key: str = "title") -> list[str]:
    seen: dict[str, int] = {}
    for it in items:
        k = (it.get(key) or "").strip()
        if not k:
            continue
        seen[k] = seen.get(k, 0) + 1
    return [k for k, n in seen.items() if n > 1]


class BrowserSession:
    """封装一个已登录的页面及所有监视器。"""

    def __init__(self, context, page, base_url: str):
        self.context = context
        self.page = page
        self.base_url = base_url.rstrip("/")
        self.page_errors: list[str] = []
        self.console_errors: list[str] = []
        self.http_5xx: list[dict] = []
        self.mutations: list[dict] = []
        self.dialogs: list[str] = []
        self._wired = False

    def wire(self) -> None:
        if self._wired:
            return
        self._wired = True
        self.context.add_init_script(INIT_SCRIPT)
        self.page.on("pageerror", lambda e: self.page_errors.append(str(e)[:500]))
        self.page.on("console", self._on_console)
        self.page.on("response", self._on_response)
        self.page.on("dialog", self._on_dialog)

    def _on_console(self, msg) -> None:
        try:
            if msg.type == "error":
                txt = msg.text
                if "Download the React DevTools" in txt:
                    return
                self.console_errors.append(txt[:500])
        except Exception:  # noqa: BLE001
            pass

    def _on_response(self, resp) -> None:
        try:
            req = resp.request
            if resp.status >= 500:
                self.http_5xx.append({
                    "method": req.method,
                    "url": resp.url,
                    "status": resp.status,
                    "resource_type": req.resource_type,
                })
            if req.method in ("POST", "PUT", "PATCH", "DELETE") and 200 <= resp.status < 300:
                try:
                    body = req.post_data or ""
                except Exception:  # noqa: BLE001
                    body = ""
                path = urlparse(resp.url).path
                if CREATE_PATH_RE.match(path):
                    self.mutations.append({
                        "method": req.method, "url": resp.url, "path": path,
                        "status": resp.status, "body": body[:1500],
                    })
        except Exception:  # noqa: BLE001
            pass

    def _on_dialog(self, dialog) -> None:
        try:
            self.dialogs.append(f"{dialog.type}: {dialog.message[:200]}")
            dialog.dismiss()
        except Exception:  # noqa: BLE001
            pass

    def drain_events(self) -> dict[str, Any]:
        unhandled: list[str] = []
        toast_added: list[dict] = []
        try:
            jsres = self.page.evaluate(
                "() => { const m = window.__uiMonkey; if (!m) return {u: [], t: []}; "
                "const u = m.unhandled.slice(); m.unhandled.length = 0; "
                "const t = (m.toastEvents || []).slice(); m.toastEvents = []; "
                "return {u, t}; }"
            ) or {}
            unhandled = jsres.get("u") or []
            toast_added = jsres.get("t") or []
        except Exception:  # noqa: BLE001
            pass
        out = {
            "page_errors": self.page_errors[:],
            "console_errors": self.console_errors[:],
            "http_5xx": self.http_5xx[:],
            "mutations": self.mutations[:],
            "unhandled": list(unhandled),
            "dialogs": self.dialogs[:],
            "toasts_added": toast_added,
        }
        self.page_errors.clear()
        self.console_errors.clear()
        self.http_5xx.clear()
        self.mutations.clear()
        self.dialogs.clear()
        return out

    def inspect(self, retries: int = 3) -> dict[str, Any] | None:
        for i in range(retries):
            try:
                return self.page.evaluate(INSPECT_JS)
            except Exception:  # noqa: BLE001
                time.sleep(0.12 * (i + 1))
        return None

    def check_properties(self, events: dict[str, Any] | None = None) -> tuple[list[dict], dict | None, dict]:
        """返回 (violations, dom_snapshot, raw_events)。"""
        if events is None:
            events = self.drain_events()
            # 事件和快照原子性足够好：若页面在 evaluate 期间跳转，再取一次事件
        snap = self.inspect()
        if snap is None:
            return ([{
                "id": "page_unresponsive",
                "detail": "页面 DOM 无法读取（可能崩溃/卡死/上下文丢失）",
            }], None, events)

        url = str(snap.get("url") or "")
        # 浏览器后退到 about:blank 或离开应用域名不是应用 bug（例如从首页再后退）
        if url and not (url == self.base_url or url.startswith(self.base_url + "/") or url.startswith(self.base_url + "?")):
            return [], snap, events

        violations: list[dict] = []
        if (not snap["rootExists"]) or snap["rootTextLen"] < 8 or snap["viteError"]:
            violations.append({
                "id": "blank_screen",
                "detail": f"页面空白/错误覆盖层: rootExists={snap['rootExists']} textLen={snap['rootTextLen']} viteError={snap['viteError']}",
            })

        err_lines = list(events.get("page_errors") or []) + list(events.get("unhandled") or []) + [
            c for c in (events.get("console_errors") or []) if CRITICAL_CONSOLE.search(c)
        ]
        if err_lines:
            violations.append({
                "id": "page_error",
                "detail": " | ".join(str(x)[:240] for x in err_lines[:4]),
                "errors": err_lines[:8],
            })

        if events.get("http_5xx"):
            h = events["http_5xx"][0]
            violations.append({
                "id": "http_5xx",
                "detail": f"{h['method']} {h['url']} -> {h['status']}",
                "http": events["http_5xx"][:5],
            })

        muts = events.get("mutations") or []
        groups: dict[tuple, list[dict]] = {}
        for m in muts:
            if m.get("method") == "POST":
                key = (m.get("method"), m.get("url"), m.get("body"))
                groups.setdefault(key, []).append(m)
        dup_groups = [g for g in groups.values() if len(g) >= 2]
        if dup_groups:
            g = dup_groups[0]
            violations.append({
                "id": "duplicate_submit",
                "detail": f"同一动作内重复提交 {len(g)} 次且都成功: POST {g[0].get('path')}",
                "mutations": g[:4],
            })

        ta = events.get("toasts_added") or []
        if ta:
            kinds = {t.get("kind") for t in ta}
            if "success" in kinds and "error" in kinds:
                violations.append({
                    "id": "conflicting_feedback",
                    "detail": "同一动作同时弹出成功与失败提示: " + "；".join(
                        f"[{t.get('kind')}] {t.get('text')}" for t in ta[:4]
                    ),
                    "toasts": ta[:6],
                })
            seen_toast: dict[tuple, int] = {}
            for t in ta:
                k = (t.get("kind"), (t.get("text") or "").strip())
                seen_toast[k] = seen_toast.get(k, 0) + 1
            dupt = [k for k, n in seen_toast.items() if n >= 2 and k[1]]
            if dupt:
                violations.append({
                    "id": "duplicate_toast",
                    "detail": f"同一动作重复弹出 {len(dupt)} 组相同提示: " + "；".join(
                        f"[{k[0]}] {k[1]}" for k in dupt[:3]
                    ),
                    "toasts": ta[:6],
                })

        modals = snap.get("modals") or []
        if len(modals) > 1:
            violations.append({
                "id": "duplicate_modal",
                "detail": f"同时出现 {len(modals)} 个可见弹窗: {[m.get('title') or m.get('text','')[:20] for m in modals]}",
                "overlays": modals,
            })

        drawers = snap.get("drawers") or []
        if len(drawers) > 1:
            violations.append({
                "id": "duplicate_drawer",
                "detail": f"同时出现 {len(drawers)} 个可见抽屉: {[d.get('title') for d in drawers]}",
                "overlays": drawers,
            })

        popconfirms = snap.get("popconfirms") or []
        if len(popconfirms) > 1 or _dups(popconfirms):
            violations.append({
                "id": "duplicate_popconfirm",
                "detail": f"同时出现 {len(popconfirms)} 个确认气泡: {[p.get('title') for p in popconfirms]}",
                "overlays": popconfirms,
            })

        alerts = snap.get("alerts") or []
        dup_alerts = [a for a in set(alerts) if alerts.count(a) > 1]
        results = snap.get("results") or []
        if dup_alerts or len(results) > 1:
            violations.append({
                "id": "duplicate_result_card",
                "detail": f"结果卡片重复: alerts={dup_alerts[:2]} results={len(results)}",
                "overlays": (snap.get("results") or []) + dup_alerts[:2],
            })

        return violations, snap, events


def primary_violation(vs: list[dict]) -> dict:
    for pref in ("blank_screen", "page_unresponsive", "page_error", "http_5xx",
                 "conflicting_feedback", "duplicate_toast",
                 "duplicate_modal", "duplicate_drawer", "duplicate_popconfirm",
                 "duplicate_result_card", "duplicate_submit"):
        for v in vs:
            if v["id"] == pref:
                return v
    return vs[0]