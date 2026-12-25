"""Cross-platform (Windows & macOS) WeChat 4.x SQLCipher4 read-only reader with WAL overlay."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone, timedelta
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import sqlite3
import struct
import sys
import tempfile
import unicodedata
import xml.etree.ElementTree as ET

from Crypto.Cipher import AES

try:
    import zstandard
except ImportError:
    zstandard = None


PAGE = 4096
SALT = 16
RESERVE = 80
IV = 16
HMAC_SIZE = 64
SQLITE_HEADER = b"SQLite format 3\x00"
BJT = timezone(timedelta(hours=8))

TYPE_NAMES = {
    1: "文本",
    3: "图片",
    34: "语音",
    37: "好友请求",
    42: "名片",
    43: "视频",
    47: "表情",
    48: "位置",
    49: "应用消息/文件/链接/引用",
    50: "通话",
    53: "通话",
    10000: "系统消息",
}


def normalize(value: str) -> str:
    value = unicodedata.normalize("NFKC", value or "").casefold()
    return "".join(ch for ch in value if ch.isalnum())


def clean_text(value: str) -> str:
    value = unicodedata.normalize("NFC", value or "")
    return "".join(ch for ch in value if ch in "\n\r\t" or ord(ch) >= 32).strip()


class KeyStore:
    """Holds either Windows PBKDF2 master keys, macOS direct 32-byte AES page keys, or both."""

    def __init__(self, master_keys: list[bytes], direct_keys: list[bytes], per_db_direct: dict[str, bytes]):
        self.master_keys = master_keys
        self.direct_keys = direct_keys
        self.per_db_direct = per_db_direct


def _is_hex64(val: object) -> bool:
    if not isinstance(val, str) or len(val.strip()) != 64:
        return False
    try:
        bytes.fromhex(val.strip())
        return True
    except ValueError:
        return False


def load_keystore(secret_path: Path) -> KeyStore:
    secret = json.loads(secret_path.read_text(encoding="utf-8-sig"))
    masters: list[bytes] = []
    directs: list[bytes] = []
    per_db: dict[str, bytes] = {}

    if isinstance(secret, dict):
        # Windows format: {"db_keys": ["64hex", ...]} or {"db_key": "64hex"}
        raw_masters = secret.get("db_keys") or ([secret["db_key"]] if "db_key" in secret else [])
        for v in raw_masters:
            if _is_hex64(v):
                b = bytes.fromhex(v.strip())
                if b not in masters:
                    masters.append(b)

        # macOS / merged format: {"contact/contact.db": "64hex" or {"enc_key": "64hex"}, "candidates": [...]}
        for k, v in secret.items():
            if k in ("db_keys", "db_key", "captured_at_unix", "pid", "__mode__"):
                continue
            hex_val = v.get("enc_key") if isinstance(v, dict) else v
            if _is_hex64(hex_val):
                b = bytes.fromhex(hex_val.strip())
                norm_k = k.replace("\\", "/").lstrip("/")
                per_db[norm_k] = b
                per_db[Path(norm_k).name] = b
                if b not in directs:
                    directs.append(b)
        for cand in secret.get("candidates", []):
            if _is_hex64(cand):
                b = bytes.fromhex(cand.strip())
                if b not in directs:
                    directs.append(b)
    elif isinstance(secret, list):
        for item in secret:
            if _is_hex64(item):
                b = bytes.fromhex(item.strip())
                if b not in directs:
                    directs.append(b)
                if b not in masters:
                    masters.append(b)

    if not masters and not directs:
        raise RuntimeError("密钥文件中未找到有效的 64 位十六进制密钥，请重新执行抓密钥步骤。")
    return KeyStore(masters, directs, per_db)


def _page1_hmac_matches(aes_key: bytes, page1: bytes) -> bool:
    salt = page1[:SALT]
    mac_salt = bytes(v ^ 0x3A for v in salt)
    mac_key = hashlib.pbkdf2_hmac("sha512", aes_key, mac_salt, 2, dklen=32)
    digest = hmac.new(mac_key, page1[SALT : PAGE - RESERVE + IV], hashlib.sha512)
    digest.update(struct.pack("<I", 1))
    return hmac.compare_digest(digest.digest(), page1[PAGE - HMAC_SIZE : PAGE])


def encryption_key_for(path: Path, ks: KeyStore) -> bytes:
    with path.open("rb") as handle:
        page1 = handle.read(PAGE)
    if len(page1) != PAGE:
        raise RuntimeError(f"数据库首页不完整: {path.name}")

    # 1. Try per-DB direct AES key first (fast O(1) on macOS)
    rel_hint = f"{path.parent.name}/{path.name}"
    for hint in (rel_hint, path.name):
        cand = ks.per_db_direct.get(hint)
        if cand and _page1_hmac_matches(cand, page1):
            return cand

    # 2. Try any other direct 32-byte AES keys (macOS CommonCrypto keys)
    for dkey in ks.direct_keys:
        if _page1_hmac_matches(dkey, page1):
            return dkey

    # 3. Try deriving from Windows master keys (PBKDF2-HMAC-SHA512, 256000 iters)
    salt = page1[:SALT]
    for master in ks.master_keys:
        derived = hashlib.pbkdf2_hmac("sha512", master, salt, 256000, dklen=32)
        if _page1_hmac_matches(derived, page1):
            return derived

    raise RuntimeError(f"当前密钥无法通过 {path.name} 的首页 HMAC 校验（可能微信已重登换盐，需重抓密钥）")


def verify_database(path: Path, ks: KeyStore) -> bool:
    try:
        encryption_key_for(path, ks)
        return True
    except Exception:
        return False


def _wal_checksum(data: bytes, seed: tuple[int, int] = (0, 0), endian: str = "<") -> tuple[int, int]:
    a, b = seed
    for x, y in struct.iter_unpack(endian + "II", data):
        a = (a + x + b) & 0xFFFFFFFF
        b = (b + y + a) & 0xFFFFFFFF
    return a, b


@contextmanager
def open_decrypted(path: Path, temp_dir: Path, ks: KeyStore):
    """Decrypt SQLCipher4 DB + validated committed WAL frames into an ephemeral read-only file."""
    path = Path(path)
    wal = Path(str(path) + "-wal")

    def stamp():
        return [(p.stat().st_size, p.stat().st_mtime_ns) if p.exists() else None for p in (path, wal)]

    base = b""
    wbytes = b""
    for _ in range(4):
        before = stamp()
        base = path.read_bytes()
        wbytes = wal.read_bytes() if wal.exists() else b""
        if stamp() == before:
            break

    if len(base) < PAGE or len(base) % PAGE != 0:
        raise RuntimeError(f"加密数据库大小异常: {path.name}")

    key = encryption_key_for(path, ks)
    mac_salt = bytes(x ^ 0x3A for x in base[:SALT])
    mac_key = hashlib.pbkdf2_hmac("sha512", key, mac_salt, 2, dklen=32)

    frames: list[tuple[int, bytes]] = []
    commit = 0
    total_pages = len(base) // PAGE

    if len(wbytes) >= 32:
        magic, _ver, ps, _seq, s1, s2, c1, c2 = struct.unpack(">8I", wbytes[:32])
        if magic in (0x377F0682, 0x377F0683) and ps == PAGE:
            endian = "<" if magic == 0x377F0682 else ">"
            cs = _wal_checksum(wbytes[:24], endian=endian)
            if cs == (c1, c2):
                step = 24 + PAGE
                for pos in range(32, len(wbytes) - step + 1, step):
                    hdr = wbytes[pos : pos + 24]
                    pg, dbsize, fs1, fs2, fc1, fc2 = struct.unpack(">6I", hdr)
                    if (fs1, fs2) != (s1, s2):
                        break
                    page = wbytes[pos + 24 : pos + 24 + PAGE]
                    next_cs = _wal_checksum(hdr[:8] + page, cs, endian)
                    if next_cs != (fc1, fc2):
                        break
                    cs = next_cs
                    frames.append((pg, page))
                    if dbsize:
                        commit = len(frames)
                        total_pages = dbsize

    overlay = dict(frames[:commit])

    def decode_page(page: bytes, pg_num: int) -> bytes:
        start = SALT if pg_num == 1 else 0
        digest = hmac.new(
            mac_key,
            page[start : PAGE - RESERVE + IV] + struct.pack("<I", pg_num),
            hashlib.sha512,
        ).digest()
        if not hmac.compare_digest(digest, page[PAGE - HMAC_SIZE : PAGE]):
            raise RuntimeError(f"{path.name} 第 {pg_num} 页 HMAC 校验失败")
        clear = AES.new(key, AES.MODE_CBC, page[PAGE - RESERVE : PAGE - RESERVE + IV]).decrypt(
            page[start : PAGE - RESERVE]
        )
        return (SQLITE_HEADER if pg_num == 1 else b"") + clear + (b"\x00" * RESERVE)

    temp_dir.mkdir(parents=True, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(prefix="wx_ro_", suffix=".db", dir=temp_dir, delete=False)
    temp_path = Path(handle.name)
    connection: sqlite3.Connection | None = None
    try:
        with handle:
            for pg in range(1, total_pages + 1):
                raw_pg = overlay.get(pg, base[(pg - 1) * PAGE : pg * PAGE])
                handle.write(decode_page(raw_pg, pg))
        connection = sqlite3.connect(f"{temp_path.resolve().as_uri()}?mode=ro&immutable=1", uri=True)
        connection.execute("PRAGMA query_only=ON")
        connection.text_factory = lambda val: val.decode("utf-8", "replace") if isinstance(val, (bytes, bytearray)) else str(val)
        yield connection
    finally:
        if connection is not None:
            connection.close()
        for cand in (temp_path, Path(str(temp_path) + "-wal"), Path(str(temp_path) + "-shm")):
            cand.unlink(missing_ok=True)


def discover_db_roots() -> list[Path]:
    """Auto-discover WeChat 4.x db_storage directories across Windows and macOS."""
    candidates: set[Path] = set()
    home = Path.home()

    bases: list[Path] = [
        # macOS App Store / direct WeChat 4.x container path
        home / "Library" / "Containers" / "com.tencent.xinWeChat" / "Data" / "Documents" / "xwechat_files",
        # Windows default user paths
        home / "Documents" / "xwechat_files",
        home / "xwechat_files",
    ]
    if sys.platform == "win32":
        for letter in "CDEFGHIJ":
            drive = Path(f"{letter}:/")
            if drive.exists():
                bases.append(drive / "xwechat_files")
                bases.append(drive / "WeChat Files" / "xwechat_files")

    for base in bases:
        if not base.is_dir():
            continue
        for root in base.glob("*/db_storage"):
            if (root / "contact" / "contact.db").is_file() and (root / "message").is_dir():
                candidates.add(root.resolve())

    return sorted(
        candidates,
        key=lambda p: sum(item.stat().st_size for item in (p / "message").glob("message_[0-9]*.db")),
        reverse=True,
    )


def message_shards(db_root: Path) -> list[Path]:
    pattern = re.compile(r"^message_(\d+)\.db$")
    items = []
    for path in (db_root / "message").glob("message_*.db"):
        m = pattern.match(path.name)
        if m:
            items.append((int(m.group(1)), path))
    return [path for _, path in sorted(items)]


def _parse_proto_fields(blob: bytes) -> list[tuple[int, int, object]]:
    i = 0
    out = []

    def read_varint() -> int:
        nonlocal i
        n = s = 0
        while i < len(blob):
            v = blob[i]
            i += 1
            n |= (v & 0x7F) << s
            if v < 0x80:
                return n
            s += 7
            if s > 70:
                raise ValueError("varint too long")
        raise ValueError("truncated varint")

    while i < len(blob):
        tag = read_varint()
        field_no, wire = tag >> 3, tag & 7
        if not field_no:
            break
        if wire == 0:
            val = read_varint()
        elif wire == 2:
            ln = read_varint()
            val = blob[i : i + ln]
            i += ln
            if i > len(blob):
                raise ValueError("truncated bytes")
        elif wire in (1, 5):
            ln = 8 if wire == 1 else 4
            val = blob[i : i + ln]
            i += ln
        else:
            break
        out.append((field_no, wire, val))
    return out


def _parse_room_nicknames(ext_buffer: bytes | str | None) -> dict[str, str]:
    if not ext_buffer:
        return {}
    raw = ext_buffer.encode("latin1", "ignore") if isinstance(ext_buffer, str) else bytes(ext_buffer)
    mapping: dict[str, str] = {}
    try:
        for k, w, v in _parse_proto_fields(raw):
            if k == 1 and w == 2 and isinstance(v, (bytes, bytearray)):
                sub = {sk: sv for sk, sw, sv in _parse_proto_fields(bytes(v)) if sw == 2 and isinstance(sv, (bytes, bytearray))}
                if 1 in sub and 2 in sub:
                    uid = sub[1].decode("utf-8", "replace").strip()
                    rnick = clean_text(sub[2].decode("utf-8", "replace"))
                    if uid and rnick:
                        mapping[uid] = rnick
    except Exception:
        pass
    return mapping


def load_contacts(
    db_root: Path, temp_dir: Path, ks: KeyStore
) -> tuple[dict[str, str], list[tuple[str, str]], dict[str, dict[str, str]]]:
    room_nick_map: dict[str, dict[str, str]] = {}
    with open_decrypted(db_root / "contact" / "contact.db", temp_dir, ks) as contact:
        rows = contact.execute("SELECT username, nick_name, remark FROM contact").fetchall()
        tables = {r[0] for r in contact.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        if "chat_room" in tables:
            try:
                for cr_user, ext_buf in contact.execute("SELECT username, CAST(ext_buffer AS BLOB) FROM chat_room").fetchall():
                    if cr_user:
                        room_nick_map[str(cr_user)] = _parse_room_nicknames(ext_buf)
            except Exception:
                pass

    name_map = {str(u): clean_text(str(r or n or u)) for u, n, r in rows if u}
    rooms = [
        (str(u), clean_text(str(r or n or "")))
        for u, n, r in rows
        if isinstance(u, str) and u.endswith("@chatroom")
    ]
    return name_map, rooms, room_nick_map


def group_candidates(rooms: list[tuple[str, str]], target: str) -> list[tuple[int, str, str]]:
    wanted = normalize(target)
    tokens = [tok for tok in re.split(r"[\s,，:：|｜\-—_]+", target.casefold()) if len(normalize(tok)) >= 1]
    candidates = []
    for username, display in rooms:
        compact = normalize(display)
        if not compact:
            continue
        score = 100 if compact == wanted else 0
        score += sum(12 for tok in tokens if normalize(tok) and normalize(tok) in compact)
        if wanted and (wanted in compact or compact in wanted):
            score += 35
        if score > 0:
            candidates.append((score, display, username))
    return sorted(candidates, key=lambda item: (-item[0], item[1]))


def exact_group(rooms: list[tuple[str, str]], target: str) -> tuple[str, str]:
    if target.endswith("@chatroom"):
        for u, name in rooms:
            if u == target:
                return u, name or u
    matches = [(u, name) for u, name in rooms if name and normalize(name) == normalize(target)]
    if len(matches) != 1:
        names = [name for _, name in matches]
        raise RuntimeError(f"未找到唯一精确匹配的群（命中 {len(matches)} 个）: {names}")
    return matches[0]


def message_table(chatroom: str) -> str:
    return "Msg_" + hashlib.md5(chatroom.encode("utf-8")).hexdigest()


def where_clause(since: int | None, until: int | None) -> tuple[str, list[int]]:
    terms, values = [], []
    if since is not None:
        terms.append("create_time >= ?")
        values.append(since)
    if until is not None:
        terms.append("create_time <= ?")
        values.append(until)
    return (" WHERE " + " AND ".join(terms) if terms else ""), values


def audit_group(db_root: Path, temp_dir: Path, ks: KeyStore, chatroom: str, since: int | None, until: int | None) -> dict:
    table = message_table(chatroom)
    clause, values = where_clause(since, until)
    total, first, last, found = 0, None, None, []
    for shard in message_shards(db_root):
        try:
            with open_decrypted(shard, temp_dir, ks) as database:
                exists = database.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
                ).fetchone()
                if not exists:
                    continue
                count, minimum, maximum = database.execute(
                    f'SELECT COUNT(*), MIN(create_time), MAX(create_time) FROM "{table}"{clause}', values
                ).fetchone()
        except Exception:
            continue
        count = int(count or 0)
        total += count
        found.append({"shard": shard.name, "rows": count})
        if minimum is not None:
            first = minimum if first is None else min(first, minimum)
        if maximum is not None:
            last = maximum if last is None else max(last, maximum)
    return {"rows": total, "first": first, "last": last, "shards": found}


def decode_content(value, compressed) -> str:
    if value is None:
        return ""
    if isinstance(value, str) and not compressed:
        return clean_text(value)
    if isinstance(value, (bytes, bytearray)):
        data = bytes(value)
        if compressed:
            if zstandard is None:
                return ""
            try:
                data = zstandard.ZstdDecompressor().decompress(data)
            except Exception:
                return ""
        return clean_text(data.decode("utf-8", "replace"))
    return clean_text(str(value))


def strip_sender_prefix(content: str, wxid: str) -> str:
    if wxid and content.startswith(wxid + ":"):
        return content[len(wxid) + 1 :].lstrip("\r\n")
    head, sep, tail = content.partition("\n")
    if sep and head.endswith(":") and ("@" in head or "_" in head or head[:-1].isalnum()):
        return tail.lstrip("\r\n")
    return content


def xml_value(content: str, paths: list[str]) -> str:
    if "<" not in content:
        return ""
    try:
        root = ET.fromstring(content[content.find("<") :])
    except ET.ParseError:
        return ""
    for path in paths:
        node = root.find(path)
        if node is not None and node.text:
            val = clean_text(node.text)
            if val:
                return val
    return ""


def display_content(message_type: int, raw: str) -> str:
    if message_type == 1:
        return raw or "[文本]"
    if message_type == 10000:
        if "<" in raw:
            t = xml_value(raw, [".//title", ".//plain", ".//content"])
            return f"[系统消息] {t}" if t else "[系统消息]"
        return raw or "[系统消息]"
    simple = {3: "[图片]", 34: "[语音]", 43: "[视频]", 47: "[表情]", 50: "[通话]", 53: "[通话]"}
    if message_type in simple:
        return simple[message_type]
    if message_type == 48:
        detail = xml_value(raw, [".//location/label", ".//location/poiname"])
        return "[位置]" + (" " + detail if detail else "")
    if message_type == 42:
        detail = xml_value(raw, [".//nickname", ".//alias"])
        return "[名片]" + (" " + detail if detail else "")
    if message_type == 49 or "<appmsg" in raw:
        app_type = xml_value(raw, [".//appmsg/type", ".//type"])
        title = xml_value(raw, [".//appmsg/title", ".//title"])
        desc = xml_value(raw, [".//appmsg/des", ".//des"])
        ref_name = xml_value(raw, [".//refermsg/displayname"])
        ref_txt = xml_value(raw, [".//refermsg/content"])
        if app_type == "57" and title:
            if ref_name or ref_txt:
                short_ref = ref_txt[:60].replace("\n", " ") if ref_txt and not ref_txt.lstrip().startswith("<") else ""
                ref_part = f"（回复 {ref_name}{': ' + short_ref if short_ref else ''}）"
                return f"{title} {ref_part}".strip()
            return title
        if app_type == "62" and title:
            return f"[拍一拍] {title}"
        if app_type == "6" and title:
            return f"[文件] {title}"
        if app_type == "19" and (title or desc):
            return f"[聊天记录] {title}: {desc}".strip(": ")
        details = " | ".join(v for v in (title, desc) if v)
        return ("[链接/引用] " + details) if details else "[应用消息]"
    label = TYPE_NAMES.get(message_type, f"类型 {message_type}")
    return f"[{label}]" + (" " + raw if raw and not raw.lstrip().startswith("<") else "")


def export_rows(
    db_root: Path,
    temp_dir: Path,
    ks: KeyStore,
    chatroom: str,
    name_map: dict[str, str],
    room_nicks: dict[str, str],
    since: int | None,
    until: int | None,
    sender_filter: str | None = None,
) -> list[dict[str, object]]:
    table = message_table(chatroom)
    clause, values = where_clause(since, until)
    wanted_sender = normalize(sender_filter) if sender_filter else ""
    results = []

    for shard in message_shards(db_root):
        try:
            with open_decrypted(shard, temp_dir, ks) as database:
                exists = database.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
                ).fetchone()
                if not exists:
                    continue
                id_to_wxid = {
                    rid: uname for rid, uname in database.execute("SELECT rowid, user_name FROM Name2Id").fetchall()
                }
                records = database.execute(
                    f'SELECT rowid, create_time, real_sender_id, local_type, CAST(message_content AS BLOB), '
                    f'WCDB_CT_message_content, server_id FROM "{table}"{clause} ORDER BY create_time, rowid',
                    values,
                ).fetchall()
        except Exception:
            continue

        for row_id, created, sender_id, local_type, content, ct_flag, server_id in records:
            message_type = int(local_type or 0) & 0xFFFFFFFF
            wxid = str(id_to_wxid.get(sender_id, "") or "")
            # Priority: Contact remark/nickname -> in-group nickname -> wxid
            contact_disp = name_map.get(wxid, "")
            room_disp = room_nicks.get(wxid, "")
            if room_disp and contact_disp and contact_disp != wxid and normalize(room_disp) != normalize(contact_disp):
                sender_disp = f"{room_disp}（{contact_disp}）"
            else:
                sender_disp = room_disp or contact_disp or wxid or "系统/本人"

            if wanted_sender:
                pool = normalize(f"{sender_disp} {contact_disp} {room_disp} {wxid}")
                if wanted_sender not in pool:
                    continue

            raw = strip_sender_prefix(decode_content(content, ct_flag), wxid)
            timestamp = datetime.fromtimestamp(int(created), tz=BJT)
            results.append(
                {
                    "时间": timestamp.isoformat(timespec="seconds"),
                    "发送者": sender_disp,
                    "消息类型": "引用回复" if (message_type != 1 and "<type>57</type>" in raw) else TYPE_NAMES.get(message_type, f"类型 {message_type}"),
                    "内容": display_content(message_type, raw),
                    "原始内容": raw,
                    "类型代码": message_type,
                    "数据库分片": shard.stem,
                    "记录ID": row_id,
                    "服务器ID": server_id or "",
                    "_ts": int(created),
                }
            )

    results.sort(key=lambda r: (r["_ts"], r["数据库分片"], r["记录ID"]))
    return results


def sanitize_filename(value: str) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", value).strip(" .")
    return cleaned[:80] or "wechat-group"
