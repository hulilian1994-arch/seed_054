import argparse
import datetime as dt
import hashlib
import html
import json
import os
import re
import sys
import tempfile
import time
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from zoneinfo import ZoneInfo


FLOMO_UPDATED_API = "https://flomoapp.com/api/v1/memo/updated/"
FLOMO_WEB_SIGN_SECRET = "dbbc3dd73364b4084c3a69346e0ce2b2"


class _HTMLToTextParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self._chunks: list[str] = []
        self._link_stack: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"br"}:
            self._chunks.append("\n")
            return
        if tag in {"p", "div"}:
            self._chunks.append("\n\n")
            return
        if tag in {"li"}:
            self._chunks.append("\n- ")
            return
        if tag == "img":
            attrs_dict = dict(attrs)
            alt = (attrs_dict.get("alt") or "").strip()
            src = (attrs_dict.get("src") or "").strip()
            if src:
                self._chunks.append(f"![{alt}]({src})")
            return
        if tag == "a":
            attrs_dict = dict(attrs)
            href = (attrs_dict.get("href") or "").strip()
            if href:
                self._chunks.append("[")
                self._link_stack.append(href)

    def handle_endtag(self, tag: str) -> None:
        if tag in {"p", "div"}:
            self._chunks.append("\n\n")
        if tag == "a":
            if self._link_stack:
                href = self._link_stack.pop()
                self._chunks.append(f"]({href})")
            else:
                self._chunks.append("]")

    def handle_data(self, data: str) -> None:
        if data:
            self._chunks.append(data)

    def handle_entityref(self, name: str) -> None:
        self._chunks.append(f"&{name};")

    def handle_charref(self, name: str) -> None:
        self._chunks.append(f"&#{name};")

    def text(self) -> str:
        raw = "".join(self._chunks)
        raw = html.unescape(raw)
        raw = raw.replace("\r\n", "\n").replace("\r", "\n")
        raw = re.sub(r"\n{3,}", "\n\n", raw).strip()
        return raw


def html_to_markdown(text: str) -> str:
    if not text:
        return ""
    parser = _HTMLToTextParser()
    parser.feed(text)
    parser.close()
    return parser.text()


def parse_flomo_time(value: str, tz: ZoneInfo) -> dt.datetime:
    value = (value or "").strip()
    if not value:
        raise ValueError("missing datetime")
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            parsed = dt.datetime.strptime(value, fmt)
            return parsed.replace(tzinfo=tz)
        except ValueError:
            continue
    raise ValueError(f"unsupported datetime format: {value}")


def compact_title(value: str, limit: int = 24) -> str:
    value = (value or "").strip()
    value = re.sub(r"\s+", "", value)
    value = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]+", "", value)
    if not value:
        return "无标题"
    return value[:limit]


def sanitize_filename_part(value: str) -> str:
    value = (value or "").strip()
    value = re.sub(r"[\\/:*?\"<>|\n\r\t]+", "_", value)
    value = value.strip(" .")
    return value or "未命名"


def read_token_file(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8") as f:
            token = (f.read() or "").strip()
    except FileNotFoundError as e:
        raise RuntimeError(f"token 文件不存在: {path}") from e
    if not token:
        raise RuntimeError(f"token 文件为空: {path}")
    if token.lower().startswith("bearer "):
        token = token.split(None, 1)[1].strip()
    if not token:
        raise RuntimeError(f"token 文件为空: {path}")
    return token


def load_state(path: str) -> dict:
    if not os.path.exists(path):
        return {"latest_updated_at": 0, "latest_slug": "", "memos": {}}
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict):
        return {"latest_updated_at": 0, "latest_slug": "", "memos": {}}
    data.setdefault("latest_updated_at", 0)
    data.setdefault("latest_slug", "")
    data.setdefault("memos", {})
    if not isinstance(data["memos"], dict):
        data["memos"] = {}
    return data


def atomic_write_json(path: str, data: dict) -> None:
    parent = os.path.dirname(path)
    os.makedirs(parent, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", delete=False, dir=parent) as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")
        tmp = f.name
    os.replace(tmp, path)


def _sign_params(params: dict) -> str:
    keys = sorted(params.keys())
    parts: list[str] = []
    for k in keys:
        v = params.get(k)
        if v is None or v is False:
            continue
        if isinstance(v, str) and v.strip() == "":
            continue
        if isinstance(v, (list, tuple, set)):
            values = sorted(str(x) for x in v if x is not None and str(x) != "")
            for item in values:
                parts.append(f"{k}[]={item}")
            continue
        parts.append(f"{k}={v}")
    raw = "&".join(parts) + FLOMO_WEB_SIGN_SECRET
    return hashlib.md5(raw.encode("utf-8")).hexdigest()


def _params_to_query(params: dict) -> list[tuple[str, str]]:
    query: list[tuple[str, str]] = []
    for k in sorted(params.keys()):
        v = params[k]
        if isinstance(v, (list, tuple, set)):
            values = sorted(str(x) for x in v)
            for item in values:
                query.append((f"{k}[]", item))
        else:
            query.append((k, str(v)))
    return query


