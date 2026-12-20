"""动作生成、执行与回放。

动作是可 JSON 序列化的最小描述；回放时优先按录制时的 CSS 路径找回元素，
找不到再按 tag + 文本 / aria-label 做语义回退，保证最小化复现稳定。
"""
from __future__ import annotations

import random
import re
import time
from typing import Any

from playwright.sync_api import Page, TimeoutError as PWTimeoutError

ROUTES = [
    "/", "/vouchers", "/vouchers/new", "/purchase", "/sales", "/manufacturing",
    "/inventory", "/partners", "/aging", "/assets", "/vat", "/ai/intake", "/ai/import",
    "/ai/invoices", "/ai/drafts", "/ai/reconcile", "/ai/rules", "/accounts",
    "/opening", "/reports/tb", "/reports/bs", "/reports/pl", "/periods", "/modules",
    "/users", "/audit-logs",
]

WEIRD_VALUES = [
    "", " ", "0", "-1", "1e309", "NaN", "abc", "测试🙈🔥",
    "<script>window.__xss=1</script>", "'\";--", "admin' OR '1'='1",
    "A" * 260, "\t\n", "0123456789", "😀😃😄", "null", "undefined",
]

KEYS = ["Escape", "Enter", "Tab", "Backspace", "ArrowDown", "ArrowUp", "Space", "Delete"]
COMBOS = ["Control+A", "Control+Z", "Control+C", "Shift+Tab"]

COLLECT_JS = r"""
() => {
  const vw = window.innerWidth, vh = window.innerHeight;
  const clean = (s, n = 60) => String(s || '').replace(/\s+/g, ' ').trim().slice(0, n);
  const sel = [
    'button', 'a', '[role="button"]', '[role="tab"]', '[role="switch"]', '[role="menuitem"]',
    '[role="checkbox"]', '[role="radio"]', 'input:not([type="hidden"])', 'textarea',
    '[contenteditable="true"]', '.ant-select-selector', '.ant-pagination-item',
    '.ant-pagination-prev', '.ant-pagination-next', '.ant-table-row', '.ant-collapse-header',
    '.ant-upload', '.ant-dropdown-menu-item', '.ant-select-item-option', '.ant-modal-close',
    '.ant-drawer-close', '.ant-modal-footer button', '.ant-drawer button', '.ant-popover button',
    '.ant-menu-item', '.ant-tabs-tab', '.module-card', '.kpi-cell', '.trade-flow-step',
    '.ant-checkbox-wrapper', '.ant-radio-wrapper', '.ant-input-number', '.ant-picker'
  ].join(',');
  const vis = (el) => {
    const r = el.getBoundingClientRect();
    if (r.width < 8 || r.height < 8) return false;
    if (r.bottom <= 0 || r.right <= 0 || r.top >= vh || r.left >= vw) return false;
    const s = getComputedStyle(el);
    return s.display !== 'none' && s.visibility !== 'hidden' && Number(s.opacity || 1) >= 0.05;
  };
  const selectorFor = (el) => {
    if (el.id && document.querySelectorAll('#' + CSS.escape(el.id)).length === 1) {
      return '#' + CSS.escape(el.id);
    }
    const parts = [];
    let cur = el;
    while (cur && cur.nodeType === 1 && cur !== document.documentElement && parts.length < 9) {
      const p = cur.parentElement;
      if (!p) break;
      let idx = 1;
      for (let s = cur.previousElementSibling; s; s = s.previousElementSibling) {
        if (s.tagName === cur.tagName) idx++;
      }
      parts.unshift(cur.tagName.toLowerCase() + ':nth-of-type(' + idx + ')');
      if (p.id) { parts.unshift('#' + CSS.escape(p.id)); break; }
      cur = p;
    }
    return parts.join(' > ');
  };
  const seen = new Set();
  const out = [];
  for (const el of document.querySelectorAll(sel)) {
    if (seen.has(el) || !vis(el)) continue;
    seen.add(el);
    const tag = el.tagName.toLowerCase();
    const type = (el.getAttribute('type') || '').toLowerCase();
    if (tag === 'input' && (type === 'hidden' || type === 'file')) continue;
    const dis = el.disabled || el.getAttribute('aria-disabled') === 'true' ||
      el.classList.contains('ant-btn-disabled') || el.classList.contains('ant-select-disabled') ||
      el.classList.contains('ant-pagination-disabled') || el.classList.contains('ant-switch-disabled') ||
      el.classList.contains('ant-checkbox-disabled') || el.classList.contains('ant-radio-disabled');
    if (dis) continue;
    const r = el.getBoundingClientRect();
    const left = Math.max(r.left, 0), right = Math.min(r.right, vw);
    const top = Math.max(r.top, 0), bottom = Math.min(r.bottom, vh);
    if (right - left < 6 || bottom - top < 6) continue;
    const cx = left + Math.min((right - left) / 2, 42);
    const cy = top + Math.min((bottom - top) / 2, 24);
    const hit = document.elementFromPoint(cx, cy);
    if (!hit) continue;
    if (!(el.contains(hit) || hit.contains(el))) continue;
    const fillable = ((tag === 'input' && !['checkbox', 'radio', 'submit', 'button', 'range', 'color'].includes(type)) ||
      tag === 'textarea' || el.getAttribute('contenteditable') === 'true') && !el.readOnly;
    const txt = clean(el.innerText || el.getAttribute('aria-label') || el.getAttribute('title') ||
      el.getAttribute('placeholder') || el.getAttribute('name') || '');
    const inOverlay = !!el.closest('.ant-modal, .ant-drawer, .ant-popover, .ant-dropdown, .ant-select-dropdown');
    const isActionLink = tag === 'a' && !el.getAttribute('href');
    const hot = inOverlay || tag === 'button' || isActionLink ||
      ['switch', 'checkbox', 'radio'].includes((el.getAttribute('role') || '').toLowerCase()) ||
      el.classList.contains('ant-select-selector') || el.classList.contains('module-card') ||
      el.classList.contains('ant-switch') || el.classList.contains('ant-pagination-item');
    out.push({
      selector: selectorFor(el), tag, type, text: txt,
      aria: clean(el.getAttribute('aria-label') || '', 60),
      placeholder: clean(el.getAttribute('placeholder') || '', 60),
      cls: clean(String(el.className || ''), 80),
      disabled: dis, fillable, hot,
      x: Math.round(cx), y: Math.round(cy),
    });
  }
  return { vw, vh, candidates: out };
}
"""


