import argparse
import datetime as dt
import hashlib
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

try:
    from zoneinfo import ZoneInfo
except Exception:
    ZoneInfo = None


@dataclass(frozen=True)
class Cursor:
    latest_updated_at: int
    latest_slug: str


@dataclass(frozen=True)
class Memo:
    slug: str
    content: str
    created_at: dt.datetime
    updated_at: dt.datetime
    tags: List[str]
    deleted_at: Optional[dt.datetime]


def _eprint(msg: str) -> None:
    sys.stderr.write(msg.rstrip("\n") + "\n")


def _read_token(token_file: str) -> str:
    if not os.path.exists(token_file):
        raise FileNotFoundError(f"token file not found: {token_file}")
    with open(token_file, "r", encoding="utf-8") as f:
        token = f.read().strip()
    if not token:
        raise ValueError(f"token file is empty: {token_file}")
    if token.lower().startswith("bearer "):
        raise ValueError(f"token file must not include 'Bearer ' prefix: {token_file}")
    return token


def _load_state(state_file: str) -> Dict[str, Any]:
    if not os.path.exists(state_file):
        return {"version": 1, "cursor": None, "slug_to_file": {}}
    with open(state_file, "r", encoding="utf-8") as f:
        raw = f.read().strip()
        if not raw:
            return {"version": 1, "cursor": None, "slug_to_file": {}}
        data = json.loads(raw)
    if not isinstance(data, dict):
        return {"version": 1, "cursor": None, "slug_to_file": {}}
    data.setdefault("version", 1)
    data.setdefault("cursor", None)
    data.setdefault("slug_to_file", {})
    if not isinstance(data["slug_to_file"], dict):
        data["slug_to_file"] = {}
    return data


def _save_state_atomic(state_file: str, state: Dict[str, Any]) -> None:
    os.makedirs(os.path.dirname(state_file), exist_ok=True)
    tmp = state_file + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2, sort_keys=True)
        f.write("\n")
    os.replace(tmp, state_file)


def _parse_flomo_time(s: str, tz: Optional[dt.tzinfo]) -> Optional[dt.datetime]:
    if not s:
        return None
    if s.startswith("0001-"):
        return None
    try:
        d = dt.datetime.strptime(s, "%Y-%m-%d %H:%M:%S")
    except Exception:
        try:
            d = dt.datetime.strptime(s, "%Y-%m-%d %H:%M")
        except Exception:
            return None
    if tz is not None:
        return d.replace(tzinfo=tz)
    return d


def _tzinfo(tz_name: str) -> Optional[dt.tzinfo]:
    if not tz_name:
        return None
    if ZoneInfo is None:
        return None
    return ZoneInfo(tz_name)


def _sign(params: Dict[str, str]) -> str:
    keys = sorted(params.keys())
    items: List[str] = []
    for k in keys:
        v = params.get(k, "")
        if v != "":
            items.append(f"{k}={v}")
    base = "&".join(items) + "dbbc3dd73364b4084c3a69346e0ce2b2"
    return hashlib.md5(base.encode("utf-8")).hexdigest()


def _http_get_json(url: str, token: str) -> Any:
    req = urllib.request.Request(url, method="GET")
    req.add_header("User-Agent", "Mozilla/5.0")
    req.add_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(req, timeout=30) as resp:
        body = resp.read()
    return json.loads(body.decode("utf-8"))


def _fetch_updated_page(
    token: str,
    latest_updated_at_utc: int,
    latest_slug: str,
    limit: int,
    tz_param: str,
) -> List[Dict[str, Any]]:
    base = "https://flomoapp.com/api/v1/memo/updated/"
    n: Dict[str, str] = {
        "limit": str(limit),
        "latest_updated_at": str(latest_updated_at_utc),
        "latest_slug": latest_slug or "",
        "tz": tz_param,
        "timestamp": str(int(time.time())),
        "api_key": "flomo_web",
        "app_version": "4.0",
        "platform": "web",
        "webp": "1",
    }
    sign = _sign(n)
    query = {
        "limit": n["limit"],
        "latest_updated_at": n["latest_updated_at"],
        "latest_slug": n["latest_slug"],
        "tz": n["tz"],
        "timestamp": n["timestamp"],
        "api_key": n["api_key"],
        "app_version": n["app_version"],
        "platform": n["platform"],
        "webp": n["webp"],
        "sign": sign,
    }
    url = base + "?" + urllib.parse.urlencode(query)
    data = _http_get_json(url, token)
    if not isinstance(data, dict):
        raise RuntimeError("unexpected flomo response type")
    if data.get("code") != 0:
        raise RuntimeError(f"flomo error: code={data.get('code')} message={data.get('message')}")
    items = data.get("data")
    if items is None:
        return []
    if not isinstance(items, list):
        raise RuntimeError("unexpected flomo response data type")
    return items


