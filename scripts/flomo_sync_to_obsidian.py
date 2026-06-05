#!/usr/bin/env python3

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request


def eprint(*args):
    print(*args, file=sys.stderr)


def read_token(token_file: str) -> str:
    if not os.path.exists(token_file):
        raise FileNotFoundError(f"token 文件不存在: {token_file}")
    with open(token_file, "r", encoding="utf-8") as f:
        token = f.read().strip()
    if not token:
        raise ValueError(f"token 文件为空: {token_file}")
    return token


def parse_tz_param(tz_param: str) -> dt.tzinfo:
    if not tz_param:
        return dt.timezone.utc
    m = re.fullmatch(r"([+-]?\d+):(\d+)", tz_param.strip())
    if not m:
        raise ValueError(f"--tz-param 格式错误，应为 H:MM 或 -H:MM，实际: {tz_param}")
    hours = int(m.group(1))
    minutes = int(m.group(2))
    sign = 1
    if hours < 0:
        sign = -1
    offset = dt.timedelta(hours=abs(hours), minutes=minutes) * sign
    return dt.timezone(offset)


def get_zoneinfo(tz_name: str):
    if not tz_name:
        return None
    try:
        from zoneinfo import ZoneInfo  # type: ignore

        return ZoneInfo(tz_name)
    except Exception:
        return None


def parse_datetime(value, assume_tz: dt.tzinfo) -> dt.datetime:
    if value is None:
        raise ValueError("datetime 为空")
    if isinstance(value, (int, float)):
        ts = float(value)
        if ts > 1e12:
            ts = ts / 1000.0
        return dt.datetime.fromtimestamp(ts, tz=dt.timezone.utc).astimezone(assume_tz)
    if not isinstance(value, str):
        raise ValueError(f"不支持的 datetime 类型: {type(value)}")
    s = value.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        d = dt.datetime.fromisoformat(s)
    except Exception:
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
            try:
                d = dt.datetime.strptime(s, fmt)
                d = d.replace(tzinfo=assume_tz)
                return d
            except Exception:
                pass
        raise
    if d.tzinfo is None:
        d = d.replace(tzinfo=assume_tz)
    return d


def format_created(d: dt.datetime, tz: dt.tzinfo) -> str:
    local = d.astimezone(tz)
    return local.strftime("%Y-%m-%d %H:%M")


def format_date_for_filename(d: dt.datetime, tz: dt.tzinfo) -> str:
    local = d.astimezone(tz)
    return local.strftime("%Y-%m-%d")


def sanitize_filename_component(s: str, max_len: int) -> str:
    s = s.strip()
    s = re.sub(r"\s+", " ", s)
    s = s.replace(os.sep, " ")
    s = re.sub(r'[\\/:*?"<>|]', " ", s)
    s = s.replace("\n", " ").replace("\r", " ")
    s = s.strip(" .")
    if not s:
        s = "无标题"
    if len(s) > max_len:
        s = s[:max_len].rstrip()
    return s


def extract_tags(memo: dict) -> list[str]:
    tags = memo.get("tags")
    if isinstance(tags, list):
        out = []
        for t in tags:
            if isinstance(t, str) and t.strip():
                out.append(t.strip())
            elif isinstance(t, dict):
                name = t.get("name")
                if isinstance(name, str) and name.strip():
                    out.append(name.strip())
        if out:
            return out

    content = memo.get("content") or memo.get("text") or ""
    if not isinstance(content, str):
        return []
    found = re.findall(r"#([0-9A-Za-z\u4e00-\u9fff_\-]+)", content)
    dedup = []
    seen = set()
    for t in found:
        if t not in seen:
            dedup.append(t)
            seen.add(t)
    return dedup


def choose_category(tags: list[str]) -> str:
    if tags:
        return tags[0]
    return "未分类"


def build_summary(content: str, max_len: int) -> str:
    s = content.strip()
    if not s:
        return "无内容"
    s = s.splitlines()[0]
    s = re.sub(r"#([0-9A-Za-z\u4e00-\u9fff_\-]+)", "", s)
    s = re.sub(r"https?://\S+", "", s)
    s = re.sub(r"\s+", " ", s).strip()
    if not s:
        return "无标题"
    if len(s) > max_len:
        s = s[:max_len].rstrip()
    return s


