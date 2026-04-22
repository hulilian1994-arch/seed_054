import argparse
import hashlib
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

try:
    from zoneinfo import ZoneInfo
except Exception:
    ZoneInfo = None


SIGN_SALT = "dbbc3dd73364b4084c3a69346e0ce2b2"
API_BASE = "https://flomoapp.com/api/v1/memo/updated/"


@dataclass(frozen=True)
class Memo:
    slug: str
    content: str
    tags: list[str]
    created_at: datetime
    updated_at: datetime
    deleted_at: datetime | None


def _read_nonempty_text_file(path: Path) -> str:
    if not path.exists():
        raise FileNotFoundError(str(path))
    text = path.read_text(encoding="utf-8").strip()
    if not text:
        raise ValueError(f"empty file: {path}")
    return text


def _load_state(path: Path) -> dict:
    if not path.exists():
        return {"version": 1, "latest_updated_at": 0, "latest_slug": "", "slug_to_file": {}}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        return {"version": 1, "latest_updated_at": 0, "latest_slug": "", "slug_to_file": {}}
    data.setdefault("version", 1)
    data.setdefault("latest_updated_at", 0)
    data.setdefault("latest_slug", "")
    data.setdefault("slug_to_file", {})
    if not isinstance(data["slug_to_file"], dict):
        data["slug_to_file"] = {}
    return data


