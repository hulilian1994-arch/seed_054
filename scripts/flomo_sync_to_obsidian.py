#!/usr/bin/env python3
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

try:
    from zoneinfo import ZoneInfo
except Exception:
    ZoneInfo = None


DEFAULT_API_URL = "https://flomoapp.com/api/v1/memo/"


def _eprint(msg: str) -> None:
    sys.stderr.write(msg.rstrip("\n") + "\n")


def read_token(token_file: str) -> str:
    try:
        with open(token_file, "r", encoding="utf-8") as f:
            token = (f.read() or "").strip()
    except FileNotFoundError:
        raise ValueError(f"token 文件不存在：{token_file}")
    if not token:
        raise ValueError(f"token 文件为空：{token_file}")
    if token.lower().startswith("bearer "):
        token = token[7:].strip()
    if not token:
        raise ValueError(f"token 文件为空：{token_file}")
    return token


def parse_tz(tz_name: str | None, tz_param: str | None) -> dt.tzinfo:
    if tz_name and ZoneInfo is not None:
        try:
            return ZoneInfo(tz_name)
        except Exception:
            pass
    if tz_param:
        m = re.fullmatch(r"\s*([+-]?\d+)\s*:\s*(\d+)\s*", tz_param)
        if m:
            hours = int(m.group(1))
            minutes = int(m.group(2))
            return dt.timezone(dt.timedelta(hours=hours, minutes=minutes))
    return dt.timezone.utc


def parse_iso_dt(value: str | None) -> dt.datetime | None:
    if not value:
        return None
    s = value.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        return dt.datetime.fromisoformat(s)
    except Exception:
        pass
    for fmt in ("%Y-%m-%d %H:%M:%S%z", "%Y-%m-%d %H:%M:%S"):
        try:
            d = dt.datetime.strptime(s, fmt)
            if d.tzinfo is None:
                d = d.replace(tzinfo=dt.timezone.utc)
            return d
        except Exception:
            continue
    return None


def dt_to_api_iso(d: dt.datetime) -> str:
    if d.tzinfo is None:
        d = d.replace(tzinfo=dt.timezone.utc)
    u = d.astimezone(dt.timezone.utc).replace(microsecond=0)
    return u.isoformat().replace("+00:00", "Z")


