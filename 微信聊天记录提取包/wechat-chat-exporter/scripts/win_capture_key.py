"""Windows WeChat 4.x DB master key helper: SHA-256 verified wx_key setup + zero-leak capture."""

from __future__ import annotations

import argparse
import ast
import ctypes
import hashlib
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import time
import urllib.request
import zipfile


WX_KEY_VERSION = "2.0.0"
WX_KEY_RELEASE = "https://github.com/H3CoF6/py_wx_key/releases/download/2.0.0/all-wheels.zip"
WX_KEY_RELEASE_SHA256 = "E28914EAD008D9615A368804D94469F9DAF35AE66D95FB026338DBF2AD23E27D"

SKILL_ROOT = Path(__file__).resolve().parent.parent


def get_data_home() -> Path:
    env_home = os.environ.get("WECHAT_EXPORTER_HOME")
    if env_home:
        return Path(env_home).expanduser().resolve()
    return (Path.home() / ".wechat-chat-exporter").resolve()


DEFAULT_CAPTURE_DIR = get_data_home() / "capture"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest().upper()


def is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def write_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def prepare_wx_key() -> int:
    """Download official wx_key 2.0.0 wheel bundle, verify SHA-256, and install into current Python."""
    if sys.platform != "win32":
        print("ERROR=WINDOWS_ONLY", flush=True)
        return 1
    if platform.architecture()[0] != "64bit" or not ((3, 10) <= sys.version_info[:2] <= (3, 14)):
        print("ERROR=PYTHON_X64_310_314_REQUIRED", flush=True)
        return 1

    try:
        import wx_key  # noqa: F401
        print("WX_KEY_ALREADY_INSTALLED=1", flush=True)
        print(f"RUNTIME_PYTHON={sys.executable}", flush=True)
        return 0
    except ImportError:
        pass

    cache_dir = (get_data_home() / "runtime" / "cache").resolve()
    cache_dir.mkdir(parents=True, exist_ok=True)
    archive = cache_dir / "wx_key-2.0.0-all-wheels.zip"

    if not archive.is_file() or sha256_file(archive) != WX_KEY_RELEASE_SHA256:
        archive.unlink(missing_ok=True)
        print("DOWNLOADING_OFFICIAL_WX_KEY_2_0_0", flush=True)
        urllib.request.urlretrieve(WX_KEY_RELEASE, archive)

    actual = sha256_file(archive)
    if actual != WX_KEY_RELEASE_SHA256:
        archive.unlink(missing_ok=True)
        print(f"ERROR=SHA256_MISMATCH:{actual}", flush=True)
        return 2
    print("WX_KEY_SHA256_VERIFIED=OK", flush=True)

    cp_tag = f"cp{sys.version_info.major}{sys.version_info.minor}"
    expected = f"wx_key-{WX_KEY_VERSION}-{cp_tag}-{cp_tag}-win_amd64.whl"
    wheels_dir = cache_dir / "wheels"
    wheels_dir.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(archive) as bundle:
        matches = [n for n in bundle.namelist() if Path(n).name == expected]
        if len(matches) != 1:
            print(f"ERROR=WHEEL_NOT_FOUND:{expected}", flush=True)
            return 3
        wheel_path = wheels_dir / expected
        wheel_path.write_bytes(bundle.read(matches[0]))

    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    subprocess.run(
        [sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "--no-index", str(wheel_path)],
        check=True,
        env=env,
    )
    subprocess.run([sys.executable, "-c", "import wx_key; print('WX_KEY_IMPORT_OK')"], check=True, env=env)
    print(f"RUNTIME_PYTHON={sys.executable}", flush=True)
    return 0


def find_weixin_pid() -> int | None:
    import psutil

    candidates: list[tuple[int, int]] = []
    for proc in psutil.process_iter(["pid", "name", "memory_info"]):
        try:
            if (proc.info.get("name") or "").lower() != "weixin.exe":
                continue
            mem = proc.info.get("memory_info")
            candidates.append((int(mem.rss) if mem else 0, int(proc.info["pid"])))
        except Exception:
            continue
    return max(candidates)[1] if candidates else None


def extract_key_hex(data: object) -> str | None:
    parsed = data
    if isinstance(data, str):
        text = data.strip()
        if not text or text.lower() in {"none", "null"}:
            return None
        try:
            parsed = ast.literal_eval(text)
        except Exception:
            return None
    if not isinstance(parsed, dict):
        return None
    val = parsed.get("key") or parsed.get("db_key")
    if isinstance(val, bytes):
        val = val.hex()
    if not isinstance(val, str):
        return None
    val = val.strip().lower()
    if len(val) != 64:
        return None
    try:
        bytes.fromhex(val)
    except ValueError:
        return None
    return val


