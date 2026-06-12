#!/usr/bin/env python3

import argparse
import dataclasses
import datetime as dt
import hashlib
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo


FLOMO_MEMO_API = "https://flomoapp.com/api/memo/"


@dataclasses.dataclass(frozen=True)
class Memo:
    memo_id: str
    content: str
    tags: list[str]
    created_at: dt.datetime
    updated_at: dt.datetime


def eprint(message: str) -> None:
    print(message, file=sys.stderr)


def read_token(token_file: str) -> str:
    if not os.path.exists(token_file):
        raise FileNotFoundError(f"token 文件不存在: {token_file}")
    with open(token_file, "r", encoding="utf-8") as f:
        token = f.read().strip()
    if not token:
        raise ValueError(f"token 文件为空: {token_file}")
    if token.lower().startswith("bearer "):
        raise ValueError('token 文件内容不应包含 "Bearer " 前缀')
    return token


def parse_tz_param(tz_param: str) -> dt.timezone:
    m = re.fullmatch(r"([+-]?\d{1,2}):(\d{1,2})", tz_param.strip())
    if not m:
        raise ValueError(f"tz-param 格式错误，期望 H:MM，例如 8:0: {tz_param}")
    hours = int(m.group(1))
    minutes = int(m.group(2))
    sign = -1 if hours < 0 else 1
    offset = dt.timedelta(hours=abs(hours), minutes=minutes) * sign
    return dt.timezone(offset)


def ensure_aware(d: dt.datetime, fallback_tz: dt.tzinfo) -> dt.datetime:
    if d.tzinfo is None:
        return d.replace(tzinfo=fallback_tz)
    return d


def parse_datetime(value, fallback_tz: dt.tzinfo) -> dt.datetime:
    if value is None:
        raise ValueError("datetime 值为空")

    if isinstance(value, (int, float)):
        ts = float(value)
        if ts > 1e12:
            ts = ts / 1000.0
        return dt.datetime.fromtimestamp(ts, tz=dt.timezone.utc)

    if isinstance(value, str):
        s = value.strip()
        if not s:
            raise ValueError("datetime 字符串为空")
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        try:
            d = dt.datetime.fromisoformat(s)
        except ValueError:
            for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
                try:
                    d = dt.datetime.strptime(s, fmt)
                    break
                except ValueError:
                    d = None
            if d is None:
                raise
        return ensure_aware(d, fallback_tz)

    raise TypeError(f"不支持的 datetime 类型: {type(value)!r}")


def http_get_json(url: str, token: str, timeout_s: int = 30):
    req = urllib.request.Request(url, method="GET")
    req.add_header("Authorization", f"Bearer {token}")
    req.add_header("Accept", "application/json")
    with urllib.request.urlopen(req, timeout=timeout_s) as resp:
        raw = resp.read()
    return json.loads(raw.decode("utf-8"))


def extract_memo_list(payload):
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in ("data", "memos", "results", "items"):
            if key in payload:
                return extract_memo_list(payload[key])
    return None


def fetch_memos_raw(token: str, tz_param: str, max_pages: int = 30, limit: int = 200) -> list[dict]:
    patterns = [
        ("offset", lambda page: {"offset": (page - 1) * limit, "limit": limit, "tz": tz_param}),
        ("page", lambda page: {"page": page, "tz": tz_param}),
    ]

    last_error = None
    for _, qs_builder in patterns:
        all_items: list[dict] = []
        for page in range(1, max_pages + 1):
            qs = qs_builder(page)
            url = FLOMO_MEMO_API + "?" + urllib.parse.urlencode(qs)
            try:
                payload = http_get_json(url, token=token)
            except urllib.error.HTTPError as e:
                last_error = e
                all_items = []
                break
            except Exception as e:
                last_error = e
                all_items = []
                break

            items = extract_memo_list(payload)
            if items is None:
                last_error = ValueError("无法从 flomo 响应中解析 memo 列表")
                all_items = []
                break

            all_items.extend(items)

            has_next = False
            if isinstance(payload, dict):
                nxt = payload.get("next") or payload.get("has_next") or payload.get("hasNext")
                if isinstance(nxt, bool):
                    has_next = nxt
                elif isinstance(nxt, str) and nxt:
                    has_next = True

            if not has_next:
                if len(items) < limit:
                    break
        if all_items:
            return all_items

    if last_error:
        raise last_error
    raise RuntimeError("拉取 flomo memo 失败")


def normalize_tags(memo: dict) -> list[str]:
    tags = memo.get("tags")
    if isinstance(tags, list):
        out: list[str] = []
        for t in tags:
            if isinstance(t, str):
                s = t.strip().lstrip("#")
                if s:
                    out.append(s)
            elif isinstance(t, dict):
                name = (t.get("name") or t.get("tag") or t.get("title") or "").strip().lstrip("#")
                if name:
                    out.append(name)
        return sorted(set(out))

    content = memo.get("content") or memo.get("text") or ""
    if isinstance(content, str):
        candidates = re.findall(r"(?:^|\s)#([^\s#，。,.;；:：!！?？]+)", content)
        return sorted(set([c.strip() for c in candidates if c.strip()]))
    return []


