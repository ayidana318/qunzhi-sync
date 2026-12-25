"""Unified Cross-Platform (Windows + macOS) WeChat 4.x Group Chat Exporter CLI."""

from __future__ import annotations

import argparse
import csv
from datetime import datetime, timedelta
import hashlib
import json
import os
from pathlib import Path
import platform
import sys

from build_html_report import build_report
from wechat_db import (
    BJT,
    audit_group,
    discover_db_roots,
    export_rows,
    group_candidates,
    load_contacts,
    load_keystore,
    message_shards,
    normalize,
    sanitize_filename,
    verify_database,
)


FIELDS = ["时间", "发送者", "消息类型", "内容", "原始内容", "类型代码", "数据库分片", "记录ID", "服务器ID"]
SKILL_ROOT = Path(__file__).resolve().parent.parent


def get_data_home() -> Path:
    env_home = os.environ.get("WECHAT_EXPORTER_HOME")
    if env_home:
        return Path(env_home).expanduser().resolve()
    return (Path.home() / ".wechat-chat-exporter").resolve()


DEFAULT_SECRET = get_data_home() / "capture" / "captured_keys.json"
FALLBACK_SECRET = SKILL_ROOT / ".private" / "capture" / "captured_keys.json"


def configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="backslashreplace")


def parse_boundary(value: str | None, end_of_day: bool = False) -> int | None:
    if not value:
        return None
    moment = datetime.fromisoformat(value)
    if len(value) == 10 and end_of_day:
        moment = moment.replace(hour=23, minute=59, second=59)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=BJT)
    return int(moment.timestamp())


def time_window(args) -> tuple[int | None, int | None]:
    if getattr(args, "days", None) is not None:
        now_bjt = datetime.now(tz=BJT)
        until = int(now_bjt.timestamp())
        since = int((now_bjt - timedelta(days=args.days)).timestamp())
        return since, until
    return parse_boundary(getattr(args, "since", None)), parse_boundary(getattr(args, "until", None), True)


def display_time(value: int | None) -> str:
    return datetime.fromtimestamp(value, tz=BJT).isoformat(timespec="seconds") if value else ""


def markdown_escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace("|", "\\|").replace("\r\n", "<br>").replace("\n", "<br>")


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest().upper()


def resolve_db_root(arg_root: Path | None) -> Path:
    if arg_root:
        return arg_root.resolve()
    roots = discover_db_roots()
    if not roots:
        raise RuntimeError("未在本机找到微信 4.x 数据库目录（xwechat_files/*/db_storage），请确认电脑微信已登录过。")
    return roots[0]


def resolve_secret(arg_secret: Path | None) -> Path:
    if arg_secret:
        p = arg_secret.expanduser().resolve()
        if not p.is_file():
            raise RuntimeError(f"指定的密钥文件不存在：{p}")
        return p
    for cand in (DEFAULT_SECRET, FALLBACK_SECRET):
        if cand.is_file():
            return cand.resolve()
    raise RuntimeError(f"尚未捕获本机微信数据库密钥（未找到 {DEFAULT_SECRET}），请先按当前系统流程抓一次密钥。")


def temp_dir_for(args) -> Path:
    return (getattr(args, "temp_dir", None) or (get_data_home() / "temp")).resolve()


def add_common(subparser, include_target: bool = False) -> None:
    subparser.add_argument("--db-root", type=Path, help="Optional db_storage path; auto-detected if omitted")
    subparser.add_argument("--secret", type=Path, help="Optional captured_keys.json path; uses .private/capture/captured_keys.json if omitted")
    subparser.add_argument("--temp-dir", type=Path)
    if include_target:
        subparser.add_argument("--target", required=True, help="微信群名称（或 @chatroom ID）")
        subparser.add_argument("--days", type=float, help="导出最近 N 天，例如 --days 7")
        subparser.add_argument("--since", help="起始日期（北京时间），例如 2026-12-04")
        subparser.add_argument("--until", help="结束日期（北京时间），例如 2026-12-14")


