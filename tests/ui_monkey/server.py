"""临时服务管理器：用独立账套副本启动后端，支持每次复现前恢复到干净快照。"""
from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path


DATA_FILES = ("cnerp.db", ".secret", "cnerp.db-wal", "cnerp.db-shm")


def _free_port(preferred: int = 18097) -> int:
    for port in range(preferred, preferred + 40):
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    raise RuntimeError("找不到可用端口")


def _copy_db(src: Path, dst: Path) -> None:
    dst.mkdir(parents=True, exist_ok=True)
    for name in DATA_FILES:
        p = src / name
        if p.exists():
            shutil.copy2(p, dst / name)


class ServerManager:
    def __init__(
        self,
        project_root: Path,
        data_source: Path | None = None,
        port: int | None = None,
        log_dir: Path | None = None,
    ):
        self.project_root = project_root.resolve()
        self.backend_dir = self.project_root / "backend"
        self.data_source = (data_source or (self.project_root / "data")).resolve()
        self.port = port or _free_port()
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.log_dir = log_dir
        self.run_root = Path(tempfile.mkdtemp(prefix="accucount-monkey-"))
        self.template_dir = self.run_root / "template"
        self.live_dir = self.run_root / "live"
        _copy_db(self.data_source, self.template_dir)
        _copy_db(self.template_dir, self.live_dir)
        self.proc: subprocess.Popen | None = None

    def start(self) -> None:
        env = os.environ.copy()
        env["ACCUCOUNT_DATA"] = str(self.live_dir)
        env["ACCUCOUNT_FEISHU_DISABLE_WORKER"] = "1"
        log_path = (self.log_dir / "server.log") if self.log_dir else (self.run_root / "server.log")
        self._log_file = open(log_path, "a", encoding="utf-8")
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(self.port)],
            cwd=str(self.backend_dir),
            env=env,
            stdout=self._log_file,
            stderr=subprocess.STDOUT,
        )
        deadline = time.time() + 15
        last_err = None
        while time.time() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError(f"uvicorn 提前退出，查看日志 {log_path}")
            try:
                with urllib.request.urlopen(self.base_url + "/api/health", timeout=1) as r:
                    if r.status == 200:
                        return
            except Exception as e:  # noqa: BLE001
                last_err = e
            time.sleep(0.15)
        raise RuntimeError(f"服务启动超时: {last_err}")

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=3)
        self.proc = None
        if getattr(self, "_log_file", None):
            try:
                self._log_file.close()
            except Exception:  # noqa: BLE001
                pass
            self._log_file = None

    def bake_fixture(self, seed_fn) -> None:
        """在临时账套上执行 fixture 创建脚本，并把结果固化为新的初始快照。"""
        self.start()
        try:
            seed_fn(self.base_url)
        finally:
            self.stop()
        for name in DATA_FILES:
            p = self.template_dir / name
            if p.exists():
                p.unlink()
        _copy_db(self.live_dir, self.template_dir)
        for name in DATA_FILES:
            p = self.live_dir / name
            if p.exists():
                p.unlink()
        _copy_db(self.template_dir, self.live_dir)

    def reset(self) -> None:
        """恢复初始账套并重启，保证复现从同一状态开始。"""
        self.stop()
        for name in DATA_FILES:
            p = self.live_dir / name
            if p.exists():
                p.unlink()
        _copy_db(self.template_dir, self.live_dir)
        self.start()

    def close(self) -> None:
        self.stop()
        shutil.rmtree(self.run_root, ignore_errors=True)