def pick_category(tags: list[str]) -> str:
    candidates = ["产品思考", "技术思考", "灵感", "读书笔记", "生活"]
    tag_set = set(tags)
    for c in candidates:
        if c in tag_set:
            return c
    return "灵感"


def make_summary(content: str, max_len: int = 24) -> str:
    lines = [ln.strip() for ln in content.splitlines() if ln.strip()]
    if not lines:
        return "空"
    s = lines[0]
    s = re.sub(r"(?:^|\s)#[^\s#]+", "", s).strip()
    s = re.sub(r"\s+", " ", s).strip()
    s = re.sub(r'[\\/:"*?<>|]+', "", s).strip()
    s = s.replace("\u0000", "").strip()
    if not s:
        return "空"
    if len(s) > max_len:
        s = s[:max_len].rstrip()
    return s


def make_filename(created_local: dt.datetime, category: str, summary: str) -> str:
    return f"{created_local:%Y-%m-%d}_{category}_{summary}.md"


_YAML_SAFE_RE = re.compile(r"^[0-9A-Za-z_\-一-龥]+$")


def yaml_scalar(s: str) -> str:
    if _YAML_SAFE_RE.fullmatch(s):
        return s
    return json.dumps(s, ensure_ascii=False)


def render_markdown(memo: Memo, tz: ZoneInfo) -> str:
    created_local = memo.created_at.astimezone(tz)
    tags_str = ", ".join([yaml_scalar(t) for t in memo.tags])
    created_str = created_local.strftime("%Y-%m-%d %H:%M")
    body = memo.content.rstrip() + "\n"
    return "\n".join(
        [
            "---",
            f"created: {created_str}",
            "source: flomo",
            f"tags: [{tags_str}]",
            "---",
            "",
            body,
        ]
    )


def stable_memo_id(m: dict) -> str:
    for k in ("slug", "id", "memo_id", "memoId", "uuid"):
        v = m.get(k)
        if v is None:
            continue
        s = str(v).strip()
        if s:
            return s
    content = m.get("content") or m.get("text") or ""
    created = m.get("created_at") or m.get("createdAt") or m.get("created") or ""
    raw = f"{created}\n{content}".encode("utf-8", errors="ignore")
    return hashlib.sha256(raw).hexdigest()


def memo_from_raw(m: dict, fallback_tz: dt.tzinfo) -> Memo:
    memo_id = stable_memo_id(m)
    content = m.get("content") or m.get("text") or ""
    if not isinstance(content, str):
        content = str(content)
    tags = normalize_tags(m)
    created_raw = m.get("created_at") or m.get("createdAt") or m.get("created") or m.get("created_time")
    updated_raw = m.get("updated_at") or m.get("updatedAt") or m.get("updated") or m.get("modified_at") or m.get(
        "modifiedAt"
    )
    created_at = parse_datetime(created_raw, fallback_tz=fallback_tz).astimezone(dt.timezone.utc)
    updated_at = parse_datetime(updated_raw or created_raw, fallback_tz=fallback_tz).astimezone(dt.timezone.utc)
    return Memo(memo_id=memo_id, content=content, tags=tags, created_at=created_at, updated_at=updated_at)


def load_state(path: str) -> dict:
    if not os.path.exists(path):
        return {"version": 1, "cursor_updated_at": None, "memos": {}}
    with open(path, "r", encoding="utf-8") as f:
        raw = f.read().strip()
    if not raw:
        return {"version": 1, "cursor_updated_at": None, "memos": {}}
    state = json.loads(raw)
    if not isinstance(state, dict):
        raise ValueError("state 文件内容不是 JSON object")
    state.setdefault("version", 1)
    state.setdefault("cursor_updated_at", None)
    state.setdefault("memos", {})
    if not isinstance(state["memos"], dict):
        raise ValueError("state.memos 不是 object")
    return state


def save_state(path: str, state: dict) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2, sort_keys=True)
        f.write("\n")
    os.replace(tmp, path)


def choose_unique_path(target_dir: str, filename: str, memo_id: str, reserved: set[str]) -> str:
    base_path = os.path.join(target_dir, filename)
    if base_path not in reserved and not os.path.exists(base_path):
        reserved.add(base_path)
        return base_path

    stem, ext = os.path.splitext(filename)
    suffix = memo_id[-8:]
    for i in range(1, 1000):
        candidate = os.path.join(target_dir, f"{stem}_{suffix}_{i}{ext}")
        if candidate in reserved:
            continue
        if not os.path.exists(candidate):
            reserved.add(candidate)
            return candidate
    raise RuntimeError(f"无法为 memo 生成唯一文件名: {filename}")