def fetch_updated_page(
    token: str,
    latest_updated_at: int,
    latest_slug: str,
    tz_param: str,
    limit: int,
) -> list[dict]:
    timestamp = int(time.time())
    params = {
        "api_key": "flomo_web",
        "app_version": "4.0",
        "latest_slug": latest_slug or "",
        "latest_updated_at": int(latest_updated_at or 0),
        "limit": int(limit),
        "platform": "web",
        "timestamp": timestamp,
        "tz": tz_param,
        "webp": 1,
    }
    sign = _sign_params(params)
    query = _params_to_query(params) + [("sign", sign)]
    url = f"{FLOMO_UPDATED_API}?{urllib.parse.urlencode(query, doseq=True)}"

    req = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
        },
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        payload = resp.read()

    data = json.loads(payload.decode("utf-8"))
    if isinstance(data, list):
        return [x for x in data if isinstance(x, dict)]
    if isinstance(data, dict):
        for key in ("memos", "memo", "data", "results", "items"):
            value = data.get(key)
            if isinstance(value, list):
                return [x for x in value if isinstance(x, dict)]
        if "detail" in data and isinstance(data["detail"], str):
            raise RuntimeError(f"flomo API 错误: {data['detail']}")
    raise RuntimeError("flomo API 返回结构无法识别")


def fetch_updated_all(
    token: str,
    start_latest_updated_at: int,
    start_latest_slug: str,
    tz_param: str,
    tz: ZoneInfo,
    limit: int = 200,
) -> list[dict]:
    latest_updated_at = start_latest_updated_at
    latest_slug = start_latest_slug
    all_memos: list[dict] = []

    guard = 0
    while True:
        guard += 1
        if guard > 1000:
            raise RuntimeError("flomo 分页次数过多，疑似游标未前进")
        page = fetch_updated_page(
            token=token,
            latest_updated_at=latest_updated_at,
            latest_slug=latest_slug,
            tz_param=tz_param,
            limit=limit,
        )
        if not page:
            break
        all_memos.extend(page)
        last = page[-1]
        last_slug = (last.get("slug") or "").strip()
        last_updated_at = last.get("updated_at")
        if not last_slug or not last_updated_at:
            break
        last_updated_epoch = int(parse_flomo_time(str(last_updated_at), tz).timestamp())
        if last_updated_epoch == latest_updated_at and last_slug == latest_slug:
            break
        latest_slug = last_slug
        latest_updated_at = last_updated_epoch
        if len(page) < limit:
            break

    return all_memos


def extract_summary_and_category(tags: list[str], body: str) -> tuple[str, str]:
    tag_list = [(t or "").strip() for t in (tags or []) if (t or "").strip()]
    category = tag_list[0] if tag_list else "未分类"

    summary = ""
    if len(tag_list) >= 2:
        summary = "".join(tag_list[1:3])
    if not summary:
        first_line = ""
        for line in (body or "").splitlines():
            if line.strip():
                first_line = line.strip()
                break
        summary = first_line

    return sanitize_filename_part(category), sanitize_filename_part(compact_title(summary))


def format_yaml_inline_list(values: list[str]) -> str:
    if not values:
        return "[]"
    rendered = [json.dumps(v, ensure_ascii=False) for v in values]
    return "[" + ", ".join(rendered) + "]"


def build_markdown(
    created: dt.datetime,
    tags: list[str],
    body_md: str,
) -> str:
    created_str = created.strftime("%Y-%m-%d %H:%M")
    frontmatter = "\n".join(
        [
            "---",
            f"created: {created_str}",
            "source: flomo",
            f"tags: {format_yaml_inline_list(tags)}",
            "---",
            "",
        ]
    )
    body_md = (body_md or "").rstrip() + "\n"
    return frontmatter + body_md


def choose_filename(
    target_dir: str,
    date_str: str,
    category: str,
    summary: str,
    slug: str,
    state_memo_record: dict | None,
) -> tuple[str, str | None]:
    base = f"{date_str}_{category}_{summary}.md"
    base = sanitize_filename_part(base)
    base_path = os.path.join(target_dir, base)

    prev_rel: str | None = None
    if state_memo_record and isinstance(state_memo_record, dict):
        prev_rel = state_memo_record.get("path")
        if isinstance(prev_rel, str) and prev_rel.strip():
            prev_rel = prev_rel.strip()
        else:
            prev_rel = None

    if prev_rel:
        prev_abs = os.path.join(target_dir, prev_rel)
        if os.path.basename(prev_abs) == os.path.basename(base_path):
            return os.path.basename(base_path), prev_rel

    if not os.path.exists(base_path):
        return os.path.basename(base_path), prev_rel

    alt = f"{date_str}_{category}_{summary}_{slug}.md"
    alt = sanitize_filename_part(alt)
    alt_path = os.path.join(target_dir, alt)
    if not os.path.exists(alt_path):
        return os.path.basename(alt_path), prev_rel

    n = 2
    while True:
        name = sanitize_filename_part(f"{date_str}_{category}_{summary}_{slug}_{n}.md")
        if not os.path.exists(os.path.join(target_dir, name)):
            return name, prev_rel
        n += 1