def _memo_from_api(item: Dict[str, Any], tz: Optional[dt.tzinfo]) -> Optional[Memo]:
    slug = str(item.get("slug") or "").strip()
    if not slug:
        return None
    content = str(item.get("content") or "")
    tags = item.get("tags") or []
    if not isinstance(tags, list):
        tags = []
    tags = [str(t).strip() for t in tags if str(t).strip()]
    created_at = _parse_flomo_time(str(item.get("created_at") or ""), tz)
    updated_at = _parse_flomo_time(str(item.get("updated_at") or ""), tz)
    deleted_at = _parse_flomo_time(str(item.get("deleted_at") or ""), tz)
    if created_at is None or updated_at is None:
        return None
    return Memo(
        slug=slug,
        content=content,
        created_at=created_at,
        updated_at=updated_at,
        tags=tags,
        deleted_at=deleted_at,
    )


def _cursor_gt(a: Tuple[int, str], b: Tuple[int, str]) -> bool:
    if a[0] != b[0]:
        return a[0] > b[0]
    return a[1] > b[1]


def _cursor_lt_eq(a: Tuple[int, str], b: Tuple[int, str]) -> bool:
    if a[0] != b[0]:
        return a[0] < b[0]
    return a[1] <= b[1]


def _memo_cursor(m: Memo) -> Tuple[int, str]:
    if m.updated_at.tzinfo is None:
        ts = int(m.updated_at.timestamp())
    else:
        ts = int(m.updated_at.astimezone(dt.timezone.utc).timestamp())
    return ts, m.slug


def _pick_category(tags: List[str]) -> str:
    if not tags:
        return "未分类"
    known = {"产品思考", "技术思考", "灵感", "读书笔记", "生活"}
    for t in tags:
        if t in known:
            return t
    return tags[0]


_INVALID_FILENAME_CHARS = re.compile(r'[\\/:*?"<>|]')


def _sanitize_filename_part(s: str, max_len: int = 40) -> str:
    s = s.strip()
    s = s.replace("\n", " ").replace("\r", " ").replace("\t", " ")
    s = re.sub(r"\s+", " ", s)
    s = _INVALID_FILENAME_CHARS.sub("-", s)
    s = s.replace(" ", "")
    s = s.strip("._-")
    if len(s) > max_len:
        s = s[:max_len]
    return s or "memo"


def _summary_from_content(content: str) -> str:
    text = content.strip()
    text = re.sub(r"https?://\S+", "", text)
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    if not lines:
        return "memo"
    line = lines[0]
    line = re.sub(r"^[-*+\d\.\)\s]+", "", line).strip()
    line = re.sub(r"#\S+", "", line).strip()
    line = re.sub(r"\s+", " ", line)
    if not line:
        return "memo"
    if len(line) > 18:
        line = line[:18]
    return line


def _make_markdown(memo: Memo, tz: Optional[dt.tzinfo]) -> str:
    created = memo.created_at
    if tz is not None and created.tzinfo is not None:
        created = created.astimezone(tz)
    created_s = created.strftime("%Y-%m-%d %H:%M")
    tags_yaml = ", ".join(memo.tags)
    front = "\n".join(
        [
            "---",
            f"created: {created_s}",
            "source: flomo",
            f"tags: [{tags_yaml}]",
            "---",
            "",
        ]
    )
    body = memo.content.rstrip() + "\n"
    return front + body


def _ensure_unique_path(target_dir: str, base_name: str, slug: str, preferred: Optional[str]) -> str:
    base_path = os.path.join(target_dir, base_name)
    if preferred and os.path.abspath(preferred) == os.path.abspath(base_path):
        return base_path
    if not os.path.exists(base_path):
        return base_path
    if preferred and os.path.exists(preferred):
        return preferred
    stem, ext = os.path.splitext(base_name)
    suffix = _sanitize_filename_part(slug[:12], max_len=24)
    alt = os.path.join(target_dir, f"{stem}_{suffix}{ext}")
    if not os.path.exists(alt) or (preferred and os.path.abspath(preferred) == os.path.abspath(alt)):
        return alt
    alt2 = os.path.join(target_dir, f"{stem}_{suffix}_{int(time.time())}{ext}")
    return alt2


