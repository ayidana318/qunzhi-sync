#!/usr/bin/env python3
"""macOS WeChat 4.x CommonCrypto LLDB key capture (multi-shard, zero-leak, no extra deps).

IMPORTANT: Run with Apple's system Python (`/usr/bin/python3`) so `lldb` bindings are available!
"""
from __future__ import annotations

import argparse
import glob
import hashlib
import hmac as H
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import time


SKILL_ROOT = Path(__file__).resolve().parent.parent


def get_data_home() -> Path:
    env_home = os.environ.get("WECHAT_EXPORTER_HOME")
    if env_home:
        return Path(env_home).expanduser().resolve()
    return (Path.home() / ".wechat-chat-exporter").resolve()


DEFAULT_SECRET = get_data_home() / "capture" / "captured_keys.json"
DB_GLOB = os.path.expanduser(
    "~/Library/Containers/com.tencent.xinWeChat/Data/Documents/xwechat_files/*/db_storage"
)

PAGE = 4096
SALT = 16
KEY_LEN = 32


def load_lldb():
    try:
        import lldb  # type: ignore
        return lldb
    except ImportError:
        try:
            xcode_py = subprocess.check_output(["xcrun", "lldb", "-P"], text=True).strip()
            if xcode_py and os.path.isdir(xcode_py):
                sys.path.insert(0, xcode_py)
                import lldb  # type: ignore
                return lldb
        except Exception:
            pass
    return None


def collect_db_pages() -> tuple[str, list[tuple[str, bytes]]]:
    roots = sorted(
        glob.glob(DB_GLOB),
        key=lambda p: sum(
            os.path.getsize(f) for f in glob.glob(os.path.join(p, "message", "message_*.db"))
        ),
        reverse=True,
    )
    if not roots:
        raise RuntimeError(f"未找到 Mac 微信 4.x 数据库目录: {DB_GLOB}（请先在 Mac 上登录微信）")
    db_root = roots[0]
    pages: list[tuple[str, bytes]] = []
    for root, _, files in os.walk(db_root):
        for fn in files:
            if fn.endswith(".db") and "-wal" not in fn and "-shm" not in fn:
                fp = os.path.join(root, fn)
                if os.path.getsize(fp) >= PAGE:
                    with open(fp, "rb") as fh:
                        pages.append((os.path.relpath(fp, db_root).replace("\\", "/"), fh.read(PAGE)))
    return db_root, pages


def hmac_ok(aes_key: bytes, page1: bytes) -> bool:
    salt = page1[:SALT]
    ms = bytes(b ^ 0x3A for b in salt)
    mk = hashlib.pbkdf2_hmac("sha512", aes_key, ms, 2, dklen=KEY_LEN)
    h = H.new(mk, page1[SALT : PAGE - 80 + 16], hashlib.sha512)
    h.update(struct.pack("<I", 1))
    return H.compare_digest(h.digest(), page1[PAGE - 64 : PAGE])