def capture_loop(output_dir: Path, timeout: int, settle_seconds: int) -> int:
    import wx_key

    output = output_dir.resolve()
    status = output / "status.json"
    secret = output / "captured_keys.json"
    staged = output / "captured_keys.new.json"
    output.mkdir(parents=True, exist_ok=True)
    staged.unlink(missing_ok=True)

    if not is_admin():
        write_json(status, {"state": "ERROR", "reason": "ADMIN_REQUIRED"})
        print("ADMIN_REQUIRED", flush=True)
        return 2

    pid = find_weixin_pid()
    if pid is None:
        write_json(status, {"state": "ERROR", "reason": "WEIXIN_NOT_FOUND"})
        print("WEIXIN_NOT_FOUND", flush=True)
        return 3

    hooked = False
    try:
        hooked = bool(wx_key.initialize_hook(pid))
        if not hooked:
            write_json(status, {"state": "ERROR", "reason": "HOOK_FAILED", "pid": pid})
            print("HOOK_FAILED", flush=True)
            return 4

        write_json(status, {"state": "LISTENING", "pid": pid})
        print(f"LISTENING PID={pid}", flush=True)

        started = time.time()
        last_new: float | None = None
        captured: list[str] = []
        while time.time() - started < max(30, timeout):
            key = extract_key_hex(wx_key.poll_key_data())
            if key and key not in captured:
                captured.append(key)
                last_new = time.time()
                # Never print key to stdout; store only in chmod-600 local file
                write_json(staged, {"db_keys": captured, "captured_at_unix": int(last_new), "pid": pid})
                write_json(status, {"state": "CAPTURING", "pid": pid, "key_count": len(captured)})
                print(f"KEY_OBSERVED COUNT={len(captured)}", flush=True)
            if last_new is not None and time.time() - last_new >= max(5, settle_seconds):
                os.replace(staged, secret)
                write_json(status, {"state": "KEY_CAPTURED", "pid": pid, "key_count": len(captured)})
                print(f"KEY_CAPTURED COUNT={len(captured)}", flush=True)
                return 0
            time.sleep(0.25)

        write_json(status, {"state": "TIMEOUT", "pid": pid})
        print("TIMEOUT", flush=True)
        return 5
    except Exception as exc:
        write_json(status, {"state": "ERROR", "reason": type(exc).__name__, "pid": pid})
        print(f"ERROR={type(exc).__name__}", flush=True)
        return 6
    finally:
        if hooked:
            try:
                wx_key.cleanup_hook()
            except Exception:
                pass


def launch_elevated(output_dir: Path, timeout: int, settle_seconds: int) -> int:
    """Spawn this script elevated (triggers Windows UAC prompt for user confirmation) and monitor status.json."""
    output = output_dir.resolve()
    output.mkdir(parents=True, exist_ok=True)
    status_file = output / "status.json"
    status_file.unlink(missing_ok=True)

    pid = find_weixin_pid()
    if pid is None:
        print("ERROR=WEIXIN_NOT_FOUND（请先打开电脑微信并停留在登录界面）", flush=True)
        return 3

    params = f'"{Path(__file__).resolve()}" --capture-worker --output-dir "{output}" --timeout {timeout} --settle-seconds {settle_seconds}'
    rc = ctypes.windll.shell32.ShellExecuteW(None, "runas", sys.executable, params, None, 0)
    if rc <= 32:
        print(f"UAC_CANCELLED_OR_FAILED CODE={rc}", flush=True)
        return 2

    print("UAC_PROMPTED_WAITING_FOR_LISTENING", flush=True)
    last_state = ""
    deadline = time.time() + timeout + 30
    while time.time() < deadline:
        if status_file.is_file():
            try:
                st = json.loads(status_file.read_text(encoding="utf-8"))
                cur = f"{st.get('state')}:{st.get('key_count', '')}:{st.get('reason', '')}"
                if cur != last_state:
                    last_state = cur
                    print(f"STATUS={json.dumps(st, ensure_ascii=False)}", flush=True)
                if st.get("state") == "KEY_CAPTURED":
                    return 0
                if st.get("state") in ("ERROR", "TIMEOUT"):
                    return 4
            except Exception:
                pass
        time.sleep(0.5)
    print("TIMEOUT_WAITING_STATUS", flush=True)
    return 5


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--prepare-wx-key", action="store_true", help="Download & SHA256-verify wx_key 2.0.0")
    ap.add_argument("--launch-elevated", action="store_true", help="Prompt UAC and monitor key capture")
    ap.add_argument("--capture-worker", action="store_true", help="Internal elevated worker")
    ap.add_argument("--output-dir", type=Path, default=DEFAULT_CAPTURE_DIR)
    ap.add_argument("--timeout", type=int, default=240)
    ap.add_argument("--settle-seconds", type=int, default=15)
    args = ap.parse_args()

    if args.prepare_wx_key:
        return prepare_wx_key()
    if args.launch_elevated:
        return launch_elevated(args.output_dir, args.timeout, args.settle_seconds)
    if args.capture_worker:
        return capture_loop(args.output_dir, args.timeout, args.settle_seconds)
    ap.print_help()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
