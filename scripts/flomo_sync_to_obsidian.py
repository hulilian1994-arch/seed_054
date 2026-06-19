import argparse
import hashlib
import html
from html.parser import HTMLParser
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo


FLOMO_UPDATED_ENDPOINT = "https://flomoapp.com/api/v1/memo/updated/"
FLOMO_SIGN_SECRET = "dbbc3dd73364b4084c3a69346e0ce2b2"


def _read_token(token_file: str) -> str:
    try:
        with open(token_file, "r", encoding="utf-8") as f:
            token = f.read().strip()
    except FileNotFoundError:
        raise ValueError(f"token 文件不存在: {token_file}")
    if not token:
        raise ValueError(f"token 文件为空: {token_file}")
    if token.lower().startswith("bearer "):
        token = token.split(None, 1)[1].strip()
    if not token:
        raise ValueError(f"token 文件无效: {token_file}")
    return token


def _load_json(path: str) -> dict:
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return {}


def _atomic_write_json(path: str, data: dict) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp_path = f"{path}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2, sort_keys=True)
        f.write("\n")
    os.replace(tmp_path, path)


def _slugify_filename_part(s: str) -> str:
    s = s.strip()
    s = re.sub(r"\s+", " ", s)
    s = s.replace("/", "-").replace("\\", "-")
    s = re.sub(r'[<>:"|?*\x00-\x1f]', "-", s)
    s = s.replace(" ", "")
    s = re.sub(r"-{2,}", "-", s).strip("-")
    return s or "未命名"


def _extract_summary(markdown_text: str, max_len: int = 18) -> str:
    text = markdown_text.strip()
    if not text:
        return "空"
    first_line = ""
    for line in text.splitlines():
        line = line.strip()
        if line:
            first_line = line
            break
    first_line = re.sub(r"^\s*[-*+]\s+", "", first_line)
    first_line = re.sub(r"^\s*#+\s*", "", first_line)
    first_line = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", first_line)
    tokens = re.findall(r"[A-Za-z0-9\u4e00-\u9fff]+", first_line)
    compact = "".join(tokens)
    return (compact[:max_len] or "空").strip()


