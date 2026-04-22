import argparse
import datetime as dt
import hashlib
import json
import os
import re
import sys
import urllib.parse
import urllib.request


SIGN_SALT = "dbbc3dd73364b4084c3a69346e0ce2b2"
UPDATED_API_URL = "https://flomoapp.com/api/v1/memo/updated/"
DEFAULT_LIMIT = 200


def _md5_hex(s: str) -> str:
    return hashlib.md5(s.encode("utf-8")).hexdigest()


def build_sign(params: dict[str, str]) -> str:
    items = []
    for k in sorted(params.keys()):
        v = params[k]
        if v != "":
            items.append(f"{k}={v}")
    raw = f"{'&'.join(items)}{SIGN_SALT}"
    return _md5_hex(raw)


def parse_flomo_dt(s: str, tz: dt.tzinfo) -> dt.datetime | None:
    if not s:
        return None
    try:
        return dt.datetime.strptime(s, "%Y-%m-%d %H:%M:%S").replace(tzinfo=tz)
    except ValueError:
        return None


def dt_to_utc_unix_seconds(d: dt.datetime) -> int:
    return int(d.astimezone(dt.timezone.utc).timestamp())


def safe_filename_segment(s: str, max_len: int) -> str:
    s = re.sub(r"\s+", " ", s).strip()
    s = re.sub(r"[\\/:*?\"<>|]", "_", s)
    s = s.replace("\u0000", "")
    s = s.strip(" ._")
    if not s:
        s = "未命名"
    if len(s) > max_len:
        s = s[:max_len].rstrip(" ._")
    return s


def summary_from_content(content: str, max_len: int) -> str:
    t = content.replace("\r\n", "\n").replace("\r", "\n")
    t = re.sub(r"#\S+", "", t)
    t = re.sub(r"\n+", " ", t).strip()
    return safe_filename_segment(t, max_len)


def pick_category(tags: list[str]) -> str:
    preferred = [
        "产品思考",
        "技术思考",
        "灵感",
        "读书笔记",
        "生活",
    ]
    tag_set = {t.strip() for t in tags if t and t.strip()}
    for p in preferred:
        if p in tag_set:
            return p
    return next(iter(tag_set), "未分类")


def yaml_inline_list(items: list[str]) -> str:
    def q(x: str) -> str:
        x = x.replace("\\", "\\\\").replace("\"", "\\\"")
        return f"\"{x}\""

    return "[" + ", ".join(q(i) for i in items) + "]"


def http_get_json(url: str, token: str) -> dict:
    req = urllib.request.Request(url, method="GET")
    req.add_header("User-Agent", "Mozilla/5.0 (Windows NT 10.0; Win64; x64)")
    req.add_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(req, timeout=30) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
    return json.loads(raw)


def fetch_updated_page(
    token: str,
    latest_updated_at_utc: int,
    latest_slug: str,
    limit: int,
    tz_param: str,
) -> list[dict]:
    params = {
        "limit": str(limit),
        "latest_updated_at": str(latest_updated_at_utc),
        "latest_slug": latest_slug or "",
        "tz": tz_param,
        "timestamp": str(int(dt.datetime.now(dt.timezone.utc).timestamp())),
        "api_key": "flomo_web",
        "app_version": "4.0",
        "platform": "web",
        "webp": "1",
    }
    sign = build_sign(params)
    q = dict(params)
    q["sign"] = sign
    url = UPDATED_API_URL + "?" + urllib.parse.urlencode(q)
    payload = http_get_json(url, token)
    if payload.get("code") != 0:
        raise RuntimeError(f"flomo error: code={payload.get('code')}, message={payload.get('message')}")
    data = payload.get("data") or []
    if not isinstance(data, list):
        return []
    return data


def fetch_updated_memos(
    token: str,
    latest_updated_at_utc: int,
    latest_slug: str,
    limit: int,
    tz_param: str,
    cursor_tz: dt.tzinfo,
    max_pages: int,
) -> list[dict]:
    all_items: list[dict] = []
    cursor_updated_at = latest_updated_at_utc
    cursor_slug = latest_slug
    for _ in range(max_pages):
        page = fetch_updated_page(token, cursor_updated_at, cursor_slug, limit, tz_param)
        if not page:
            break
        all_items.extend(page)
        if len(page) < limit:
            break
        last = page[-1]
        last_updated_at = last.get("updated_at") or ""
        last_slug = last.get("slug") or ""
        if not last_updated_at:
            break
        last_dt = parse_flomo_dt(str(last_updated_at), cursor_tz)
        if not last_dt:
            break
        cursor_updated_at = dt_to_utc_unix_seconds(last_dt)
        cursor_slug = str(last_slug)
        if cursor_updated_at == latest_updated_at_utc and cursor_slug == latest_slug:
            break
    return all_items