def _write_atomic(path: str, content: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(content)
    os.replace(tmp, path)


def _sync(
    token: str,
    target_dir: str,
    state_file: str,
    since_days: int,
    tz_name: str,
    tz_param: str,
) -> int:
    tz = _tzinfo(tz_name)
    now_utc = int(time.time())
    base_cutoff = int((dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=since_days)).timestamp())

    state = _load_state(state_file)
    cursor_obj = state.get("cursor")
    if isinstance(cursor_obj, dict):
        try:
            cursor = Cursor(int(cursor_obj.get("latest_updated_at") or 0), str(cursor_obj.get("latest_slug") or ""))
        except Exception:
            cursor = Cursor(0, "")
    else:
        cursor = Cursor(0, "")

    cutoff_ts = max(base_cutoff, cursor.latest_updated_at) if cursor.latest_updated_at else base_cutoff
    cutoff_slug = cursor.latest_slug or ""

    os.makedirs(target_dir, exist_ok=True)
    limit = 200
    latest_updated_at = now_utc
    latest_slug = ""

    memos: List[Memo] = []
    while True:
        items = _fetch_updated_page(
            token=token,
            latest_updated_at_utc=latest_updated_at,
            latest_slug=latest_slug,
            limit=limit,
            tz_param=tz_param,
        )
        if not items:
            break

        parsed: List[Memo] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            memo = _memo_from_api(item, tz)
            if memo is None:
                continue
            parsed.append(memo)

        if not parsed:
            break

        for memo in parsed:
            mcur = _memo_cursor(memo)
            if _cursor_gt(mcur, (cutoff_ts, cutoff_slug)):
                memos.append(memo)
            else:
                break

        last = parsed[-1]
        last_cur = _memo_cursor(last)
        if _cursor_lt_eq(last_cur, (cutoff_ts, cutoff_slug)):
            break

        latest_updated_at = last_cur[0]
        latest_slug = last.slug
        if len(parsed) < limit:
            break

    if not memos:
        return 0

    slug_to_file: Dict[str, str] = state.get("slug_to_file") or {}
    if not isinstance(slug_to_file, dict):
        slug_to_file = {}

    memos.sort(key=lambda m: (m.created_at, m.slug))
    for memo in memos:
        if memo.deleted_at is not None:
            continue
        date_s = memo.created_at.strftime("%Y-%m-%d")
        category = _sanitize_filename_part(_pick_category(memo.tags), max_len=20)
        summary = _sanitize_filename_part(_summary_from_content(memo.content), max_len=40)
        base_name = f"{date_s}_{category}_{summary}.md"

        prev_rel = slug_to_file.get(memo.slug)
        prev_abs = os.path.join(target_dir, prev_rel) if isinstance(prev_rel, str) and prev_rel else None
        desired_abs = _ensure_unique_path(target_dir, base_name, memo.slug, prev_abs)

        if prev_abs and os.path.exists(prev_abs) and os.path.abspath(prev_abs) != os.path.abspath(desired_abs):
            os.replace(prev_abs, desired_abs)

        md = _make_markdown(memo, tz)
        _write_atomic(desired_abs, md)

        slug_to_file[memo.slug] = os.path.relpath(desired_abs, target_dir)

    newest = max(memos, key=lambda m: _memo_cursor(m))
    newest_cur = _memo_cursor(newest)
    state["cursor"] = {"latest_updated_at": newest_cur[0], "latest_slug": newest_cur[1]}
    state["slug_to_file"] = slug_to_file
    state["last_sync_at"] = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    _save_state_atomic(state_file, state)
    return len(memos)


def main(argv: Optional[List[str]] = None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--token-file", required=True)
    p.add_argument("--target-dir", required=True)
    p.add_argument("--state-file", required=True)
    p.add_argument("--since-days", type=int, default=1)
    p.add_argument("--tz", default="Asia/Shanghai")
    p.add_argument("--tz-param", default="8:0")
    args = p.parse_args(argv)

    try:
        token = _read_token(args.token_file)
    except Exception as e:
        _eprint(str(e))
        return 2

    try:
        count = _sync(
            token=token,
            target_dir=args.target_dir,
            state_file=args.state_file,
            since_days=max(0, int(args.since_days)),
            tz_name=str(args.tz),
            tz_param=str(args.tz_param),
        )
    except Exception as e:
        _eprint(f"sync failed: {e}")
        return 1

    sys.stdout.write(f"synced {count} memo(s)\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