def slugify_for_filename(s: str, max_len: int = 60) -> str:
    s = re.sub(r"\s+", " ", s).strip()
    s = re.sub(r"[\\/:*?\"<>|]", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    s = s.replace(" ", "")
    if len(s) > max_len:
        s = s[:max_len].rstrip("_- ")
    return s or "memo"


def extract_hashtags_from_content(content: str) -> list[str]:
    tags = []
    for m in re.finditer(r"(?<!\w)#([\w\u4e00-\u9fff][\w\u4e00-\u9fff\-_/]*)", content or ""):
        t = m.group(1).strip()
        if t and t not in tags:
            tags.append(t)
    return tags


def pick_category(tags: list[str]) -> str:
    categories = ["产品思考", "技术思考", "灵感", "读书笔记", "生活"]
    norm = [t.lstrip("#").strip() for t in (tags or []) if t and t.strip()]
    for c in categories:
        if c in norm:
            return c
    return "未分类"


def one_line_summary(content: str) -> str:
    s = (content or "").strip()
    s = s.splitlines()[0] if s else ""
    s = re.sub(r"http[s]?://\S+", "", s)
    s = re.sub(r"(?<!\w)#([\w\u4e00-\u9fff][\w\u4e00-\u9fff\-_/]*)", "", s)
    s = re.sub(r"\s+", " ", s).strip()
    return slugify_for_filename(s, max_len=40)


def ensure_unique_path(path: str, slug: str) -> str:
    if not os.path.exists(path):
        return path
    base, ext = os.path.splitext(path)
    safe_slug = slugify_for_filename(slug, max_len=24)
    candidate = f"{base}__{safe_slug}{ext}"
    if not os.path.exists(candidate):
        return candidate
    digest = hashlib.sha1((base + safe_slug).encode("utf-8")).hexdigest()[:8]
    candidate = f"{base}__{safe_slug}-{digest}{ext}"
    if not os.path.exists(candidate):
        return candidate
    i = 2
    while True:
        candidate = f"{base}__{safe_slug}-{digest}-{i}{ext}"
        if not os.path.exists(candidate):
            return candidate
        i += 1


def atomic_write_text(path: str, text: str) -> None:
    d = os.path.dirname(path)
    tmp = os.path.join(d, f".{os.path.basename(path)}.tmp.{int(time.time()*1000)}")
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    os.replace(tmp, path)


def build_markdown(created_local: dt.datetime, tags: list[str], body: str) -> str:
    created_str = created_local.strftime("%Y-%m-%d %H:%M")
    tags_json = json.dumps(tags or [], ensure_ascii=False)
    return "\n".join(
        [
            "---",
            f"created: {created_str}",
            "source: flomo",
            f"tags: {tags_json}",
            "---",
            "",
            (body or "").rstrip() + "\n",
        ]
    )


@dataclass(frozen=True)
class Memo:
    memo_id: str
    content: str
    created_at: dt.datetime
    updated_at: dt.datetime
    tags: list[str]


def _extract_tags(field) -> list[str]:
    if field is None:
        return []
    if isinstance(field, list):
        if all(isinstance(x, str) for x in field):
            return [x.lstrip("#").strip() for x in field if x and x.strip()]
        if all(isinstance(x, dict) for x in field):
            out = []
            for x in field:
                v = x.get("name") or x.get("tag") or x.get("title")
                if isinstance(v, str) and v.strip():
                    t = v.lstrip("#").strip()
                    if t and t not in out:
                        out.append(t)
            return out
    if isinstance(field, str):
        return [field.lstrip("#").strip()] if field.strip() else []
    return []


def parse_memo(obj: dict, tz: dt.tzinfo) -> Memo | None:
    if not isinstance(obj, dict):
        return None
    memo_id = obj.get("id")
    if memo_id is None:
        memo_id = obj.get("slug") or obj.get("uuid")
    if memo_id is None:
        return None
    memo_id = str(memo_id)
    content = obj.get("content") or obj.get("text") or ""
    created_at = parse_iso_dt(obj.get("created_at") or obj.get("createdAt") or obj.get("created"))
    updated_at = parse_iso_dt(obj.get("updated_at") or obj.get("updatedAt") or obj.get("updated"))
    if created_at is None:
        return None
    if updated_at is None:
        updated_at = created_at
    if created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=dt.timezone.utc)
    if updated_at.tzinfo is None:
        updated_at = updated_at.replace(tzinfo=dt.timezone.utc)
    tags = _extract_tags(obj.get("tags") or obj.get("tag_list") or obj.get("tagList"))
    if not tags:
        tags = extract_hashtags_from_content(content)
    tags = [t for i, t in enumerate(tags) if t and t not in tags[:i]]
    return Memo(
        memo_id=memo_id,
        content=content,
        created_at=created_at.astimezone(tz),
        updated_at=updated_at.astimezone(dt.timezone.utc),
        tags=tags,
    )


def http_get_json(url: str, token: str, timeout_s: int = 30):
    req = urllib.request.Request(url)
    req.add_header("accept", "application/json")
    req.add_header("authorization", f"Bearer {token}")
    with urllib.request.urlopen(req, timeout=timeout_s) as resp:
        raw = resp.read()
    try:
        return json.loads(raw.decode("utf-8"))
    except Exception:
        return json.loads(raw.decode("utf-8-sig"))


def iter_memos(token: str, since_updated_at: dt.datetime | None, tz: dt.tzinfo) -> list[Memo]:
    limit = 50
    offset = 0
    out: list[Memo] = []
    next_url: str | None = None
    while True:
        if next_url is None:
            qs = {"limit": str(limit), "offset": str(offset)}
            if since_updated_at is not None:
                qs["updated_at__gte"] = dt_to_api_iso(since_updated_at)
            url = DEFAULT_API_URL + "?" + urllib.parse.urlencode(qs)
        else:
            url = next_url
        data = http_get_json(url, token=token)
        items = None
        if isinstance(data, list):
            items = data
        elif isinstance(data, dict):
            items = data.get("results") or data.get("data") or data.get("memos")
            next_url = data.get("next")
        if items is None:
            break
        n_before = len(out)
        for obj in items:
            m = parse_memo(obj, tz=tz)
            if m is not None:
                out.append(m)
        if isinstance(data, list):
            if len(items) < limit:
                break
            offset += limit
            continue
        if next_url:
            continue
        if len(items) < limit or len(out) == n_before:
            break
        offset += limit
    return out


