"""随机猴子引擎：执行随机动作、检查性质、自动 ddmin 最小化复现。"""
from __future__ import annotations

import json
import math
import random
import time
from pathlib import Path
from typing import Any

from playwright.sync_api import sync_playwright

from actions import (
    ReplayError, collect_candidates, describe_action, generate_action,
    perform_action, settle,
)
from server import ServerManager
from spec import BrowserSession, primary_violation


def open_session(browser, base_url: str, username: str, password: str) -> BrowserSession:
    context = browser.new_context(viewport={"width": 1440, "height": 900}, locale="zh-CN")
    page = context.new_page()
    sess = BrowserSession(context, page, base_url)
    sess.wire()
    page.goto(base_url + "/", wait_until="load", timeout=20000)
    page.wait_for_timeout(250)
    if page.locator(".login-card").count() > 0:
        page.locator('input[autocomplete="username"]').fill(username)
        page.locator('input[autocomplete="current-password"]').fill(password)
        page.locator('button[type="submit"]').click()
        try:
            page.wait_for_selector("h1.page-title", timeout=15000)
        except Exception:  # noqa: BLE001
            pass
        page.wait_for_timeout(250)
    return sess


def _close_session(sess: BrowserSession) -> None:
    try:
        sess.context.close()
    except Exception:  # noqa: BLE001
        pass