class ReplayError(RuntimeError):
    pass


def collect_candidates(page: Page) -> dict[str, Any]:
    try:
        return page.evaluate(COLLECT_JS)
    except Exception as e:  # noqa: BLE001
        raise ReplayError(f"collect_candidates failed: {e}") from e


def _target_from_candidate(c: dict[str, Any]) -> dict[str, Any]:
    return {
        "selector": c["selector"], "tag": c["tag"], "text": c["text"],
        "aria": c.get("aria", ""), "placeholder": c.get("placeholder", ""),
        "cls": c.get("cls", ""), "fillable": c.get("fillable", False),
    }


def generate_action(page: Page, rng: random.Random) -> dict[str, Any] | None:
    """按权重从当前页面随机生成一个用户动作。"""
    try:
        info = collect_candidates(page)
    except ReplayError:
        return {"kind": "wait", "ms": 200}
    cands = info["candidates"]
    vw, vh = info["vw"], info["vh"]
    fillables = [c for c in cands if c.get("fillable")]
    controls = [
        c for c in cands
        if "ant-table-row" not in (c.get("cls") or "")
        and not (c.get("tag") == "input" and c.get("type") not in ("checkbox", "radio"))
    ]
    hot_targets = [c for c in controls if c.get("hot")]
    rapid_targets = hot_targets or controls or cands
    roll = rng.random()

    if cands and roll < 0.34:
        c = rng.choice(cands)
        return {"kind": "click", "target": _target_from_candidate(c)}

    if rapid_targets and roll < 0.56:
        c = rng.choice(rapid_targets)
        clicks = rng.choices([2, 3, 4], weights=[6, 3, 1])[0]
        return {
            "kind": "rapid_click",
            "target": _target_from_candidate(c),
            "clicks": clicks,
            "interval_ms": rng.choice([15, 25, 35, 50]),
        }

    if fillables and roll < 0.67:
        c = rng.choice(fillables)
        return {
            "kind": "fill",
            "target": _target_from_candidate(c),
            "value": rng.choice(WEIRD_VALUES),
            "submit": rng.random() < 0.25,
        }

    if roll < 0.78:
        if rng.random() < 0.6:
            return {"kind": "key", "key": rng.choice(KEYS)}
        if rng.random() < 0.5:
            return {"kind": "key", "key": rng.choice(COMBOS)}
        return {
            "kind": "keys",
            "keys": [rng.choice(KEYS + ["a", "1", "?", "<", " ", "Tab"]) for _ in range(rng.randint(3, 7))],
        }

    if roll < 0.85:
        return {
            "kind": "blind_click",
            "x": rng.randint(int(vw * 0.16), max(int(vw * 0.16) + 1, vw - 12)),
            "y": rng.randint(58, max(59, vh - 12)),
        }

    if roll < 0.89:
        return {"kind": "wheel", "dy": rng.choice([-900, -520, 520, 900])}

    if roll < 0.955:
        return {"kind": "goto", "path": rng.choice(ROUTES)}

    if roll < 0.972:
        return {"kind": "back"}

    if roll < 0.988:
        return {"kind": "reload"}

    return {"kind": "wait", "ms": rng.randint(80, 260)}