def sync(
    token: str,
    target_dir: str,
    state_file: str,
    since_days: int,
    tz: ZoneInfo,
    tz_param: str,
) -> int:
    state = load_state(state_file)
    latest_updated_at = int(state.get("latest_updated_at") or 0)
    latest_slug = str(state.get("latest_slug") or "")

    backfill = max(0, since_days) * 86400
    start_latest_updated_at = max(0, latest_updated_at - backfill)

    memos = fetch_updated_all(
        token=token,
        start_latest_updated_at=start_latest_updated_at,
        start_latest_slug=latest_slug,
        tz_param=tz_param,
        tz=tz,
        limit=200,
    )

    os.makedirs(target_dir, exist_ok=True)

    created_count = 0
    updated_count = 0
    skipped_count = 0

    memos_by_slug: dict[str, dict] = {}
    for memo in memos:
        slug = (memo.get("slug") or "").strip()
        if slug:
            memos_by_slug[slug] = memo

    state_memos = state.get("memos") if isinstance(state.get("memos"), dict) else {}
    cursor_candidates: list[tuple[int, str]] = []

    for slug, memo in sorted(memos_by_slug.items(), key=lambda x: x[0]):
        created_at_raw = memo.get("created_at") or ""
        updated_at_raw = memo.get("updated_at") or ""
        created_at = parse_flomo_time(str(created_at_raw), tz)
        updated_at = parse_flomo_time(str(updated_at_raw), tz)
        cursor_candidates.append((int(updated_at.timestamp()), slug))

        tags = memo.get("tags") or []
        if not isinstance(tags, list):
            tags = []
        tags = [str(t) for t in tags if t is not None and str(t).strip()]

        body_md = html_to_markdown(str(memo.get("content") or ""))
        category, summary = extract_summary_and_category(tags, body_md)

        date_str = created_at.date().isoformat()
        state_record = state_memos.get(slug)
        filename, prev_rel = choose_filename(
            target_dir=target_dir,
            date_str=date_str,
            category=category,
            summary=summary,
            slug=slug,
            state_memo_record=state_record if isinstance(state_record, dict) else None,
        )
        abs_path = os.path.join(target_dir, filename)

        if prev_rel and prev_rel != filename:
            prev_abs = os.path.join(target_dir, prev_rel)
            if os.path.exists(prev_abs) and os.path.isfile(prev_abs):
                os.remove(prev_abs)

        content = build_markdown(created=created_at, tags=tags, body_md=body_md)

        old_content = None
        if os.path.exists(abs_path):
            with open(abs_path, "r", encoding="utf-8") as f:
                old_content = f.read()

        if old_content == content:
            skipped_count += 1
        else:
            with open(abs_path, "w", encoding="utf-8") as f:
                f.write(content)
            if old_content is None:
                created_count += 1
            else:
                updated_count += 1

        state_memos[slug] = {
            "path": filename,
            "created_at": str(created_at_raw),
            "updated_at": str(updated_at_raw),
        }

    if cursor_candidates:
        cursor_candidates.sort(key=lambda x: (x[0], x[1]))
        latest_updated_at, latest_slug = cursor_candidates[-1]

    state["latest_updated_at"] = int(latest_updated_at or state.get("latest_updated_at") or 0)
    state["latest_slug"] = str(latest_slug or state.get("latest_slug") or "")
    state["memos"] = state_memos
    atomic_write_json(state_file, state)

    sys.stdout.write(
        json.dumps(
            {
                "created": created_count,
                "updated": updated_count,
                "skipped": skipped_count,
                "total_fetched": len(memos),
            },
            ensure_ascii=False,
        )
        + "\n"
    )

    return 0


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser()
    p.add_argument("--token-file", required=True)
    p.add_argument("--target-dir", required=True)
    p.add_argument("--state-file", required=True)
    p.add_argument("--since-days", type=int, default=1)
    p.add_argument("--tz", default="Asia/Shanghai")
    p.add_argument("--tz-param", default="8:0")
    return p


def main() -> int:
    args = build_arg_parser().parse_args()

    try:
        token = read_token_file(args.token_file)
    except Exception as e:
        sys.stderr.write(str(e) + "\n")
        return 1

    try:
        tz = ZoneInfo(args.tz)
    except Exception:
        sys.stderr.write(f"无法识别时区: {args.tz}\n")
        return 1

    try:
        return sync(
            token=token,
            target_dir=args.target_dir,
            state_file=args.state_file,
            since_days=args.since_days,
            tz=tz,
            tz_param=args.tz_param,
        )
    except Exception as e:
        sys.stderr.write(str(e) + "\n")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