def yaml_inline_list(items: list[str]) -> str:
    safe = []
    for x in items:
        x = x.replace("\\", "\\\\").replace('"', '\\"')
        safe.append(f'"{x}"')
    return "[" + ", ".join(safe) + "]"


def atomic_write_text(path: str, text: str) -> None:
    dir_path = os.path.dirname(path)
    os.makedirs(dir_path, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".tmp_", dir=dir_path)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp_path, path)
    finally:
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except Exception:
            pass


def http_get_json(url: str, token: str, timeout: int = 30):
    req = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "User-Agent": "flomo-sync-to-obsidian/1.0",
        },
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
    return json.loads(raw.decode("utf-8"))


def normalize_memo(raw) -> dict:
    if not isinstance(raw, dict):
        return {}
    memo_id = raw.get("id") or raw.get("memo_id") or raw.get("memoId")
    created_at = raw.get("created_at") or raw.get("createdAt") or raw.get("created")
    updated_at = raw.get("updated_at") or raw.get("updatedAt") or raw.get("updated") or created_at
    content = raw.get("content") or raw.get("text") or raw.get("body") or ""
    return {
        "id": str(memo_id) if memo_id is not None else None,
        "created_at": created_at,
        "updated_at": updated_at,
        "content": content if isinstance(content, str) else "",
        "raw": raw,
    }


def iter_memos(token: str, page_limit: int = 50):
    candidates = [
        "https://flomoapp.com/iwh/api/v1/memo/",
        "https://flomoapp.com/iwh/api/v1/memo",
    ]

    base_url = None
    last_err = None
    for c in candidates:
        try:
            test_url = c + ("?offset=0&limit=1" if "?" not in c else "")
            res = http_get_json(test_url, token=token)
            if isinstance(res, list):
                base_url = c
                break
            if isinstance(res, dict) and isinstance(res.get("data"), list):
                base_url = c
                break
        except Exception as ex:
            last_err = ex
            continue
    if not base_url:
        raise RuntimeError(f"无法访问 flomo memo 列表接口: {last_err}")

    offset = 0
    while True:
        qs = urllib.parse.urlencode({"offset": offset, "limit": page_limit})
        url = base_url + ("?" if "?" not in base_url else "&") + qs
        payload = http_get_json(url, token=token)
        if isinstance(payload, dict) and isinstance(payload.get("data"), list):
            items = payload.get("data")
        else:
            items = payload
        if not isinstance(items, list) or not items:
            return
        for x in items:
            memo = normalize_memo(x)
            if memo.get("id"):
                yield memo
        offset += len(items)
        if len(items) < page_limit:
            return
        time.sleep(0.2)


def load_state(state_file: str) -> dict:
    if not os.path.exists(state_file):
        return {"memos": {}, "cursor_updated_at": None}
    with open(state_file, "r", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict):
        raise ValueError("state 文件格式错误（应为 JSON object）")
    if "memos" not in data or not isinstance(data.get("memos"), dict):
        data["memos"] = {}
    if "cursor_updated_at" not in data:
        data["cursor_updated_at"] = None
    return data


def save_state(state_file: str, state: dict) -> None:
    atomic_write_text(state_file, json.dumps(state, ensure_ascii=False, indent=2, sort_keys=True) + "\n")


def compute_since_dt(state: dict, since_days: int, now: dt.datetime, assume_tz: dt.tzinfo) -> dt.datetime:
    since = now - dt.timedelta(days=since_days)
    cursor = state.get("cursor_updated_at")
    if cursor:
        try:
            cdt = parse_datetime(cursor, assume_tz=assume_tz)
            if cdt > since:
                since = cdt
        except Exception:
            pass
    return since


def ensure_unique_filename(target_dir: str, base_name: str, memo_id: str) -> str:
    path = os.path.join(target_dir, base_name)
    if not os.path.exists(path):
        return path
    stem, ext = os.path.splitext(base_name)
    suffix = hashlib.sha1(memo_id.encode("utf-8")).hexdigest()[:8]
    candidate = os.path.join(target_dir, f"{stem}_{suffix}{ext}")
    if not os.path.exists(candidate):
        return candidate
    for i in range(2, 1000):
        candidate = os.path.join(target_dir, f"{stem}_{suffix}_{i}{ext}")
        if not os.path.exists(candidate):
            return candidate
    raise RuntimeError(f"无法生成不重名文件名: {base_name}")