def _visible_box(page: Page, target: dict[str, Any]) -> tuple[float, float, Any]:
    """找回目标元素并返回可点击中心点与 locator。"""
    sel = target.get("selector") or ""
    loc = None
    if sel:
        try:
            cand = page.locator(sel)
            n = cand.count()
            for i in range(min(n, 5)):
                item = cand.nth(i)
                if item.is_visible():
                    loc = item
                    break
        except Exception:  # noqa: BLE001
            loc = None
    if loc is None:
        # 语义回退：从当前候选里按 tag + 文本/aria/placeholder 找
        try:
            info = collect_candidates(page)
        except ReplayError:
            info = {"candidates": []}
        want_tag = target.get("tag")
        want_text = target.get("text") or ""
        want_selector = target.get("selector") or ""
        pool = [c for c in info["candidates"] if c.get("tag") == want_tag]
        match = next((c for c in pool if c.get("selector") == want_selector), None)
        if match is None and want_text:
            match = next((c for c in pool if c.get("text") == want_text), None)
        if match is None and target.get("placeholder"):
            match = next((c for c in pool if c.get("placeholder") == target.get("placeholder")), None)
        if match is None:
            raise ReplayError(f"目标元素不存在: {want_tag} {want_text!r} {want_selector[-80:]}")
        loc = page.locator(match["selector"]).first
    try:
        loc.scroll_into_view_if_needed(timeout=1500)
        box = loc.bounding_box(timeout=1500)
    except Exception as e:  # noqa: BLE001
        raise ReplayError(f"目标元素不可见: {e}") from e
    if not box or box["width"] < 2 or box["height"] < 2:
        raise ReplayError("目标元素尺寸为 0")
    vp = page.viewport_size or {"width": 1440, "height": 900}
    x = min(max(box["x"] + min(box["width"] / 2, 42), 2), vp["width"] - 2)
    y = min(max(box["y"] + min(box["height"] / 2, 24), 2), vp["height"] - 2)
    return x, y, loc


def _sleep(ms: int) -> None:
    time.sleep(max(0, ms) / 1000.0)


def perform_action(page: Page, base_url: str, action: dict[str, Any]) -> None:
    kind = action.get("kind")
    if kind == "click":
        x, y, _ = _visible_box(page, action["target"])
        page.mouse.click(x, y)
    elif kind == "rapid_click":
        x, y, _ = _visible_box(page, action["target"])
        clicks = int(action.get("clicks", 2))
        interval = int(action.get("interval_ms", 25))
        for i in range(clicks):
            page.mouse.click(x, y)
            if i < clicks - 1:
                _sleep(interval)
    elif kind == "fill":
        _, _, loc = _visible_box(page, action["target"])
        value = action.get("value", "")
        try:
            loc.click(timeout=2000)
        except Exception:  # noqa: BLE001
            pass
        page.keyboard.press("Control+A")
        page.keyboard.press("Backspace")
        if value:
            page.keyboard.insert_text(value)
        if action.get("submit"):
            page.keyboard.press("Enter")
    elif kind == "key":
        page.keyboard.press(action.get("key", "Escape"))
    elif kind == "keys":
        for k in action.get("keys", []):
            page.keyboard.press(k)
            _sleep(15)
    elif kind == "blind_click":
        page.mouse.click(int(action["x"]), int(action["y"]))
    elif kind == "wheel":
        page.mouse.move(720, 480)
        page.mouse.wheel(0, int(action.get("dy", 500)))
    elif kind == "goto":
        page.goto(base_url + action.get("path", "/"), wait_until="load", timeout=15000)
    elif kind == "back":
        page.go_back(wait_until="load", timeout=10000)
    elif kind == "reload":
        page.reload(wait_until="load", timeout=15000)
    elif kind == "wait":
        _sleep(int(action.get("ms", 150)))
    else:
        raise ReplayError(f"未知动作: {kind}")


def settle(page: Page, pause_ms: int = 180) -> None:
    """等请求/动画基本落定：短暂等 loading 消失，再留一点渲染余量。"""
    try:
        page.wait_for_selector(".ant-spin-spinning", state="hidden", timeout=1200)
    except PWTimeoutError:
        pass
    except Exception:  # noqa: BLE001
        pass
    page.wait_for_timeout(pause_ms)


def describe_action(a: dict[str, Any]) -> str:
    kind = a.get("kind")
    t = a.get("target") or {}
    name = (t.get("text") or t.get("placeholder") or t.get("aria") or t.get("cls") or t.get("tag") or "元素")
    name = re.sub(r"\s+", " ", str(name)).strip()[:36] or "元素"
    if kind == "click":
        return f"单击「{name}」"
    if kind == "rapid_click":
        return f"在 {a.get('interval_ms', 25)}ms 内连点 {a.get('clicks', 2)} 次「{name}」"
    if kind == "fill":
        v = a.get("value", "")
        shown = repr(v[:24] + ("…" if len(v) > 24 else ""))
        return f"向输入框「{name}」输入怪字符 {shown}" + (" 并回车" if a.get("submit") else "")
    if kind == "key":
        return f"按键 {a.get('key')}"
    if kind == "keys":
        return "连续按键 " + " ".join(str(k) for k in a.get("keys", []))
    if kind == "blind_click":
        return f"在空白区域 ({a.get('x')},{a.get('y')}) 盲点"
    if kind == "wheel":
        return f"滚动页面 {a.get('dy')}px"
    if kind == "goto":
        return f"直接打开路由 {a.get('path')}"
    if kind == "back":
        return "浏览器后退"
    if kind == "reload":
        return "刷新页面"
    if kind == "wait":
        return f"等待 {a.get('ms')}ms"
    return str(kind)