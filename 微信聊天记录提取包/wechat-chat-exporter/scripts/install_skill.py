#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
install_skill.py —— 全平台（Windows & macOS）自动创建隔离 Python 运行环境并安装为全局 Agent 技能
支持 Codex / Claude Code / Antigravity / Cursor / Windsurf / Trae 等任意 Agent
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import venv


SKILL_NAME = "wechat-chat-exporter"
BASE_DEPS = ["pycryptodome>=3.20,<4", "zstandard>=0.22,<1"]
WIN_EXTRA_DEPS = ["psutil>=6,<8"]


def get_skill_src() -> Path:
    return Path(__file__).resolve().parent.parent


def runtime_python_path(venv_dir: Path) -> Path:
    if sys.platform == "win32":
        return venv_dir / "Scripts" / "python.exe"
    return venv_dir / "bin" / "python3"


def get_data_home() -> Path:
    env_home = os.environ.get("WECHAT_EXPORTER_HOME")
    if env_home:
        return Path(env_home).expanduser().resolve()
    return (Path.home() / ".wechat-chat-exporter").resolve()


def ensure_isolated_runtime() -> Path:
    """Create ~/.wechat-chat-exporter/runtime/.venv on Win & Mac (avoids PEP 668 & works across all folders)."""
    runtime_dir = get_data_home() / "runtime"
    venv_dir = runtime_dir / ".venv"
    py = runtime_python_path(venv_dir)
    if not py.is_file():
        print(f"[1/3] 正在创建本地隔离运行环境: {venv_dir} ...", flush=True)
        runtime_dir.mkdir(parents=True, exist_ok=True)
        venv.EnvBuilder(with_pip=True).create(venv_dir)

    deps = list(BASE_DEPS) + (WIN_EXTRA_DEPS if sys.platform == "win32" else [])
    print(f"[2/3] 正在安装轻量解密依赖 ({', '.join(deps)}) ...", flush=True)
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PIP_PROGRESS_BAR"] = "off"
    subprocess.run(
        [str(py), "-m", "pip", "install", "--disable-pip-version-check", "-q", *deps],
        check=True,
        env=env,
    )
    subprocess.run(
        [str(py), "-c", "import Crypto, zstandard; print('DECRYPT_DEPS_OK')"],
        check=True,
        env=env,
    )
    return py


def install_to_agent_dirs(src: Path, dry_run: bool = False) -> list[str]:
    home = Path.home()
    roots = [
        home / ".agents" / "skills",
        home / ".claude" / "skills",
        home / ".codex" / "skills",
    ]
    installed: list[str] = []
    ignore_fn = shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store", ".runtime", ".private")
    for r in roots:
        dst = r / SKILL_NAME
        if dry_run:
            installed.append(str(dst))
            continue
        r.mkdir(parents=True, exist_ok=True)
        # Preserve existing .private keys if user already captured once!
        existing_priv = dst / ".private"
        backup_priv = None
        if existing_priv.is_dir():
            backup_priv = r / f".{SKILL_NAME}_private_bak"
            if backup_priv.exists():
                shutil.rmtree(backup_priv)
            shutil.move(str(existing_priv), str(backup_priv))
        if dst.exists():
            shutil.rmtree(dst)
        shutil.copytree(src, dst, ignore=ignore_fn)
        if backup_priv and backup_priv.is_dir():
            shutil.move(str(backup_priv), str(dst / ".private"))
        installed.append(str(dst))
    return installed


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--skip-venv", action="store_true")
    args = ap.parse_args()

    src = get_skill_src()
    print(f"PLATFORM={sys.platform} ARCH={platform.machine()}", flush=True)

    rt_py = Path(sys.executable)
    if not args.dry_run and not args.skip_venv:
        rt_py = ensure_isolated_runtime()
    elif args.skip_venv:
        cand = runtime_python_path(get_data_home() / "runtime" / ".venv")
        if cand.is_file():
            rt_py = cand

    targets = install_to_agent_dirs(src, dry_run=args.dry_run)
    print("[3/3] 全局 Agent 技能目录已同步：", flush=True)
    for t in targets:
        print(f"  OK -> {t}", flush=True)
    print(f"RUNTIME_PYTHON={rt_py}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