def _atomic_write_text(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _md5_hex(s: str) -> str:
    return hashlib.md5(s.encode("utf-8")).hexdigest()


def _sign(params: dict[str, str]) -> str:
    items = []
    for k in sorted(params.keys()):
        v = params.get(k, "")
        if v != "":
            items.append(f"{k}={v}")
    return _md5_hex("&".join(items) + SIGN_SALT)


def _http_get_json(url: str, token: str, timeout_s: int = 30) -> dict:
    req = urllib.request.Request(url, method="GET")
    req.add_header("User-Agent", "Mozilla/5.0 (X11; Linux x86_64)")
    req.add_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(req, timeout=timeout_s) as resp:
        body = resp.read()
    return json.loads(body.decode("utf-8"))


def _parse_flomo_dt(s: str, tz: timezone) -> datetime:
    s = (s or "").strip()
    if not s:
        raise ValueError("empty datetime")
    dt = datetime.strptime(s, "%Y-%m-%d %H:%M:%S")
    return dt.replace(tzinfo=tz)


def _fetch_updated_page(
    *,
    token: str,
    latest_updated_at_utc_s: int,
    latest_slug: str,
    limit: int,
    tz_param: str,
    parse_tz: timezone,
) -> list[Memo]:
    now_s = int(time.time())
    params = {
        "limit": str(limit),
        "latest_updated_at": str(int(latest_updated_at_utc_s)),
        "latest_slug": latest_slug or "",
        "tz": tz_param,
        "timestamp": str(now_s),
        "api_key": "flomo_web",
        "app_version": "4.0",
        "platform": "web",
        "webp": "1",
    }
    params["sign"] = _sign(params)
    url = API_BASE + "?" + urllib.parse.urlencode(params)
    resp = _http_get_json(url, token)
    if resp.get("code") != 0:
        raise RuntimeError(f'flomo api error: code={resp.get("code")} message={resp.get("message")}')
    data = resp.get("data") or []
    if not isinstance(data, list):
        return []
    tz = parse_tz
    ret: list[Memo] = []
    for row in data:
        if not isinstance(row, dict):
            continue
        tags = row.get("tags") or []
        if not isinstance(tags, list):
            tags = []
        created_at = _parse_flomo_dt(row.get("created_at", ""), tz)
        updated_at = _parse_flomo_dt(row.get("updated_at", ""), tz)
        deleted_at_raw = (row.get("deleted_at") or "").strip()
        deleted_at = None
        if deleted_at_raw:
            try:
                deleted_at = _parse_flomo_dt(deleted_at_raw, tz)
            except Exception:
                deleted_at = None
        ret.append(
            Memo(
                slug=str(row.get("slug") or ""),
                content=str(row.get("content") or ""),
                tags=[str(t) for t in tags if t is not None],
                created_at=created_at,
                updated_at=updated_at,
                deleted_at=deleted_at,
            )
        )
    return ret


def _fetch_all_updated(
    *,
    token: str,
    cursor_updated_at_utc_s: int,
    cursor_slug: str,
    tz_param: str,
    parse_tz: timezone,
) -> list[Memo]:
    limit = 200
    all_memos: list[Memo] = []
    latest_updated_at = cursor_updated_at_utc_s
    latest_slug = cursor_slug or ""
    while True:
        page = _fetch_updated_page(
            token=token,
            latest_updated_at_utc_s=latest_updated_at,
            latest_slug=latest_slug,
            limit=limit,
            tz_param=tz_param,
            parse_tz=parse_tz,
        )
        all_memos.extend(page)
        if len(page) < limit:
            break
        last = page[-1]
        latest_updated_at = int(last.updated_at.astimezone(timezone.utc).timestamp())
        latest_slug = last.slug
    return all_memos


_FILENAME_BAD_CHARS = re.compile(r'[\\/:*?"<>|\n\r\t]+')
_MULTI_SPACE = re.compile(r"\s+")


def _clean_filename_component(s: str) -> str:
    s = _FILENAME_BAD_CHARS.sub(" ", s)
    s = s.replace("_", " ")
    s = _MULTI_SPACE.sub(" ", s).strip()
    return s or "未命名"


def _pick_category(tags: list[str]) -> str:
    if not tags:
        return "未分类"
    return _clean_filename_component(tags[0])


def _summarize_one_line(content: str, max_len: int = 24) -> str:
    text = content.strip()
    if not text:
        return "空"
    text = text.replace("\r\n", "\n")
    parts = [p.strip() for p in text.split("\n") if p.strip()]
    text = parts[0] if parts else text
    text = re.sub(r"https?://\S+", "", text)
    text = _MULTI_SPACE.sub(" ", text).strip()
    text = _clean_filename_component(text)
    if len(text) > max_len:
        text = text[:max_len].rstrip()
    return text or "未命名"


def _strip_hashtag_tags(content: str, tags: list[str]) -> str:
    if not tags:
        return content.strip() + "\n"
    out = content
    for t in tags:
        if not t:
            continue
        out = re.sub(rf"(?<!\w)#{re.escape(t)}(?!\w)", "", out)
    out = re.sub(r"[ \t]+", " ", out)
    out = re.sub(r" *\n *", "\n", out)
    return out.strip() + "\n"


def _yaml_quote_scalar(s: str) -> str:
    if s == "":
        return '""'
    if re.search(r"[:\[\]\{\},#&*!|>'\"%@`]", s) or s.strip() != s or " " in s:
        return json.dumps(s, ensure_ascii=False)
    return s


def _yaml_inline_list(items: list[str]) -> str:
    return "[" + ", ".join(_yaml_quote_scalar(i) for i in items) + "]"


def _build_markdown(memo: Memo, created_local: datetime) -> str:
    created_str = created_local.strftime("%Y-%m-%d %H:%M")
    fm = "\n".join(
        [
            "---",
            f"created: {created_str}",
            "source: flomo",
            f"tags: {_yaml_inline_list(memo.tags)}",
            "---",
            "",
        ]
    )
    body = _strip_hashtag_tags(memo.content, memo.tags)
    return fm + body


def _ensure_unique_filename(
    *,
    target_dir: Path,
    base_name: str,
    slug: str,
    slug_to_file: dict,
) -> str:
    existing = slug_to_file.get(slug)
    if isinstance(existing, str) and existing:
        return existing

    candidate = base_name
    path = target_dir / candidate
    if not path.exists():
        return candidate

    suffix = slug[:8] if slug else str(int(time.time()))
    candidate2 = re.sub(r"\.md$", "", candidate) + f"_{suffix}.md"
    if not (target_dir / candidate2).exists():
        return candidate2

    i = 2
    while True:
        candidate3 = re.sub(r"\.md$", "", candidate) + f"_{suffix}_{i}.md"
        if not (target_dir / candidate3).exists():
            return candidate3
        i += 1


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--token-file", required=True)
    parser.add_argument("--target-dir", required=True)
    parser.add_argument("--state-file", required=True)
    parser.add_argument("--since-days", type=int, default=1)
    parser.add_argument("--tz", default="Asia/Shanghai")
    parser.add_argument("--tz-param", default="8:0")
    args = parser.parse_args()

    token_file = Path(args.token_file)
    try:
        token = _read_nonempty_text_file(token_file)
    except FileNotFoundError:
        print(f"ERROR: token file not found: {token_file}", file=sys.stderr)
        return 2
    except ValueError:
        print(f"ERROR: token file is empty: {token_file}", file=sys.stderr)
        return 2

    target_dir = Path(args.target_dir)
    state_file = Path(args.state_file)

    target_dir.mkdir(parents=True, exist_ok=True)
    state_file.parent.mkdir(parents=True, exist_ok=True)

    state = _load_state(state_file)
    cursor_updated_at = int(state.get("latest_updated_at") or 0)
    cursor_slug = str(state.get("latest_slug") or "")
    slug_to_file = state.get("slug_to_file") or {}

    tz = timezone.utc
    if ZoneInfo is not None:
        try:
            tz = ZoneInfo(args.tz)
        except Exception:
            tz = timezone.utc

    if cursor_updated_at <= 0:
        now_local = datetime.now(tz)
        start_local = now_local - timedelta(days=max(args.since_days, 0))
        cursor_updated_at = int(start_local.astimezone(timezone.utc).timestamp())
        cursor_slug = ""

    memos = _fetch_all_updated(
        token=token,
        cursor_updated_at_utc_s=cursor_updated_at,
        cursor_slug=cursor_slug,
        tz_param=str(args.tz_param),
        parse_tz=tz,
    )

    max_updated_at = cursor_updated_at
    max_slug = cursor_slug
    wrote = 0

    for memo in memos:
        updated_at_utc_s = int(memo.updated_at.astimezone(timezone.utc).timestamp())
        if updated_at_utc_s > max_updated_at or (updated_at_utc_s == max_updated_at and memo.slug > (max_slug or "")):
            max_updated_at = updated_at_utc_s
            max_slug = memo.slug

        if memo.deleted_at is not None:
            continue
        if not memo.slug:
            continue

        created_local = memo.created_at.astimezone(tz)
        date_part = created_local.strftime("%Y-%m-%d")
        category = _clean_filename_component(_pick_category(memo.tags)).replace(" ", "")
        summary = _clean_filename_component(_summarize_one_line(memo.content)).replace(" ", "")
        base_name = f"{date_part}_{category}_{summary}.md"

        filename = _ensure_unique_filename(target_dir=target_dir, base_name=base_name, slug=memo.slug, slug_to_file=slug_to_file)
        md = _build_markdown(memo, created_local)
        _atomic_write_text(target_dir / filename, md)
        slug_to_file[memo.slug] = filename
        wrote += 1

    state["latest_updated_at"] = int(max_updated_at)
    state["latest_slug"] = str(max_slug or "")
    state["slug_to_file"] = slug_to_file
    _atomic_write_text(state_file, json.dumps(state, ensure_ascii=False, indent=2) + "\n")

    print(json.dumps({"fetched": len(memos), "written": wrote, "latest_updated_at": state["latest_updated_at"], "latest_slug": state["latest_slug"]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
