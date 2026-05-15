#!/usr/bin/env python3

import argparse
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
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

try:
    from zoneinfo import ZoneInfo
except Exception:
    ZoneInfo = None  # type: ignore


FLOMO_UPDATED_MEMO_URL = "https://flomoapp.com/api/v1/memo/updated/"
FLOMO_SIGN_SUFFIX = "dbbc3dd73364b4084c3a69346e0ce2b2"
DEFAULT_LIMIT = 200


@dataclass(frozen=True)
class Memo:
    slug: str
    content: str
    created_at: datetime
    updated_at: datetime
    deleted_at: Optional[datetime]
    tags: List[str]


def eprint(*args: Any) -> None:
    print(*args, file=sys.stderr)


def read_token(token_file: str) -> str:
    if not os.path.exists(token_file):
        raise FileNotFoundError(f"token 文件不存在：{token_file}")
    with open(token_file, "r", encoding="utf-8") as f:
        token = f.read().strip()
    if not token:
        raise ValueError(f"token 文件为空：{token_file}")
    return token


def parse_flomo_datetime(value: str, tzinfo: timezone) -> Optional[datetime]:
    v = (value or "").strip()
    if not v or v.startswith("0000-00-00"):
        return None
    dt = datetime.strptime(v, "%Y-%m-%d %H:%M:%S")
    return dt.replace(tzinfo=tzinfo)


def md5_sign(params: Dict[str, str]) -> str:
    items = [f"{k}={v}" for k, v in sorted(params.items()) if v]
    raw = "&".join(items) + FLOMO_SIGN_SUFFIX
    return hashlib.md5(raw.encode("utf-8")).hexdigest()


def http_get_json(url: str, token: str, timeout_s: int = 30, retries: int = 3) -> Any:
    last_err: Optional[BaseException] = None
    for attempt in range(retries):
        req = urllib.request.Request(
            url,
            method="GET",
            headers={
                "User-Agent": "Mozilla/5.0 (X11; Linux x86_64)",
                "Authorization": f"Bearer {token}",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout_s) as resp:
                body = resp.read()
            return json.loads(body.decode("utf-8"))
        except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, json.JSONDecodeError) as err:
            last_err = err
            if attempt < retries - 1:
                time.sleep(1.0 + attempt)
                continue
            raise
    raise last_err or RuntimeError("unknown http error")


def build_updated_memo_url(
    latest_updated_at: datetime,
    latest_slug: str,
    limit: int,
    tz_param: str,
) -> str:
    params: Dict[str, str] = {
        "limit": str(limit),
        "latest_updated_at": str(int(latest_updated_at.astimezone(timezone.utc).timestamp())),
        "latest_slug": latest_slug or "",
        "tz": tz_param,
        "timestamp": str(int(time.time())),
        "api_key": "flomo_web",
        "app_version": "4.0",
        "platform": "web",
        "webp": "1",
    }
    params["sign"] = md5_sign(params)
    return FLOMO_UPDATED_MEMO_URL + "?" + urllib.parse.urlencode(params)


def fetch_updated_memos(
    token: str,
    *,
    tz_param: str,
    parse_tz: timezone,
    latest_updated_at: datetime,
    latest_slug: str,
    limit: int,
) -> List[Memo]:
    ret: List[Memo] = []
    cur_updated_at = latest_updated_at
    cur_slug = latest_slug or ""

    while True:
        url = build_updated_memo_url(cur_updated_at, cur_slug, limit, tz_param)
        data = http_get_json(url, token)

        if not isinstance(data, dict) or data.get("code") != 0:
            raise RuntimeError(f"flomo API 返回错误：{data!r}")

        raw_items = data.get("data") or []
        if not isinstance(raw_items, list):
            raise RuntimeError(f"flomo API 数据结构异常：{data!r}")

        page: List[Memo] = []
        for item in raw_items:
            if not isinstance(item, dict):
                continue
            slug = str(item.get("slug") or "").strip()
            if not slug:
                continue
            created_at = parse_flomo_datetime(str(item.get("created_at") or ""), parse_tz)
            updated_at = parse_flomo_datetime(str(item.get("updated_at") or ""), parse_tz)
            deleted_at = parse_flomo_datetime(str(item.get("deleted_at") or ""), parse_tz)
            if not created_at or not updated_at:
                continue
            tags = item.get("tags") or []
            if not isinstance(tags, list):
                tags = []
            tags = [str(t).strip() for t in tags if str(t).strip()]
            page.append(
                Memo(
                    slug=slug,
                    content=str(item.get("content") or "").rstrip(),
                    created_at=created_at,
                    updated_at=updated_at,
                    deleted_at=deleted_at,
                    tags=tags,
                )
            )

        ret.extend(page)
        if len(page) < limit:
            break

        last = page[-1]
        cur_updated_at = last.updated_at
        cur_slug = last.slug

    return ret