class _HtmlToMarkdown(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self._out: list[str] = []
        self._link_stack: list[tuple[str, list[str]]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        attrs_dict = {k.lower(): (v or "") for k, v in attrs}
        if tag == "br":
            self._out.append("\n")
            return
        if tag in {"p", "div", "section", "blockquote"}:
            if self._out and not self._out[-1].endswith("\n"):
                self._out.append("\n")
            return
        if tag == "li":
            if self._out and not self._out[-1].endswith("\n"):
                self._out.append("\n")
            self._out.append("- ")
            return
        if tag == "a":
            href = attrs_dict.get("href", "").strip()
            self._link_stack.append((href, []))
            return
        if tag == "img":
            src = attrs_dict.get("src", "").strip()
            alt = attrs_dict.get("alt", "").strip()
            if src:
                alt = alt or "image"
                self._out.append(f"![{alt}]({src})")
            return

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in {"p", "div", "section", "blockquote", "li"}:
            if self._out and not self._out[-1].endswith("\n"):
                self._out.append("\n")
            return
        if tag == "a":
            if not self._link_stack:
                return
            href, parts = self._link_stack.pop()
            text = "".join(parts).strip()
            if not text:
                text = href
            if href:
                self._out.append(f"[{text}]({href})")
            else:
                self._out.append(text)
            return

    def handle_data(self, data: str) -> None:
        if not data:
            return
        data = html.unescape(data)
        if self._link_stack:
            self._link_stack[-1][1].append(data)
        else:
            self._out.append(data)

    def handle_entityref(self, name: str) -> None:
        self.handle_data(f"&{name};")

    def handle_charref(self, name: str) -> None:
        self.handle_data(f"&#{name};")

    def get_markdown(self) -> str:
        text = "".join(self._out)
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        text = re.sub(r"\n{3,}", "\n\n", text)
        return text.strip() + "\n"


def _html_to_markdown(content_html: str) -> str:
    parser = _HtmlToMarkdown()
    parser.feed(content_html or "")
    parser.close()
    return parser.get_markdown()


def _parse_flomo_dt(dt_str: str, tz: ZoneInfo) -> datetime:
    dt = datetime.strptime(dt_str, "%Y-%m-%d %H:%M:%S")
    return dt.replace(tzinfo=tz)


def _build_sign(params: dict) -> str:
    items: list[str] = []
    for k in sorted(params.keys()):
        v = params[k]
        if v is None or v == "" or v is False:
            continue
        if isinstance(v, list):
            for vv in sorted(str(x) for x in v):
                items.append(f"{k}[]={vv}")
        else:
            items.append(f"{k}={v}")
    raw = "&".join(items) + FLOMO_SIGN_SECRET
    return hashlib.md5(raw.encode("utf-8")).hexdigest()


def _http_get_json(url: str, params: dict, token: str) -> object:
    query = urllib.parse.urlencode(params, doseq=True)
    req = urllib.request.Request(f"{url}?{query}")
    req.add_header("Authorization", f"Bearer {token}")
    req.add_header("Accept", "application/json")
    with urllib.request.urlopen(req, timeout=30) as resp:
        body = resp.read()
    try:
        return json.loads(body.decode("utf-8"))
    except Exception:
        return json.loads(body.decode("utf-8-sig"))


def _iter_updated_memos(
    *,
    token: str,
    tz_param: str,
    tz: ZoneInfo,
    latest_updated_at: int,
    latest_slug: str,
    limit: int = 200,
) -> tuple[list[dict], int, str]:
    memos: list[dict] = []
    cursor_updated_at = int(latest_updated_at)
    cursor_slug = latest_slug or ""

    while True:
        timestamp = int(time.time())
        params = {
            "limit": int(limit),
            "latest_updated_at": int(cursor_updated_at),
            "latest_slug": cursor_slug,
            "tz": tz_param,
            "timestamp": timestamp,
            "api_key": "flomo_web",
            "app_version": "4.0",
            "platform": "web",
            "webp": 1,
        }
        params["sign"] = _build_sign(params)

        try:
            data = _http_get_json(FLOMO_UPDATED_ENDPOINT, params, token)
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                raise RuntimeError("flomo 鉴权失败（401/403），请检查 token 是否过期")
            raise RuntimeError(f"flomo HTTP 错误: {e.code}")
        except urllib.error.URLError as e:
            raise RuntimeError(f"flomo 网络错误: {e.reason}")

        if isinstance(data, dict) and "data" in data:
            if data.get("code", 0) not in (0, None):
                raise RuntimeError(f"flomo API 返回错误: {data.get('message') or data.get('msg') or data.get('code')}")
            page = data.get("data") or []
        else:
            page = data or []

        if not isinstance(page, list):
            raise RuntimeError("flomo API 响应格式异常")

        if not page:
            break

        memos.extend(page)

        last = page[-1]
        cursor_slug = str(last.get("slug") or cursor_slug)
        last_updated_at = last.get("updated_at") or last.get("created_at")
        if last_updated_at:
            dt = _parse_flomo_dt(str(last_updated_at), tz)
            cursor_updated_at = int(dt.timestamp())

        if len(page) < limit:
            break

    return memos, cursor_updated_at, cursor_slug


@dataclass
class _State:
    latest_updated_at: int
    latest_slug: str
    slug_to_file: dict[str, str]
    slug_to_updated_at: dict[str, str]


def _load_state(path: str) -> _State:
    raw = _load_json(path)
    return _State(
        latest_updated_at=int(raw.get("latest_updated_at") or 0),
        latest_slug=str(raw.get("latest_slug") or ""),
        slug_to_file=dict(raw.get("slug_to_file") or {}),
        slug_to_updated_at=dict(raw.get("slug_to_updated_at") or {}),
    )


def _state_to_json(state: _State) -> dict:
    return {
        "latest_slug": state.latest_slug,
        "latest_updated_at": state.latest_updated_at,
        "slug_to_file": state.slug_to_file,
        "slug_to_updated_at": state.slug_to_updated_at,
    }


def _ensure_unique_filename(target_dir: str, filename: str, slug: str) -> str:
    base, ext = os.path.splitext(filename)
    candidate = filename
    if not os.path.exists(os.path.join(target_dir, candidate)):
        return candidate
    candidate = f"{base}_{slug}{ext}"
    if not os.path.exists(os.path.join(target_dir, candidate)):
        return candidate
    for i in range(2, 1000):
        candidate = f"{base}_{slug}_{i}{ext}"
        if not os.path.exists(os.path.join(target_dir, candidate)):
            return candidate
    raise RuntimeError("文件重名过多，无法生成唯一文件名")


def _write_memo_markdown(
    *,
    memo: dict,
    target_dir: str,
    tz: ZoneInfo,
    state: _State,
) -> str:
    slug = str(memo.get("slug") or "").strip()
    if not slug:
        raise RuntimeError("memo 缺少 slug")

    created_at_str = str(memo.get("created_at") or "").strip()
    updated_at_str = str(memo.get("updated_at") or created_at_str).strip()
    if not created_at_str:
        raise RuntimeError(f"memo 缺少 created_at: {slug}")

    created_dt = _parse_flomo_dt(created_at_str, tz)
    content_md = _html_to_markdown(str(memo.get("content") or ""))

    tags = memo.get("tags") or []
    tags = [str(t).strip() for t in tags if str(t).strip()]

    category = tags[0] if tags else "未分类"
    if "/" in category:
        category = category.split("/")[-1]

    summary = _extract_summary(content_md)

    date_part = created_dt.strftime("%Y-%m-%d")
    filename_base = f"{date_part}_{_slugify_filename_part(category)}_{_slugify_filename_part(summary)}"
    desired = f"{filename_base}.md"

    old = state.slug_to_file.get(slug)
    if old:
        if old != desired:
            desired = _ensure_unique_filename(target_dir, desired, slug)
            old_path = os.path.join(target_dir, old)
            if os.path.exists(old_path):
                os.remove(old_path)
    else:
        desired = _ensure_unique_filename(target_dir, desired, slug)

    frontmatter = {
        "created": created_dt.strftime("%Y-%m-%d %H:%M"),
        "source": "flomo",
        "tags": tags,
    }
    md = "---\n"
    md += f"created: {frontmatter['created']}\n"
    md += f"source: {frontmatter['source']}\n"
    md += "tags: [" + ", ".join(tags) + "]\n"
    md += "---\n\n"
    md += content_md

    os.makedirs(target_dir, exist_ok=True)
    out_path = os.path.join(target_dir, desired)
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(md)

    state.slug_to_file[slug] = desired
    state.slug_to_updated_at[slug] = updated_at_str
    return desired


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--token-file", required=True)
    p.add_argument("--target-dir", required=True)
    p.add_argument("--state-file", required=True)
    p.add_argument("--since-days", type=int, default=1)
    p.add_argument("--tz", default="Asia/Shanghai")
    p.add_argument("--tz-param", required=True)
    args = p.parse_args(argv)

    try:
        token = _read_token(args.token_file)
    except ValueError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1

    tz = ZoneInfo(args.tz)
    state = _load_state(args.state_file)
    if state.latest_updated_at <= 0:
        since_dt = datetime.now(tz) - timedelta(days=max(0, int(args.since_days)))
        state.latest_updated_at = int(since_dt.timestamp())
        state.latest_slug = ""

    try:
        memos, new_latest_updated_at, new_latest_slug = _iter_updated_memos(
            token=token,
            tz_param=args.tz_param,
            tz=tz,
            latest_updated_at=state.latest_updated_at,
            latest_slug=state.latest_slug,
        )
    except Exception as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1

    created = 0
    changed = 0
    skipped = 0
    for memo in memos:
        slug = str(memo.get("slug") or "").strip()
        if not slug:
            continue
        updated_at_str = str(memo.get("updated_at") or memo.get("created_at") or "").strip()
        if state.slug_to_updated_at.get(slug) == updated_at_str:
            skipped += 1
            continue
        is_new = slug not in state.slug_to_updated_at
        try:
            _write_memo_markdown(memo=memo, target_dir=args.target_dir, tz=tz, state=state)
        except Exception as e:
            print(f"ERROR: 写入失败 slug={slug}: {e}", file=sys.stderr)
            return 1
        if is_new:
            created += 1
        else:
            changed += 1

    state.latest_updated_at = int(new_latest_updated_at)
    state.latest_slug = str(new_latest_slug or "")
    _atomic_write_json(args.state_file, _state_to_json(state))

    total = len(memos)
    print(
        json.dumps(
            {
                "fetched": total,
                "created": created,
                "updated": changed,
                "skipped": skipped,
                "state_file": args.state_file,
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
