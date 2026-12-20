#!/usr/bin/env python3
"""AccuCount UI 疯猴子：Bombadil 风格的动作生成 + 性质检查 + 自动最小化。

用法（我本机用带 Playwright 的解释器）：
    F:\\python\\python.exe tests/ui_monkey/monkey.py --seeds 1,2,3 --steps 260

不传 --base-url 时会自动复制 data/ 到临时目录、启动独立 uvicorn，并在每次
复现前恢复初始账套，绝不会碰真实账本。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROJECT_ROOT = HERE.parent.parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from actions import describe_action  # noqa: E402
from engine import MonkeyEngine, write_report  # noqa: E402
from fixture import seed_fixture  # noqa: E402
from server import ServerManager  # noqa: E402
from spec import primary_violation  # noqa: E402


def parse_seeds(text: str) -> list[int]:
    out: list[int] = []
    for part in text.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            a, b = part.split("-", 1)
            out.extend(range(int(a), int(b) + 1))
        else:
            out.append(int(part))
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="AccuCount UI 疯猴子测试（Bombadil 风格）")
    ap.add_argument("--base-url", default="", help="已有服务地址；不传则自动用临时账套启动独立服务")
    ap.add_argument("--data-source", default=str(PROJECT_ROOT / "data"), help="临时账套复制来源目录")
    ap.add_argument("--no-fixture", action="store_true", help="不向临时账套注入猴子测试业务数据")
    ap.add_argument("--port", type=int, default=18097, help="自动启动服务用的端口（从该端口起找空位）")
    ap.add_argument("--seeds", default="1,2,3", help="随机种子列表，如 1,2,3 或 1-5")
    ap.add_argument("--steps", type=int, default=260, help="每个 seed 的最大随机动作数")
    ap.add_argument("--out", default="", help="产物目录（默认 tests/ui_monkey/runs/<时间>）")
    ap.add_argument("--regressions", default=str(HERE / "regressions.json"), help="已修复 bug 回归动作文件")
    ap.add_argument("--no-shrink", action="store_true", help="发现违例后不做最小化")
    ap.add_argument("--headed", action="store_true", help="显示浏览器窗口（调试用）")
    ap.add_argument("--username", default="admin")
    ap.add_argument("--password", default="admin123")
    args = ap.parse_args()

    started = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    out_dir = Path(args.out) if args.out else (HERE / "runs" / stamp)
    out_dir.mkdir(parents=True, exist_ok=True)
    seed_list = parse_seeds(args.seeds)

    server: ServerManager | None = None
    base_url = args.base_url.rstrip("/")
    if not base_url:
        server = ServerManager(PROJECT_ROOT, Path(args.data_source), port=args.port, log_dir=out_dir)
        base_url = server.base_url
        if args.no_fixture:
            server.start()
            print(f"[monkey] 临时服务已启动: {base_url}（账套 {server.live_dir}）", flush=True)
        else:
            server.bake_fixture(seed_fixture)
            print(f"[monkey] 临时服务与测试数据已就绪: {base_url}（账套 {server.live_dir}）", flush=True)
    else:
        print(f"[monkey] 使用已有服务: {base_url}", flush=True)

    report: dict = {
        "started_at": started,
        "base_url": base_url,
        "seeds": seed_list,
        "max_steps": args.steps,
        "findings": [],
        "passes": [],
        "regressions_bad": [],
    }
    exit_code = 0
    try:
        with __import__("playwright.sync_api", fromlist=["sync_playwright"]).sync_playwright() as pw:
            browser = pw.chromium.launch(headless=not args.headed)
            engine = MonkeyEngine(
                browser, base_url, server=server, username=args.username,
                password=args.password, artifacts_dir=out_dir,
            )

            # 1) 已修复 bug 的确定性回归
            reg_path = Path(args.regressions)
            if reg_path.exists():
                entries = json.loads(reg_path.read_text(encoding="utf-8"))
                if entries:
                    print(f"[monkey] 回放 {len(entries)} 条已修复 bug 回归...", flush=True)
                    bad = engine.replay_regression_file(reg_path)
                    report["regressions_bad"] = bad
                    if bad:
                        exit_code = 1
                        for b in bad:
                            print(f"  [回归失败] {b['name']}: {b['result']['violation'].get('detail')}", flush=True)
                    else:
                        print("  [回归] 全部通过", flush=True)

            # 2) 随机乱点 fuzzing
            for seed in seed_list:
                print(f"[monkey] seed={seed} 开始，最多 {args.steps} 步...", flush=True)
                t0 = time.time()
                res = engine.run_fuzz(seed, args.steps)
                if res["type"] == "pass":
                    st = res["stats"]
                    print(
                        f"[monkey] seed={seed} 通过：{st['steps']} 步，"
                        f"click={st['clicks']} rapid={st['rapid_clicks']} fill={st['fills']} "
                        f"key={st['keys']} goto={st['gotos']}，覆盖 {len(st['routes'])} 个路由，"
                        f"{time.time() - t0:.1f}s",
                        flush=True,
                    )
                    report["passes"].append(st)
                    continue

                v = res["violation"]
                print(
                    f"[monkey] seed={seed} 命中违例：{v['id']} — {v.get('detail','')[:180]} "
                    f"（第 {res['step']} 步）",
                    flush=True,
                )
                finding = {
                    "seed": seed,
                    "step": res["step"],
                    "violation": v,
                    "actions": res["actions"],
                    "final_length": len(res["actions"]),
                    "screenshot": res.get("screenshot"),
                }
                if not args.no_shrink and len(res["actions"]) > 1:
                    shrink = engine.shrink(res["actions"], v["id"])
                    if shrink.get("reproducible"):
                        finding["actions"] = shrink["actions"]
                        finding["final_length"] = len(shrink["actions"])
                        if shrink.get("failure", {}).get("screenshot"):
                            finding["screenshot"] = shrink["failure"]["screenshot"]
                    else:
                        finding["shrink_note"] = "无法在干净账套稳定复现，保留原始序列"
                report["findings"].append(finding)
                exit_code = 1
                print(f"  最小复现（{len(finding['actions'])} 步）：", flush=True)
                for i, a in enumerate(finding["actions"], 1):
                    print(f"    {i}. {describe_action(a)}", flush=True)

            browser.close()
    finally:
        if server is not None:
            server.stop()

    report["finished_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    write_report(out_dir, report)
    print(f"[monkey] 报告已写入 {out_dir / 'report.json'}", flush=True)
    if report["findings"] or report["regressions_bad"]:
        print(f"[monkey] 结束：发现 {len(report['findings'])} 个新问题，回归失败 {len(report['regressions_bad'])} 条", flush=True)
    else:
        print("[monkey] 结束：全部性质通过 ✓", flush=True)
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())