def atomic_write(path: str, content: str) -> None:
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(content)
    os.replace(tmp, path)


def main() -> int:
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
    except Exception as e:
        eprint(f"ERROR: {e}")
        return 2

    try:
        tz = ZoneInfo(args.tz)
    except Exception as e:
        eprint(f"ERROR: tz 无法解析: {args.tz}: {e}")
        return 2

    try:
        tz_param_tz = parse_tz_param(args.tz_param)
    except Exception as e:
        eprint(f"ERROR: {e}")
        return 2

    os.makedirs(args.target_dir, exist_ok=True)

    try:
        state = load_state(args.state_file)
    except Exception as e:
        eprint(f"ERROR: state 文件读取失败: {e}")
        return 2

    now_local = dt.datetime.now(tz=tz)
    since_from_days = (now_local - dt.timedelta(days=max(args.since_days, 0))).astimezone(dt.timezone.utc)
    cursor = state.get("cursor_updated_at")
    if cursor:
        try:
            cursor_dt = parse_datetime(cursor, fallback_tz=dt.timezone.utc).astimezone(dt.timezone.utc)
        except Exception:
            cursor_dt = None
    else:
        cursor_dt = None
    since_dt = since_from_days
    if cursor_dt is not None:
        since_dt = min(since_from_days, cursor_dt - dt.timedelta(minutes=1))

    try:
        raw_items = fetch_memos_raw(token=token, tz_param=args.tz_param)
    except Exception as e:
        eprint(f"ERROR: 拉取 flomo memo 失败: {e}")
        return 2

    memos: list[Memo] = []
    parse_errors = 0
    for m in raw_items:
        if not isinstance(m, dict):
            continue
        try:
            memo = memo_from_raw(m, fallback_tz=tz_param_tz)
        except Exception:
            parse_errors += 1
            continue
        if max(memo.created_at, memo.updated_at) >= since_dt:
            memos.append(memo)

    reserved_paths: set[str] = set()
    written = 0
    renamed = 0
    skipped = 0

    for memo in sorted(memos, key=lambda x: (x.updated_at, x.created_at, x.memo_id)):
        created_local = memo.created_at.astimezone(tz)
        category = pick_category(memo.tags)
        summary = make_summary(memo.content)
        filename = make_filename(created_local, category, summary)

        state_memos = state["memos"]
        prev = state_memos.get(memo.memo_id) if isinstance(state_memos, dict) else None
        prev_path = None
        prev_updated_at = None
        if isinstance(prev, dict):
            prev_path = prev.get("path")
            prev_updated_at = prev.get("updated_at")

        if prev_updated_at:
            try:
                prev_updated_dt = parse_datetime(prev_updated_at, fallback_tz=dt.timezone.utc).astimezone(dt.timezone.utc)
            except Exception:
                prev_updated_dt = None
        else:
            prev_updated_dt = None

        if prev_updated_dt is not None and memo.updated_at <= prev_updated_dt and prev_path and os.path.exists(
            os.path.join(args.target_dir, prev_path)
        ):
            skipped += 1
            continue

        desired_path = os.path.join(args.target_dir, filename)

        if prev_path:
            absolute_prev_path = os.path.join(args.target_dir, prev_path)
            if os.path.abspath(absolute_prev_path) != os.path.abspath(desired_path) and os.path.exists(absolute_prev_path):
                new_path = choose_unique_path(args.target_dir, filename, memo.memo_id, reserved_paths)
                os.replace(absolute_prev_path, new_path)
                prev_path = os.path.relpath(new_path, args.target_dir)
                desired_path = new_path
                renamed += 1
            else:
                reserved_paths.add(absolute_prev_path)
                desired_path = absolute_prev_path
        else:
            desired_path = choose_unique_path(args.target_dir, filename, memo.memo_id, reserved_paths)

        md = render_markdown(memo, tz=tz)
        atomic_write(desired_path, md)
        written += 1

        state["memos"][memo.memo_id] = {
            "created_at": memo.created_at.isoformat(),
            "updated_at": memo.updated_at.isoformat(),
            "path": os.path.relpath(desired_path, args.target_dir),
            "sha256": hashlib.sha256(md.encode("utf-8")).hexdigest(),
        }

    if memos:
        state["cursor_updated_at"] = max([m.updated_at for m in memos]).isoformat()
    state["last_sync_at"] = now_local.isoformat()

    save_state(args.state_file, state)

    print(
        json.dumps(
            {
                "fetched_raw": len(raw_items),
                "selected": len(memos),
                "written": written,
                "renamed": renamed,
                "skipped": skipped,
                "parse_errors": parse_errors,
                "since_utc": since_dt.isoformat(),
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