class MonkeyEngine:
    def __init__(
        self,
        browser,
        base_url: str,
        server: ServerManager | None = None,
        username: str = "admin",
        password: str = "admin123",
        artifacts_dir: Path | None = None,
        verbose: bool = True,
    ):
        self.browser = browser
        self.base_url = base_url.rstrip("/")
        self.server = server
        self.username = username
        self.password = password
        self.artifacts_dir = Path(artifacts_dir) if artifacts_dir else Path.cwd()
        self.artifacts_dir.mkdir(parents=True, exist_ok=True)
        self.verbose = verbose
        self.replays = 0

    def log(self, msg: str) -> None:
        if self.verbose:
            print(msg, flush=True)

    def _reset_backend(self) -> None:
        if self.server is not None:
            self.server.reset()

    def open(self) -> BrowserSession:
        return open_session(self.browser, self.base_url, self.username, self.password)

    def snapshot_failure(self, sess: BrowserSession, name: str) -> str | None:
        try:
            p = self.artifacts_dir / f"{name}.png"
            sess.page.screenshot(path=str(p), full_page=False)
            return str(p)
        except Exception:  # noqa: BLE001
            return None

    def run_fuzz(self, seed: int, max_steps: int) -> dict[str, Any]:
        """运行一个 seed，若发现违反性质返回 failure 记录（含完整动作前缀）。"""
        if self.server is not None:
            self._reset_backend()
        rng = random.Random(seed)
        sess = self.open()
        actions: list[dict[str, Any]] = []
        stats = {
            "seed": seed, "steps": 0, "clicks": 0, "rapid_clicks": 0, "fills": 0,
            "keys": 0, "gotos": 0, "routes": set(), "max_modal_seen": 0,
        }
        try:
            page = sess.page
            settle(page, 200)
            vs, snap, ev = sess.check_properties()
            if snap:
                stats["routes"].add(snap["path"])
            if vs:
                v = primary_violation(vs)
                png = self.snapshot_failure(sess, f"seed-{seed}-initial")
                return {
                    "type": "failure", "seed": seed, "step": 0, "violation": v,
                    "violations": vs, "actions": actions, "snapshot": snap, "events": ev,
                    "screenshot": png, "stats": stats,
                }

            for i in range(max_steps):
                action = generate_action(page, rng)
                if action is None:
                    action = {"kind": "wait", "ms": 150}
                kind = action.get("kind")
                try:
                    perform_action(page, self.base_url, action)
                except ReplayError as e:
                    # 元素在收集后消失/被遮挡：不算 bug，退化成等待并继续
                    self.log(f"  [seed {seed} step {i}] 动作失效跳过: {kind} {e}")
                    action = {"kind": "wait", "ms": 120}
                    try:
                        perform_action(page, self.base_url, action)
                    except ReplayError:
                        pass
                actions.append(action)
                stats["steps"] += 1
                if kind == "click":
                    stats["clicks"] += 1
                elif kind == "rapid_click":
                    stats["rapid_clicks"] += 1
                elif kind == "fill":
                    stats["fills"] += 1
                elif kind in ("key", "keys"):
                    stats["keys"] += 1
                elif kind == "goto":
                    stats["gotos"] += 1

                settle(page, 170)
                vs, snap, ev = sess.check_properties()
                if snap:
                    stats["routes"].add(snap["path"])
                    stats["max_modal_seen"] = max(stats["max_modal_seen"], len(snap.get("modals") or []))
                if vs:
                    v = primary_violation(vs)
                    png = self.snapshot_failure(sess, f"seed-{seed}-step-{i + 1}")
                    return {
                        "type": "failure", "seed": seed, "step": i + 1, "violation": v,
                        "violations": vs, "actions": actions, "snapshot": snap, "events": ev,
                        "screenshot": png, "stats": stats,
                    }
        finally:
            _close_session(sess)

        stats["routes"] = sorted(stats["routes"])
        return {"type": "pass", "seed": seed, "stats": stats}

    def replay_sequence(
        self,
        actions: list[dict[str, Any]],
        target_id: str,
        reset_backend: bool = True,
        screenshot_name: str | None = None,
    ) -> dict[str, Any] | None:
        """从干净状态回放动作序列，返回首次命中 target_id 性质的记录。"""
        self.replays += 1
        if reset_backend and self.server is not None:
            self._reset_backend()
        sess = self.open()
        try:
            page = sess.page
            settle(page, 150)
            vs0, snap0, ev0 = sess.check_properties()
            if vs0:
                v0 = primary_violation(vs0)
                if v0["id"] == target_id:
                    png = self.snapshot_failure(sess, screenshot_name) if screenshot_name else None
                    return {"step": 0, "violation": v0, "snapshot": snap0, "events": ev0, "screenshot": png}
            for i, action in enumerate(actions):
                try:
                    perform_action(page, self.base_url, action)
                except ReplayError:
                    return None
                settle(page, 170)
                vs, snap, ev = sess.check_properties()
                if vs:
                    v = primary_violation(vs)
                    if v["id"] == target_id:
                        png = self.snapshot_failure(sess, screenshot_name) if screenshot_name else None
                        return {
                            "step": i + 1, "violation": v, "violations": vs,
                            "snapshot": snap, "events": ev, "screenshot": png,
                        }
            return None
        finally:
            _close_session(sess)

    def shrink(self, actions: list[dict[str, Any]], target_id: str) -> dict[str, Any]:
        """ddmin + 逐个删除，得到 1-minimal 的最短复现序列。"""
        self.log(f"  开始最小化：{len(actions)} 步，目标性质={target_id}")
        seq = list(actions)
        t0 = time.time()

        # 先确认当前序列能复现；不能则原样返回标记
        base = self.replay_sequence(seq, target_id, reset_backend=True)
        if base is None:
            self.log("  原序列无法在干净账套复现（可能依赖计时/偶发）")
            return {
                "reproducible": False, "actions": seq, "initial_length": len(seq),
                "final_length": len(seq), "replays": self.replays, "seconds": round(time.time() - t0, 1),
            }

        # ddmin：分块删除
        n = 2
        while len(seq) >= 2:
            chunk = math.ceil(len(seq) / n)
            reduced = False
            for start in range(0, len(seq), chunk):
                cand = seq[:start] + seq[start + chunk:]
                if not cand:
                    continue
                if self.replay_sequence(cand, target_id, reset_backend=True) is not None:
                    seq = cand
                    n = max(2, n - 1)
                    reduced = True
                    self.log(f"  分块缩减 → {len(seq)} 步")
                    break
            if not reduced:
                if n >= len(seq):
                    break
                n = min(len(seq), n * 2)

        # 逐个动作删除，保证 1-minimal
        changed = True
        while changed and len(seq) > 1:
            changed = False
            for i in range(len(seq)):
                cand = seq[:i] + seq[i + 1:]
                if not cand:
                    continue
                if self.replay_sequence(cand, target_id, reset_backend=True) is not None:
                    seq = cand
                    changed = True
                    self.log(f"  单步删除 → {len(seq)} 步")
                    break

        final = self.replay_sequence(seq, target_id, reset_backend=True, screenshot_name="minimized")
        self.log(f"  最小化完成：{len(actions)} → {len(seq)} 步，回放 {self.replays} 次，用时 {time.time() - t0:.1f}s")
        return {
            "reproducible": True,
            "actions": seq,
            "initial_length": len(actions),
            "final_length": len(seq),
            "replays": self.replays,
            "seconds": round(time.time() - t0, 1),
            "failure": final,
        }

    def replay_regression_file(self, path: Path) -> list[dict[str, Any]]:
        """回放已修复 bug 的回归动作序列（每条应为 3–5 步或更短）。"""
        entries = json.loads(path.read_text(encoding="utf-8"))
        bad: list[dict[str, Any]] = []
        for entry in entries:
            name = entry["name"]
            target_id = entry.get("property", "")
            seq = entry.get("actions", [])
            self.log(f"  [回归] {name} ({len(seq)} 步)")
            res = self.replay_sequence(seq, target_id, reset_backend=True) if target_id else None
            # 若未指定 property，则任意 violation 都算回归失败
            if target_id == "" or target_id == "*":
                res = self._replay_any_violation(seq)
            if res is not None:
                bad.append({"name": name, "result": res, "actions": seq})
        return bad

    def _replay_any_violation(self, actions: list[dict[str, Any]]) -> dict[str, Any] | None:
        self.replays += 1
        if self.server is not None:
            self._reset_backend()
        sess = self.open()
        try:
            page = sess.page
            settle(page, 150)
            for i, action in enumerate(actions):
                try:
                    perform_action(page, self.base_url, action)
                except ReplayError:
                    return None
                settle(page, 170)
                vs, snap, ev = sess.check_properties()
                if vs:
                    v = primary_violation(vs)
                    return {"step": i + 1, "violation": v, "snapshot": snap, "events": ev}
            return None
        finally:
            _close_session(sess)


def write_report(out_dir: Path, report: dict[str, Any]) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = [
        "# UI 疯猴子测试报告",
        "",
        f"- 时间：{report.get('started_at')}",
        f"- 基础地址：{report.get('base_url')}",
        f"- seeds：{report.get('seeds')}，每 seed 最大步数：{report.get('max_steps')}",
        f"- 结果：{'发现并最小化 ' + str(len(report.get('findings', []))) + ' 个问题' if report.get('findings') else '全部性质通过'}",
        "",
    ]
    for idx, f in enumerate(report.get("findings", []), 1):
        v = f.get("violation", {})
        lines += [
            f"## 发现 {idx}：{v.get('id')} — {v.get('detail', '')}",
            "",
            f"- seed：{f.get('seed')}，原始触发步数：{f.get('step')}，最小化后：{f.get('final_length')} 步",
            f"- 截图：{Path(f['screenshot']).name if f.get('screenshot') else '无'}",
            "- 最小复现动作：",
        ]
        for j, a in enumerate(f.get("actions", []), 1):
            lines.append(f"  {j}. {describe_action(a)}")
        lines.append("")
    (out_dir / "report.md").write_text("\n".join(lines), encoding="utf-8")