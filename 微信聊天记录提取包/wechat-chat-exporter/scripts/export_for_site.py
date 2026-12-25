"""把「微信聊天记录提取包」的导出结果，做成「群管家-打开即用.html」可自动上传的同步包。

只读取微信本地数据库和本机已有的明文图片/视频缓存，绝不改动微信原库、不代发消息。
原始导出文件仍然保留在 --raw-dir，同步包单独放 --site-dir，供网页「同步文件夹」自动读取。

用法示例：
  python export_for_site.py --target "AI 营学习第 16 小组" --days 7
  python export_for_site.py --target "43994663773@chatroom" --days 3 --site-dir "D:/12月/群管家同步包"
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from datetime import datetime

SCRIPT_DIR = Path(__file__).resolve().parent
EXPORT = SCRIPT_DIR / "export_wechat.py"
sys.path.insert(0, str(SCRIPT_DIR))
from wechat_db import discover_db_roots  # noqa: E402

MAX_MEDIA = 60                    # 与网站「每天最多 60 个附件」一致
MAX_TOTAL = 100 * 1024 * 1024    # 与网站「合计不超过 100 MB」一致
MAX_IMAGE = 5 * 1024 * 1024
MAX_VIDEO = 20 * 1024 * 1024
MEDIA_NAME = re.compile(r"^[0-9]{4}\.(?:jpg|png|webp|mp4|webm)$")


def out(key, value):
    print(f"{key}={value}")


def db_usable(root: Path) -> bool:
    """用本机已保存的密钥验证这个账号目录能否读取，全程不输出密钥内容。"""
    done = subprocess.run([sys.executable, str(EXPORT), "verify", "--db-root", str(root)],
                          capture_output=True, text=True, encoding="utf-8", errors="replace")
    return done.returncode == 0 and "OK=contact.db" in done.stdout


def find_db_root(explicit: str | None) -> Path:
    if explicit:
        return Path(explicit).resolve()
    roots = list(discover_db_roots())
    # 电脑微信装在非标准目录时，补扫常见位置。
    for base in ("D:/聊天/xwechat_files", "D:/xwechat_files", "C:/xwechat_files",
                 str(Path.home() / "Documents" / "xwechat_files")):
        p = Path(base)
        if p.is_dir():
            for root in sorted(p.glob("*/db_storage"), key=lambda x: x.stat().st_mtime, reverse=True):
                if (root / "contact" / "contact.db").is_file() and (root / "message").is_dir():
                    roots.append(root.resolve())
    seen = set()
    for root in roots:
        key = str(root).lower()
        if key in seen:
            continue
        seen.add(key)
        if db_usable(root):
            return root
    raise RuntimeError("未找到可用密钥对应的微信账号目录，请用 --db-root 指定 db_storage 路径")


def run_export(args, db_root: Path, raw_dir: Path) -> tuple[Path, Path]:
    cmd = [sys.executable, str(EXPORT), "export", "--target", args.target,
           "--db-root", str(db_root), "--output-dir", str(raw_dir)]
    for flag, value in (("--days", args.days), ("--since", args.since),
                        ("--until", args.until), ("--sender", args.sender)):
        if value:
            cmd += [flag, str(value)]
    done = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if done.returncode != 0:
        raise RuntimeError((done.stderr or done.stdout).strip().splitlines()[-1] if (done.stderr or done.stdout) else "导出失败")
    info = {}
    for line in done.stdout.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            info[k] = v
    folder = Path(info.get("OUTPUT_FOLDER", ""))
    csvs = sorted(folder.glob("*.csv"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not csvs or not (folder / "manifest.json").is_file():
        raise RuntimeError("导出结果不完整，缺少 CSV 或 manifest.json")
    return csvs[0], folder / "manifest.json"


def clean_name(value: str, limit: int = 24) -> str:
    return re.sub(r"[:：\r\n\u2028\u2029]", " ", str(value or "")).strip()[:limit]


def clean_text(value: str) -> str:
    return re.sub(r"[\u2028\u2029]", " ", str(value or "")).strip()[:2000]


def stamp(value: str) -> int:
    try:
        return int(datetime.fromisoformat(value).timestamp())
    except (ValueError, TypeError):
        return 0


def jpeg_ok(path: Path) -> bool:
    try:
        with path.open("rb") as f:
            head = f.read(3)
            f.seek(-2, 2)
            return head == b"\xff\xd8\xff" and f.read(2) == b"\xff\xd9"
    except (OSError, ValueError):
        return False


def mp4_ok(path: Path) -> bool:
    try:
        with path.open("rb") as f:
            head = f.read(16)
        return head[4:8] == b"ftyp" and head[8:12] in (
            b"isom", b"iso2", b"iso4", b"iso6", b"mp41", b"mp42", b"avc1",
            b"M4V ", b"dash", b"MSNV", b"F4V ", b"cmfc", b"cmfs")
    except OSError:
        return False


def media_candidates(wechat_root: Path, chat_hash: str):
    """收集本机已缓存的明文照片与视频，附一个用于就近匹配消息的时间。"""
    photos, videos = [], []
    for thumb in wechat_root.glob(f"cache/*/Message/{chat_hash}/Thumb/*_thumb.jpg"):
        parts = thumb.stem.split("_")
        if len(parts) < 2 or not parts[0].isdigit() or not parts[1].isdigit():
            continue
        if jpeg_ok(thumb) and thumb.stat().st_size <= MAX_IMAGE:
            photos.append((int(parts[1]), thumb))
    for video in list(wechat_root.glob("msg/video/*/*.mp4")) + \
            list(wechat_root.glob(f"msg/attach/{chat_hash}/*/Rec/*/V/*.mp4")):
        if video.stat().st_size <= MAX_VIDEO and mp4_ok(video):
            videos.append((int(video.stat().st_mtime), video, video.stem))
    return sorted(photos), sorted(videos)


def pair_by_time(rows, code, candidates):
    """本机明文缓存与消息按时间就近一对一关联，精确 md5 命中记为 0 差。"""
    msgs = [(stamp(r["时间"]), id(r), r) for r in rows if r["类型代码"] == code]
    combos = []
    for mi, (ts, rid, row) in enumerate(msgs):
        if not ts:
            continue
        keys = set(re.findall(r'(?:newmd5|rawmd5|md5)="([0-9a-f]{32})"', row.get("原始内容") or ""))
        for ci, cand in enumerate(candidates):
            delta = 0 if len(cand) > 2 and cand[2] in keys else abs(ts - cand[0])
            combos.append((delta, mi, ci))
    combos.sort()
    used, found = set(), {}
    for _, mi, ci in combos:
        if ci in used or msgs[mi][1] in found:
            continue
        used.add(ci)
        found[msgs[mi][1]] = candidates[ci][1]
    return found


def attach_photos(rows, photos):
    return pair_by_time(rows, "3", photos)


def attach_videos(rows, videos):
    return pair_by_time(rows, "43", videos)


def build(args):
    db_root = find_db_root(args.db_root)
    raw_dir = Path(args.raw_dir).resolve()
    site_dir = Path(args.site_dir).resolve()
    raw_dir.mkdir(parents=True, exist_ok=True)
    site_dir.mkdir(parents=True, exist_ok=True)
    out("DB_ROOT", db_root)

    csv_path, manifest_path = run_export(args, db_root, raw_dir)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    chat = str(manifest.get("chatroom_id") or "").strip()
    group = re.sub(r"[\r\n\u2028\u2029]", " ", str(manifest.get("group") or "").strip())[:128]
    if not chat:
        chat = group
    with csv_path.open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    out("EXPORTED_ROWS", len(rows))
    out("GROUP", group)

    matched = {}
    if not args.no_media:
        wechat_root = db_root.parent
        chat_hash = hashlib.md5(chat.encode("utf-8")).hexdigest()
        photos, videos = media_candidates(wechat_root, chat_hash)
        matched.update(attach_photos(rows, photos))
        matched.update(attach_videos(rows, videos))
        out("MEDIA_CANDIDATES", f"{len(photos)} 张照片 / {len(videos)} 个视频")
        out("MEDIA_MATCHED", len(matched))

    # 网站按天导入，优先保留最新消息的照片和视频，并遵守网站的容量上限。
    order = sorted((r for r in rows if id(r) in matched), key=lambda r: r["时间"], reverse=True)
    kept, total = set(), 0
    for row in order:
        path = matched[id(row)]
        size = path.stat().st_size
        if len(kept) >= MAX_MEDIA or total + size > MAX_TOTAL:
            continue
        kept.add(id(row))
        total += size

    media_dir = site_dir / "media"
    if media_dir.is_dir():
        for old in media_dir.iterdir():
            if old.is_file() and MEDIA_NAME.match(old.name):
                old.unlink()
    else:
        media_dir.mkdir()
    copies = {}
    for index, row in enumerate(sorted((r for r in rows if id(r) in kept), key=lambda r: r["时间"]), 1):
        src = matched[id(row)]
        ext = src.suffix.lower()
        name = f"{index:04d}{ext}"
        dst = media_dir / name
        shutil.copyfile(src, dst)
        copies[id(row)] = "media/" + name

    messages = []
    for row in rows:
        text = clean_text(row.get("内容"))
        sender = clean_name(row.get("发送者"))
        when = str(row.get("时间") or "").strip()
        if not text or not sender or not when:
            continue
        if "T" not in when:
            when = when.replace(" ", "T") + "+08:00"
        msg = {"chat": chat, "chat_name": group, "time": when,
               "sender_name": sender, "text": text}
        if str(row.get("类型代码")) == "10000" or text.startswith("[系统消息]"):
            msg["kind"] = "system"
        if id(row) in copies:
            msg["attachments"] = [copies[id(row)]]
        messages.append(msg)

    site_json = site_dir / "群管家同步.json"
    site_json.write_text(json.dumps(messages, ensure_ascii=False, indent=1), encoding="utf-8")
    out("SITE_JSON", site_json)
    out("SITE_MESSAGES", len(messages))
    out("SITE_ATTACHMENTS", len(copies))
    dates = sorted({str(r.get("时间") or "")[:10] for r in rows if id(r) in copies})
    out("MEDIA_DATES", ",".join(d for d in dates if d))
    out("SITE_DIR", site_dir)
    out("DONE", "可在网页点「同步文件夹」选择此目录，聊天记录与照片视频会一起自动上传")


def main() -> int:
    parser = argparse.ArgumentParser(description="生成群管家网页可自动上传的聊天记录同步包（含照片/视频附件）")
    parser.add_argument("--target", help="微信群名称或 @chatroom ID")
    parser.add_argument("--days", type=float, help="导出最近 N 天，例如 --days 7")
    parser.add_argument("--since", help="起始日期 YYYY-MM-DD")
    parser.add_argument("--until", help="结束日期 YYYY-MM-DD")
    parser.add_argument("--sender", help="只导出某位群成员的发言")
    parser.add_argument("--db-root", help="微信 db_storage 路径，默认自动探测")
    parser.add_argument("--raw-dir", default="D:/12月/微信导出结果", help="原始导出文件目录")
    parser.add_argument("--site-dir", default="D:/12月/群管家同步包", help="网站同步包目录")
    parser.add_argument("--no-media", action="store_true", help="不同步照片和视频，只生成聊天记录")
    args = parser.parse_args()
    if not args.target:
        parser.error("请用 --target 指定微信群名，例如：--target \"AI 营学习第 16 小组\"")
    if not (args.days or args.since or args.until):
        args.days = 7
    try:
        build(args)
    except Exception as e:
        print("ERROR=" + str(e))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