def read_text_file(path: str) -> str:
    with open(path, "r", encoding="utf-8") as f:
        return f.read().strip()


def load_state(path: str) -> dict:
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_state(path: str, state: dict) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2, sort_keys=True)
    os.replace(tmp, path)


def ensure_dir(path: str) -> None:
    os.makedirs(path, exist_ok=True)


def write_note(target_dir: str, created_local: dt.datetime, category: str, summary: str, tags: list[str], body: str, slug: str) -> str:
    date_part = created_local.strftime("%Y-%m-%d")
    name = f"{date_part}_{safe_filename_segment(category, 20)}_{safe_filename_segment(summary, 40)}.md"
    path = os.path.join(target_dir, name)
    if os.path.exists(path):
        suffix = safe_filename_segment(str(slug)[:8], 8)
        path = os.path.join(target_dir, f"{date_part}_{safe_filename_segment(category, 20)}_{safe_filename_segment(summary, 34)}_{suffix}.md")

    created_str = created_local.strftime("%Y-%m-%d %H:%M")
    frontmatter = "\n".join(
        [
            "---",
            f"created: {created_str}",
            "source: flomo",
            f"tags: {yaml_inline_list(tags)}",
            "---",
            "",
        ]
    )
    content = frontmatter + body.strip() + "\n"
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)
    return path


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--token-file", default="/workspace/.secrets/flomo_token")
    p.add_argument("--target-dir", default="/workspace/思维碎片")
    p.add_argument("--state-file", default="/workspace/思维碎片/.flomo_sync_state.json")
    p.add_argument("--since-days", type=int, default=1)
    p.add_argument("--limit", type=int, default=DEFAULT_LIMIT)
    p.add_argument("--max-pages", type=int, default=10)
    p.add_argument("--tz", default="Asia/Shanghai")
    p.add_argument("--tz-param", default="8:0")
    p.add_argument("--dry-run", action="store_true")
    args = p.parse_args()

    ensure_dir(args.target_dir)

    if not os.path.exists(args.token_file):
        raise RuntimeError(f"token file not found: {args.token_file}")
    token = read_text_file(args.token_file)
    if not token:
        raise RuntimeError(f"token file is empty: {args.token_file}")

    local_tz = dt.timezone(dt.timedelta(hours=8)) if args.tz == "Asia/Shanghai" else dt.timezone.utc
    now_utc = dt.datetime.now(dt.timezone.utc)

    state = load_state(args.state_file)
    latest_updated_at_utc = int(state.get("latest_updated_at_utc") or 0)
    latest_slug = str(state.get("latest_slug") or "")
    if latest_updated_at_utc <= 0:
        latest_updated_at_utc = int((now_utc - dt.timedelta(days=int(args.since_days))).timestamp())
        latest_slug = ""

    memos = fetch_updated_memos(
        token=token,
        latest_updated_at_utc=latest_updated_at_utc,
        latest_slug=latest_slug,
        limit=int(args.limit),
        tz_param=str(args.tz_param),
        cursor_tz=local_tz,
        max_pages=int(args.max_pages),
    )

    newest_updated_at_utc = latest_updated_at_utc
    newest_slug = latest_slug
    wrote = 0

    for m in memos:
        deleted_at = str(m.get("deleted_at") or "")
        if deleted_at:
            continue
        slug = str(m.get("slug") or "")
        content = str(m.get("content") or "").strip()
        tags = m.get("tags") or []
        tags = [str(t) for t in tags if t]
        created_at = parse_flomo_dt(str(m.get("created_at") or ""), local_tz) or dt.datetime.now(local_tz)
        updated_at = parse_flomo_dt(str(m.get("updated_at") or ""), local_tz) or created_at
        updated_at_utc = dt_to_utc_unix_seconds(updated_at)

        if updated_at_utc > newest_updated_at_utc or (updated_at_utc == newest_updated_at_utc and slug > newest_slug):
            newest_updated_at_utc = updated_at_utc
            newest_slug = slug

        if not content:
            continue
        category = pick_category(tags)
        summary = summary_from_content(content, 40)

        if args.dry_run:
            wrote += 1
            continue

        write_note(
            target_dir=args.target_dir,
            created_local=created_at,
            category=category,
            summary=summary,
            tags=tags,
            body=content,
            slug=slug,
        )
        wrote += 1

    if not args.dry_run and (newest_updated_at_utc != latest_updated_at_utc or newest_slug != latest_slug):
        save_state(args.state_file, {"latest_updated_at_utc": newest_updated_at_utc, "latest_slug": newest_slug})

    print(f"synced_notes={wrote}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as e:
        print(str(e), file=sys.stderr)
        raise SystemExit(1)