def command_discover(_args) -> int:
    print(f"PLATFORM={sys.platform}")
    print(f"ARCH={platform.machine()}")
    print(f"PYTHON={sys.executable}")
    secret_exists = DEFAULT_SECRET.is_file() or FALLBACK_SECRET.is_file()
    print(f"DEFAULT_SECRET_EXISTS={secret_exists}")
    print(f"DATA_HOME={get_data_home()}")
    roots = discover_db_roots()
    if not roots:
        print("NO_DB_ROOT_FOUND")
        return 2
    for index, root in enumerate(roots, 1):
        shards = message_shards(root)
        total = sum(path.stat().st_size for path in shards)
        print(f"CANDIDATE_{index}={root}")
        print(f"CANDIDATE_{index}_SHARDS={len(shards)}")
        print(f"CANDIDATE_{index}_MESSAGE_BYTES={total}")
    return 0


def command_verify(args) -> int:
    db_root = resolve_db_root(args.db_root)
    ks = load_keystore(resolve_secret(args.secret))
    targets = [db_root / "contact" / "contact.db", db_root / "session" / "session.db", *message_shards(db_root)]
    matched = 0
    contact_ok = False
    msg_ok = 0
    for path in targets:
        if not path.is_file():
            continue
        ok = verify_database(path, ks)
        matched += int(ok)
        if path.name == "contact.db" and ok:
            contact_ok = True
        if path.name.startswith("message_") and ok:
            msg_ok += 1
        print(f"{'OK' if ok else 'FAIL'}={path.name}")
    print(f"DB_ROOT={db_root}")
    print(f"VERIFIED_DATABASES={matched}")
    return 0 if (contact_ok and msg_ok >= 1) else 3


def command_list_groups(args) -> int:
    db_root = resolve_db_root(args.db_root)
    ks = load_keystore(resolve_secret(args.secret))
    _names, rooms, _rnicks = load_contacts(db_root, temp_dir_for(args), ks)
    query = getattr(args, "query", None)
    if query:
        cands = group_candidates(rooms, query)[:25]
        print(f"MATCHED_GROUPS={len(cands)}")
        for score, disp, uname in cands:
            print(f"GROUP score={score} id={uname} name={disp}")
    else:
        named = sorted([(disp, uname) for uname, disp in rooms if disp], key=lambda x: x[0])
        print(f"TOTAL_NAMED_GROUPS={len(named)}")
        for disp, uname in named[:80]:
            print(f"GROUP id={uname} name={disp}")
    return 0


def locate_group(db_root: Path, temp_dir: Path, ks, target: str):
    names, rooms, room_nicks = load_contacts(db_root, temp_dir, ks)
    if target.endswith("@chatroom"):
        for u, disp in rooms:
            if u == target:
                return names, room_nicks, u, (disp or u)
    exact = [(u, name) for u, name in rooms if name and normalize(name) == normalize(target)]
    if len(exact) == 1:
        chatroom, display = exact[0]
        return names, room_nicks, chatroom, display
    candidates = group_candidates(rooms, target)[:12]
    # If there is a single unambiguous top candidate with substring match and no close runner-up, check if exact normalized
    print(f"EXACT_MATCHES={len(exact)}")
    for score, display, uname in candidates:
        print(f"CANDIDATE score={score} id={uname} name={display}")
    print("USER_SELECTION_REQUIRED")
    return None


def command_audit(args) -> int:
    db_root = resolve_db_root(args.db_root)
    ks = load_keystore(resolve_secret(args.secret))
    located = locate_group(db_root, temp_dir_for(args), ks, args.target)
    if located is None:
        return 4
    _names, _rnicks, chatroom, display = located
    since, until = time_window(args)
    result = audit_group(db_root, temp_dir_for(args), ks, chatroom, since, until)
    print(f"MATCHED_GROUP={display}")
    print(f"CHATROOM_ID={chatroom}")
    print(f"ESTIMATED_ROWS={result['rows']}")
    print(f"FIRST_MESSAGE={display_time(result['first'])}")
    print(f"LAST_MESSAGE={display_time(result['last'])}")
    print(f"SHARDS={json.dumps(result['shards'], ensure_ascii=False)}")
    return 0