def load_state(path: str) -> dict:
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f) or {}
    except FileNotFoundError:
        return {}
    except Exception:
        return {}


def save_state(path: str, state: dict) -> None:
    d = os.path.dirname(path)
    if d and not os.path.isdir(d):
        os.makedirs(d, exist_ok=True)
    atomic_write_text(path, json.dumps(state, ensure_ascii=False, indent=2) + "\n")


def compute_target_filename(target_dir: str, memo: Memo) -> str:
    date_part = memo.created_at.strftime("%Y-%m-%d")
    category = slugify_for_filename(pick_category(memo.tags), max_len=20)
    summary = one_line_summary(memo.content)
    name = f"{date_part}_{category}_{summary}.md"
    return os.path.join(target_dir, name)


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--token-file", required=True)
    p.add_argument("--target-dir", required=True)
    p.add_argument("--state-file", required=True)
    p.add_argument("--since-days", type=int, default=1)
    p.add_argument("--tz", default=None)
    p.add_argument("--tz-param", default=None)
    args = p.parse_args()

    try:
        token = read_token(args.token_file)
    except ValueError as e:
        _eprint(f"[ERROR] {e}")
        return 2

    tz = parse_tz(args.tz, args.tz_param)

    state = load_state(args.state_file)
    last_updated_at = parse_iso_dt(state.get("last_updated_at")) if isinstance(state, dict) else None
    if last_updated_at is not None and last_updated_at.tzinfo is None:
        last_updated_at = last_updated_at.replace(tzinfo=dt.timezone.utc)
    ids_at_cursor = state.get("ids_at_last_updated_at") if isinstance(state, dict) else None
    if not isinstance(ids_at_cursor, list):
        ids_at_cursor = []
    ids_at_cursor = [str(x) for x in ids_at_cursor]
    memo_map = state.get("memo_id_to_file") if isinstance(state, dict) else None
    if not isinstance(memo_map, dict):
        memo_map = {}

    if last_updated_at is None:
        now = dt.datetime.now(tz=tz)
        start_local = now - dt.timedelta(days=max(0, int(args.since_days)))
        since_updated_at = start_local.astimezone(dt.timezone.utc)
    else:
        since_updated_at = last_updated_at

    try:
        memos = iter_memos(token=token, since_updated_at=since_updated_at, tz=tz)
    except Exception as e:
        _eprint(f"[ERROR] 拉取 flomo 失败：{type(e).__name__}: {e}")
        return 3

    filtered: list[Memo] = []
    for m in memos:
        if m.updated_at < since_updated_at:
            continue
        if last_updated_at is not None and m.updated_at == last_updated_at and m.memo_id in ids_at_cursor:
            continue
        filtered.append(m)

    if not filtered:
        print("no changes")
        return 0

    os.makedirs(args.target_dir, exist_ok=True)

    planned_writes: list[tuple[Memo, str]] = []
    for memo in filtered:
        existing_path = memo_map.get(memo.memo_id)
        if isinstance(existing_path, str) and existing_path and os.path.exists(existing_path):
            target_path = existing_path
            computed = compute_target_filename(args.target_dir, memo)
            if os.path.abspath(computed) != os.path.abspath(target_path):
                candidate = ensure_unique_path(computed, slug=memo.memo_id)
                if not os.path.exists(candidate):
                    os.replace(target_path, candidate)
                    target_path = candidate
        else:
            computed = compute_target_filename(args.target_dir, memo)
            target_path = ensure_unique_path(computed, slug=memo.memo_id)
        planned_writes.append((memo, target_path))

    for memo, path in planned_writes:
        md = build_markdown(
            created_local=memo.created_at,
            tags=memo.tags,
            body=memo.content,
        )
        atomic_write_text(path, md)
        memo_map[memo.memo_id] = path

    max_updated = max(m.updated_at for m in filtered)
    ids_at_max = sorted({m.memo_id for m in filtered if m.updated_at == max_updated})

    new_state = {
        "version": 1,
        "last_updated_at": dt_to_api_iso(max_updated),
        "ids_at_last_updated_at": ids_at_max,
        "memo_id_to_file": memo_map,
    }
    save_state(args.state_file, new_state)

    print(f"written: {len(planned_writes)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