def write_secret(path: Path, confirmed: dict[str, str], candidates: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    existing: dict = {}
    if path.is_file():
        try:
            existing = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            existing = {}
    existing.update(confirmed)
    old_cands = existing.get("candidates", [])
    merged_cands = list(dict.fromkeys([*old_cands, *candidates]))
    existing["candidates"] = merged_cands
    existing["__mode__"] = "macos-cc-aeskey"
    existing["captured_at_unix"] = int(time.time())
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(existing, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--secret", type=Path, default=DEFAULT_SECRET)
    ap.add_argument("--timeout", type=int, default=120)
    ap.add_argument("--settle-seconds", type=int, default=8)
    args = ap.parse_args()

    if sys.platform != "darwin":
        print("ERROR=MACOS_ONLY", flush=True)
        return 1

    lldb = load_lldb()
    if lldb is None:
        print("ERROR=LLDB_PYTHON_NOT_FOUND（请使用 /usr/bin/python3 运行本脚本，若提示安装 Xcode 命令行工具请先点安装）", flush=True)
        return 2

    db_root, dbs = collect_db_pages()
    msg_shards = {rel for rel, _ in dbs if rel.startswith("message/message_") and rel.endswith(".db")}
    print(f"DB_ROOT={db_root} TOTAL_DBS={len(dbs)} MSG_SHARDS={len(msg_shards)}", flush=True)

    dbg = lldb.SBDebugger.Create()
    dbg.SetAsync(True)
    target = dbg.CreateTarget("")
    dbg.HandleCommand("settings set target.skip-prologue false")
    listener = dbg.GetListener()
    err = lldb.SBError()
    proc = target.AttachToProcessWithName(listener, "WeChat", False, err)
    if not err.Success():
        reason = err.GetCString() or "attach failed"
        print(f"SIP_OR_ATTACH_BLOCKED={reason}", flush=True)
        return 3

    print(f"ATTACHED_WECHAT_PID={proc.GetProcessID()}", flush=True)
    b1 = target.BreakpointCreateByName("CCCryptorCreate")
    b2 = target.BreakpointCreateByName("CCCryptorCreateWithMode")
    print(f"LISTENING BP1={b1.GetNumLocations()} BP2={b2.GetNumLocations()}", flush=True)
    print("USER_ACTION=请现在切换到 Mac 微信，点开目标群上下滑动两下历史消息，再点一下左侧通讯录！", flush=True)

    seen: set[str] = set()
    candidates: list[str] = []
    confirmed: dict[str, str] = {}
    ready_since: float | None = None
    deadline = time.time() + max(30, args.timeout)
    ev = lldb.SBEvent()

    try:
        if proc.GetState() == lldb.eStateStopped:
            proc.Continue()
        while time.time() < deadline:
            if not listener.WaitForEvent(1, ev):
                if ready_since and (time.time() - ready_since >= args.settle_seconds):
                    break
                continue
            if not lldb.SBProcess.EventIsProcessEvent(ev):
                continue
            st = lldb.SBProcess.GetStateFromEvent(ev)
            if st == lldb.eStateExited:
                print("WECHAT_EXITED", flush=True)
                break
            if st != lldb.eStateStopped:
                continue

            for th in proc:
                if th.GetStopReason() != lldb.eStopReasonBreakpoint:
                    continue
                fr = th.GetFrameAtIndex(0)
                fn = fr.GetFunctionName() or ""
                if "WithMode" in fn:
                    alg = fr.FindRegister("x2").GetValueAsUnsigned()
                    kp = fr.FindRegister("x5").GetValueAsUnsigned()
                    kl = fr.FindRegister("x6").GetValueAsUnsigned() & 0xFFFFFFFF
                else:
                    alg = fr.FindRegister("x1").GetValueAsUnsigned()
                    kp = fr.FindRegister("x3").GetValueAsUnsigned()
                    kl = fr.FindRegister("x4").GetValueAsUnsigned() & 0xFFFFFFFF

                if alg == 0 and kp and kl == 32:
                    e = lldb.SBError()
                    kb = proc.ReadMemory(kp, kl, e)
                    if e.Success() and kb and kb.hex() not in seen:
                        khex = kb.hex()
                        seen.add(khex)
                        candidates.append(khex)
                        # NEVER print raw key hex to stdout! Only report verified DB names.
                        hits = {rel: khex for rel, pg in dbs if hmac_ok(kb, pg)}
                        if hits:
                            confirmed.update(hits)
                            print(f"HMAC_VERIFIED_COUNT={len(confirmed)} NEW={sorted(hits.keys())}", flush=True)

            has_contact = "contact/contact.db" in confirmed
            matched_msgs = msg_shards & set(confirmed.keys())
            if has_contact and len(matched_msgs) >= 1:
                if msg_shards <= set(confirmed.keys()):
                    print("ALL_SHARDS_CAPTURED", flush=True)
                    break
                if ready_since is None:
                    ready_since = time.time()
            proc.Continue()
    finally:
        try:
            proc.Detach()
        except Exception:
            pass

    if confirmed:
        write_secret(args.secret.resolve(), confirmed, candidates)
        print(f"KEY_CAPTURED VERIFIED_DBS={len(confirmed)}", flush=True)
        return 0

    print(f"CAPTURE_INCOMPLETE CANDIDATES={len(candidates)}", flush=True)
    return 4


if __name__ == "__main__":
    raise SystemExit(main())