def render_markdown(created: str, tags: list[str], content: str) -> str:
    fm = "\n".join(
        [
            "---",
            f"created: {created}",
            "source: flomo",
            f"tags: {yaml_inline_list(tags)}",
            "---",
            "",
        ]
    )
    body = content.rstrip() + "\n"
    return fm + body


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--token-file", required=True)
    parser.add_argument("--target-dir", required=True)
    parser.add_argument("--state-file", required=True)
    parser.add_argument("--since-days", type=int, default=1)
    parser.add_argument("--tz", default="Asia/Shanghai")
    parser.add_argument("--tz-param", default="8:0")
    args = parser.parse_args()

    try:
        token = read_token(args.token_file)
    except Exception as ex:
        eprint(f"[ERROR] {ex}")
        sys.exit(2)

    target_dir = args.target_dir
    state_file = args.state_file

    assume_tz = parse_tz_param(args.tz_param)
    z = get_zoneinfo(args.tz) or assume_tz

    try:
        state = load_state(state_file)
    except Exception as ex:
        eprint(f"[ERROR] state 文件读取失败: {ex}")
        sys.exit(2)

    now = dt.datetime.now(tz=z)
    since_dt = compute_since_dt(state, args.since_days, now, assume_tz=assume_tz)

    os.makedirs(target_dir, exist_ok=True)

    memos_written = 0
    newest_updated_at: dt.datetime | None = None

    for memo in iter_memos(token=token, page_limit=50):
        memo_id = memo.get("id")
        if not memo_id:
            continue

        try:
            created_at = parse_datetime(memo.get("created_at"), assume_tz=assume_tz).astimezone(z)
            updated_at = parse_datetime(memo.get("updated_at"), assume_tz=assume_tz).astimezone(z)
        except Exception:
            continue

        if updated_at < since_dt:
            continue

        tags = extract_tags(memo.get("raw") or memo)
        category = sanitize_filename_component(choose_category(tags), max_len=20)
        summary = sanitize_filename_component(build_summary(memo.get("content") or "", max_len=40), max_len=40)
        date_part = format_date_for_filename(created_at, tz=z)
        base_name = f"{date_part}_{category}_{summary}.md"

        existing = state["memos"].get(memo_id) if isinstance(state.get("memos"), dict) else None
        out_path = None
        if isinstance(existing, dict):
            fn = existing.get("filename")
            if isinstance(fn, str) and fn:
                candidate = os.path.join(target_dir, fn)
                if os.path.exists(candidate):
                    out_path = candidate
        if not out_path:
            unique_path = ensure_unique_filename(target_dir, base_name, memo_id=memo_id)
            out_path = unique_path

        created_str = format_created(created_at, tz=z)
        md = render_markdown(created=created_str, tags=tags, content=memo.get("content") or "")

        atomic_write_text(out_path, md)
        memos_written += 1

        state["memos"][memo_id] = {
            "filename": os.path.basename(out_path),
            "updated_at": updated_at.isoformat(),
        }
        if newest_updated_at is None or updated_at > newest_updated_at:
            newest_updated_at = updated_at

    if newest_updated_at is not None:
        state["cursor_updated_at"] = newest_updated_at.isoformat()
        state["last_run_at"] = now.isoformat()
        save_state(state_file, state)

    print(json.dumps({"written": memos_written, "since": since_dt.isoformat(), "state_file": state_file}, ensure_ascii=False))


if __name__ == "__main__":
    try:
        main()
    except urllib.error.HTTPError as ex:
        eprint(f"[ERROR] HTTP {ex.code}: {ex.reason}")
        sys.exit(3)
    except urllib.error.URLError as ex:
        eprint(f"[ERROR] 网络错误: {ex}")
        sys.exit(3)
    except Exception as ex:
        eprint(f"[ERROR] {ex}")
        sys.exit(1)