def command_export(args) -> int:
    db_root = resolve_db_root(args.db_root)
    ks = load_keystore(resolve_secret(args.secret))
    located = locate_group(db_root, temp_dir_for(args), ks, args.target)
    if located is None:
        return 4
    names, room_nicks_all, chatroom, display = located
    since, until = time_window(args)

    if args.expected_count is not None and not args.sender:
        audit = audit_group(db_root, temp_dir_for(args), ks, chatroom, since, until)
        if audit["rows"] != args.expected_count:
            print(f"COUNT_CHANGED expected={args.expected_count} current={audit['rows']}")
            print("RECONFIRM_REQUIRED")
            return 5

    rows = export_rows(
        db_root,
        temp_dir_for(args),
        ks,
        chatroom,
        names,
        room_nicks_all.get(chatroom, {}),
        since,
        until,
        sender_filter=args.sender,
    )
    for row in rows:
        row.pop("_ts", None)

    output_root = (args.output_dir or (Path.cwd() / "微信导出结果")).resolve()
    stamp = datetime.now(tz=BJT).strftime("%Y%m%d-%H%M%S")
    suffix_tag = f"_仅{sanitize_filename(args.sender)}" if args.sender else ""
    folder = output_root / f"{sanitize_filename(display)}{suffix_tag}_{stamp}"
    folder.mkdir(parents=True, exist_ok=True)
    stem = sanitize_filename(display) + suffix_tag
    csv_path = folder / f"{stem}.csv"
    markdown_path = folder / f"{stem}.md"
    html_path = folder / f"{stem}.html"
    manifest_path = folder / "manifest.json"

    with csv_path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=FIELDS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)

    with markdown_path.open("w", encoding="utf-8", newline="\n") as handle:
        title_label = f"{display}（筛选发言人：{args.sender}）" if args.sender else display
        handle.write(f"# {title_label}：本地聊天记录\n\n")
        handle.write(f"- 消息记录数：{len(rows)}\n")
        handle.write(f"- 起始时间（北京时间）：{rows[0]['时间'] if rows else '无'}\n")
        handle.write(f"- 截止时间（北京时间）：{rows[-1]['时间'] if rows else '无'}\n")
        handle.write("- 说明：已包含实时 WAL 提交消息；图片、语音、视频以类型占位展示。\n\n")
        current_day = None
        for row in rows:
            day = str(row["时间"])[:10]
            if day != current_day:
                handle.write(f"## {day}\n\n| 时间 | 发送者 | 类型 | 内容 |\n|---|---|---|---|\n")
                current_day = day
            handle.write(
                f"| {str(row['时间'])[11:19]} | {markdown_escape(str(row['发送者']))} | "
                f"{markdown_escape(str(row['消息类型']))} | {markdown_escape(str(row['内容']))} |\n"
            )

    build_report(csv_path, html_path, display, args.summary_json)
    manifest = {
        "group": display,
        "chatroom_id": chatroom,
        "sender_filter": args.sender or "",
        "rows": len(rows),
        "first": rows[0]["时间"] if rows else "",
        "last": rows[-1]["时间"] if rows else "",
        "files": {
            p.name: {"bytes": p.stat().st_size, "sha256": file_sha256(p)}
            for p in (csv_path, markdown_path, html_path)
        },
    }
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"EXPORTED_GROUP={display}")
    print(f"EXPORTED_ROWS={len(rows)}")
    print(f"OUTPUT_FOLDER={folder}")
    print(f"CSV={csv_path}")
    print(f"MARKDOWN={markdown_path}")
    print(f"HTML={html_path}")
    print(f"MANIFEST={manifest_path}")
    return 0


def main() -> int:
    configure_stdio()
    parser = argparse.ArgumentParser(description="Windows & macOS WeChat 4.x Local Chat Exporter")
    commands = parser.add_subparsers(dest="command", required=True)

    p_disc = commands.add_parser("discover")
    p_disc.set_defaults(handler=command_discover)

    p_ver = commands.add_parser("verify")
    add_common(p_ver)
    p_ver.set_defaults(handler=command_verify)

    p_list = commands.add_parser("list-groups")
    add_common(p_list)
    p_list.add_argument("--query", help="模糊搜索群名关键词")
    p_list.set_defaults(handler=command_list_groups)

    p_aud = commands.add_parser("audit")
    add_common(p_aud, include_target=True)
    p_aud.set_defaults(handler=command_audit)

    p_exp = commands.add_parser("export")
    add_common(p_exp, include_target=True)
    p_exp.add_argument("--expected-count", type=int, help="Optional row count check from audit")
    p_exp.add_argument("--sender", help="可选：只导出指定成员（如 树林）的发言")
    p_exp.add_argument("--output-dir", type=Path, help="输出目录（默认 ./微信导出结果）")
    p_exp.add_argument("--summary-json", type=Path)
    p_exp.set_defaults(handler=command_export)

    args = parser.parse_args()
    try:
        return args.handler(args)
    except Exception as error:
        print(f"ERROR={type(error).__name__}: {error}")
        return 10


if __name__ == "__main__":
    raise SystemExit(main())