def load_state(state_file: str) -> Dict[str, Any]:
    if not os.path.exists(state_file):
        return {"version": 1, "cursor": None, "memos": {}}
    try:
        with open(state_file, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return {"version": 1, "cursor": None, "memos": {}}
        data.setdefault("version", 1)
        data.setdefault("cursor", None)
        data.setdefault("memos", {})
        if not isinstance(data.get("memos"), dict):
            data["memos"] = {}
        return data
    except Exception:
        return {"version": 1, "cursor": None, "memos": {}}


def atomic_write_text(path: str, text: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", newline="\n", delete=False, dir=os.path.dirname(path)) as f:
        tmp = f.name
        f.write(text)
        if not text.endswith("\n"):
            f.write("\n")
    os.replace(tmp, path)


def atomic_write_json(path: str, data: Any) -> None:
    text = json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True)
    atomic_write_text(path, text)


INVALID_FILENAME_CHARS = re.compile(r'[\\/:*?"<>|\n\r\t]+')
WHITESPACE = re.compile(r"\s+")


def sanitize_filename_part(value: str) -> str:
    v = (value or "").strip()
    v = INVALID_FILENAME_CHARS.sub("-", v)
    v = v.replace("\u200b", "")
    v = WHITESPACE.sub("", v)
    v = v.strip(".")
    return v or "memo"


def pick_category(tags: List[str]) -> str:
    preferred = ["产品思考", "技术思考", "灵感", "读书笔记", "生活"]
    for t in tags:
        if t in preferred:
            return t
    return tags[0] if tags else "未分类"


def strip_urls(text: str) -> str:
    return re.sub(r"https?://\S+", "", text)


def summary_from_content(content: str, max_len: int = 18) -> str:
    lines = [ln.strip() for ln in (content or "").splitlines() if ln.strip()]
    if not lines:
        return "memo"
    s = lines[0]
    s = strip_urls(s)
    s = re.sub(r"#\S+", "", s)
    s = s.strip()
    s = s.strip("。！？!?,，;；:：")
    s = sanitize_filename_part(s)
    return s[:max_len] or "memo"


def pick_summary(content: str, tags: List[str], category: str) -> str:
    rest = [t for t in tags if t != category]
    if rest:
        s = sanitize_filename_part("".join(rest[:2]))
        if s:
            return s[:18]
    return summary_from_content(content, max_len=18)


def yaml_flow_list(items: List[str]) -> str:
    def needs_quote(s: str) -> bool:
        return not re.fullmatch(r"[0-9A-Za-z_\-\u4e00-\u9fff]+", s)

    out: List[str] = []
    for it in items:
        if needs_quote(it):
            out.append(json.dumps(it, ensure_ascii=False))
        else:
            out.append(it)
    return "[" + ", ".join(out) + "]"


def render_markdown(memo: Memo, tzinfo: timezone) -> str:
    created_str = memo.created_at.astimezone(tzinfo).strftime("%Y-%m-%d %H:%M")
    tags_str = yaml_flow_list(memo.tags)
    return "\n".join(
        [
            "---",
            f"created: {created_str}",
            "source: flomo",
            f"tags: {tags_str}",
            "---",
            "",
            memo.content.rstrip(),
        ]
    ).rstrip() + "\n"


def resolve_output_path(
    *,
    target_dir: str,
    state: Dict[str, Any],
    memo: Memo,
    tzinfo: timezone,
) -> str:
    memos_state: Dict[str, Any] = state.get("memos") or {}
    existing = memos_state.get(memo.slug) or {}
    existing_rel = str(existing.get("path") or "").strip()
    if existing_rel:
        abs_path = os.path.join(target_dir, existing_rel)
        return abs_path

    date_part = memo.created_at.astimezone(tzinfo).strftime("%Y-%m-%d")
    category = sanitize_filename_part(pick_category(memo.tags))
    summary = sanitize_filename_part(pick_summary(memo.content, memo.tags, category))
    base_name = f"{date_part}_{category}_{summary}".rstrip("_")

    def taken(rel: str) -> bool:
        if os.path.exists(os.path.join(target_dir, rel)):
            for k, v in memos_state.items():
                if k != memo.slug and isinstance(v, dict) and v.get("path") == rel:
                    return True
            if memo.slug not in memos_state:
                return True
        return False

    rel = base_name + ".md"
    if not taken(rel):
        return os.path.join(target_dir, rel)

    slug_part = sanitize_filename_part(memo.slug[:10])
    rel = f"{base_name}_{slug_part}.md"
    if not taken(rel):
        return os.path.join(target_dir, rel)

    for i in range(2, 1000):
        rel = f"{base_name}_{slug_part}_{i}.md"
        if not taken(rel):
            return os.path.join(target_dir, rel)

    raise RuntimeError("无法生成唯一文件名")


def cursor_key(m: Memo) -> Tuple[int, str]:
    return (int(m.updated_at.astimezone(timezone.utc).timestamp()), m.slug)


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
    except Exception as err:
        eprint(f"ERROR: {err}")
        return 2

    if ZoneInfo is None:
        eprint("ERROR: 当前 Python 不支持 zoneinfo")
        return 2

    try:
        tzinfo = ZoneInfo(args.tz)
    except Exception as err:
        eprint(f"ERROR: 无法解析时区 {args.tz}: {err}")
        return 2

    os.makedirs(args.target_dir, exist_ok=True)

    state = load_state(args.state_file)
    cursor = state.get("cursor") if isinstance(state.get("cursor"), dict) else None

    if cursor and cursor.get("latest_updated_at") is not None:
        base_updated_at = datetime.fromtimestamp(int(cursor["latest_updated_at"]), tz=timezone.utc).astimezone(tzinfo)
        base_slug = str(cursor.get("latest_slug") or "")
    else:
        base_updated_at = datetime.now(tzinfo) - timedelta(days=max(0, int(args.since_days)))
        base_slug = ""

    try:
        memos = fetch_updated_memos(
            token,
            tz_param=str(args.tz_param),
            parse_tz=tzinfo,
            latest_updated_at=base_updated_at,
            latest_slug=base_slug,
            limit=DEFAULT_LIMIT,
        )
    except Exception as err:
        eprint(f"ERROR: 拉取 flomo 失败：{err}")
        return 1

    memos = [m for m in memos if m.deleted_at is None]

    memos_sorted = sorted(memos, key=cursor_key)
    written = 0
    updated = 0

    for memo in memos_sorted:
        out_path = resolve_output_path(target_dir=args.target_dir, state=state, memo=memo, tzinfo=tzinfo)
        rel_path = os.path.relpath(out_path, args.target_dir)

        existed = os.path.exists(out_path)
        atomic_write_text(out_path, render_markdown(memo, tzinfo))

        state.setdefault("memos", {})
        state["memos"][memo.slug] = {
            "path": rel_path,
            "updated_at": memo.updated_at.astimezone(timezone.utc).isoformat(),
            "created_at": memo.created_at.astimezone(timezone.utc).isoformat(),
        }

        written += 1
        updated += 1 if existed else 0

    if memos_sorted:
        last = memos_sorted[-1]
        state["cursor"] = {
            "latest_updated_at": int(last.updated_at.astimezone(timezone.utc).timestamp()),
            "latest_slug": last.slug,
        }
    else:
        state.setdefault("cursor", cursor if cursor else None)

    try:
        atomic_write_json(args.state_file, state)
    except Exception as err:
        eprint(f"ERROR: 写入 state 失败：{err}")
        return 1

    print(f"sync_done memos={len(memos_sorted)} written={written} updated={updated} state={args.state_file}")
    for memo in memos_sorted[:50]:
        v = state["memos"].get(memo.slug) or {}
        p = v.get("path")
        if p:
            print(f"- {p}")
    if len(memos_sorted) > 50:
        print(f"... ({len(memos_sorted) - 50} more)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

