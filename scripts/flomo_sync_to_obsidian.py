#!/usr/bin/env python3

import argparse
import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from html import unescape
from html.parser import HTMLParser
from typing import Any, Dict, Iterable, List, Optional, Tuple


FLOMO_UPDATED_API = "https://flomoapp.com/api/v1/memo/updated/"
FLOMO_WEB_SECRET = "dbbc3dd73364b4084c3a69346e0ce2b2"


class _HtmlToMarkdown(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self._out: List[str] = []
        self._href_stack: List[Optional[str]] = []
        self._a_text_stack: List[List[str]] = []

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        attrs_map = dict(attrs)
        tag = tag.lower()
        if tag in {"br"}:
            self._out.append("\n")
            return
        if tag in {"p", "div", "blockquote", "section"}:
            if self._out and not self._out[-1].endswith("\n\n"):
                if not self._out[-1].endswith("\n"):
                    self._out.append("\n")
                self._out.append("\n")
            return
        if tag in {"li"}:
            if self._out and not self._out[-1].endswith("\n"):
                self._out.append("\n")
            self._out.append("- ")
            return
        if tag in {"ul", "ol"}:
            if self._out and not self._out[-1].endswith("\n"):
                self._out.append("\n")
            return
        if tag == "a":
            href = attrs_map.get("href")
            self._href_stack.append(href)
            self._a_text_stack.append([])
            return
        if tag in {"strong", "b"}:
            self._out.append("**")
            return
        if tag in {"em", "i"}:
            self._out.append("_")
            return
        if tag == "code":
            self._out.append("`")
            return
        if tag == "img":
            src = attrs_map.get("src") or ""
            alt = attrs_map.get("alt") or ""
            src = src.strip()
            if src:
                self._out.append(f"![{alt}]({src})")
            return

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag == "a":
            href = self._href_stack.pop() if self._href_stack else None
            text_parts = self._a_text_stack.pop() if self._a_text_stack else []
            text = "".join(text_parts).strip()
            if href:
                if not text:
                    text = href
                self._out.append(f"[{text}]({href})")
            else:
                self._out.append(text)
            return
        if tag in {"strong", "b"}:
            self._out.append("**")
            return
        if tag in {"em", "i"}:
            self._out.append("_")
            return
        if tag == "code":
            self._out.append("`")
            return
        if tag in {"p", "div", "blockquote", "section", "li"}:
            if self._out and not self._out[-1].endswith("\n"):
                self._out.append("\n")
            return

    def handle_data(self, data: str) -> None:
        if not data:
            return
        if self._href_stack:
            self._a_text_stack[-1].append(unescape(data))
        else:
            self._out.append(unescape(data))

    def handle_entityref(self, name: str) -> None:
        self.handle_data(f"&{name};")

    def handle_charref(self, name: str) -> None:
        self.handle_data(f"&#{name};")

    def get_markdown(self) -> str:
        text = "".join(self._out)
        text = re.sub(r"[ \t]+\n", "\n", text)
        text = re.sub(r"\n{3,}", "\n\n", text)
        return text.strip()


def html_to_markdown(html: str) -> str:
    parser = _HtmlToMarkdown()
    parser.feed(html or "")
    parser.close()
    return parser.get_markdown()


def _tz_offset_from_param(tz_param: str) -> timezone:
    m = re.fullmatch(r"(-?\d+)\s*:\s*(\d+)", (tz_param or "").strip())
    if not m:
        return timezone.utc
    hours = int(m.group(1))
    minutes = int(m.group(2))
    sign = -1 if hours < 0 else 1
    return timezone(timedelta(hours=hours, minutes=sign * minutes))


def _parse_flomo_datetime(dt_str: Any, tzinfo: timezone) -> Optional[datetime]:
    if dt_str is None:
        return None
    if isinstance(dt_str, (int, float)):
        try:
            return datetime.fromtimestamp(float(dt_str), tz=timezone.utc)
        except Exception:
            return None
    s = str(dt_str).strip()
    if not s:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            naive = datetime.strptime(s, fmt)
            return naive.replace(tzinfo=tzinfo)
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(s).astimezone(tzinfo)
    except Exception:
        return None


def _flomo_sign(params: Dict[str, Any]) -> str:
    items: List[str] = []
    for k in sorted(params.keys()):
        v = params[k]
        if v is None:
            continue
        if v is False:
            continue
        if isinstance(v, str) and v == "":
            continue
        if isinstance(v, list):
            values = [str(x) for x in v if x is not None and x is not False and str(x) != ""]
            for vv in sorted(values):
                items.append(f"{k}[]={vv}")
        else:
            items.append(f"{k}={v}")
    raw = "&".join(items) + FLOMO_WEB_SECRET
    return hashlib.md5(raw.encode("utf-8")).hexdigest()


def _http_json(url: str, headers: Dict[str, str], timeout_s: int = 30) -> Any:
    req = urllib.request.Request(url=url, headers=headers, method="GET")
    with urllib.request.urlopen(req, timeout=timeout_s) as resp:
        data = resp.read()
        charset = resp.headers.get_content_charset() or "utf-8"
        text = data.decode(charset, errors="replace")
        return json.loads(text)


def _get_updated_memos(
    token: str,
    latest_updated_at: int,
    latest_slug: str,
    tz_param: str,
    limit: int = 200,
    max_retries: int = 3,
) -> List[Dict[str, Any]]:
    now_ts = int(time.time())
    params: Dict[str, Any] = {
        "limit": limit,
        "latest_updated_at": latest_updated_at,
        "latest_slug": latest_slug,
        "tz": tz_param,
        "timestamp": now_ts,
        "api_key": "flomo_web",
        "app_version": "4.0",
        "platform": "web",
        "webp": 1,
    }
    params["sign"] = _flomo_sign(params)
    url = FLOMO_UPDATED_API + "?" + urllib.parse.urlencode(params, doseq=True)
    headers = {"Authorization": f"Bearer {token}"}

    last_err: Optional[Exception] = None
    backoff_s = 1
    for _ in range(max_retries):
        try:
            payload = _http_json(url, headers=headers)
            if isinstance(payload, list):
                return payload
            if isinstance(payload, dict):
                if "data" in payload and isinstance(payload["data"], list):
                    return payload["data"]
                if "memos" in payload and isinstance(payload["memos"], list):
                    return payload["memos"]
                if payload.get("code") not in (None, 0):
                    raise RuntimeError(f"flomo api error: {payload.get('code')} {payload.get('message') or payload.get('msg')}")
            raise RuntimeError("unexpected flomo response")
        except urllib.error.HTTPError as e:
            last_err = e
            if e.code in (401, 403):
                raise RuntimeError("flomo token 无效或已过期") from e
            if e.code == 429:
                time.sleep(backoff_s)
                backoff_s *= 2
                continue
            raise
        except Exception as e:
            last_err = e
            time.sleep(backoff_s)
            backoff_s *= 2
    raise RuntimeError(f"请求 flomo 失败: {last_err}") from last_err


def _read_token_file(token_file: str) -> str:
    if not os.path.exists(token_file):
        raise FileNotFoundError(f"token 文件不存在: {token_file}")
    with open(token_file, "r", encoding="utf-8") as f:
        token = f.read().strip()
    if not token:
        raise ValueError(f"token 文件为空: {token_file}")
    if token.lower().startswith("bearer "):
        token = token.split(None, 1)[1].strip()
    if not token:
        raise ValueError(f"token 文件为空: {token_file}")
    return token


def _sanitize_filename_part(s: str) -> str:
    s = (s or "").strip()
    s = re.sub(r"\s+", " ", s)
    s = s.replace("/", "-").replace("\\", "-")
    s = re.sub(r'[<>:"|?*\n\r\t]', "", s)
    s = s.strip(" .")
    return s or "未命名"


def _summarize_one_line(text: str, max_len: int = 20) -> str:
    s = re.sub(r"\s+", " ", (text or "").strip())
    if len(s) <= max_len:
        return s
    return s[:max_len].rstrip()


def _yaml_quote(s: str) -> str:
    if s == "":
        return '""'
    if re.search(r"[:\[\]{}\n\r\t,#&*!|>'\"%@`]", s) or s.strip() != s:
        return json.dumps(s, ensure_ascii=False)
    return s


def _build_frontmatter(created_str: str, tags: List[str]) -> str:
    created_out = (created_str or "").strip()
    if len(created_out) >= 16:
        created_out = created_out[:16]
    tags_out = ", ".join(_yaml_quote(t) for t in tags)
    return "\n".join(
        [
            "---",
            f"created: {created_out}",
            "source: flomo",
            f"tags: [{tags_out}]",
            "---",
        ]
    )


@dataclass
class SyncState:
    latest_updated_at: int
    latest_slug: str
    slug_to_file: Dict[str, str]


def _load_state(state_file: str) -> Tuple[SyncState, bool]:
    if not os.path.exists(state_file):
        return SyncState(latest_updated_at=0, latest_slug="", slug_to_file={}), False
    try:
        with open(state_file, "r", encoding="utf-8") as f:
            raw = json.load(f)
        return (
            SyncState(
                latest_updated_at=int(raw.get("latest_updated_at") or 0),
                latest_slug=str(raw.get("latest_slug") or ""),
                slug_to_file=dict(raw.get("slug_to_file") or {}),
            ),
            True,
        )
    except Exception:
        return SyncState(latest_updated_at=0, latest_slug="", slug_to_file={}), False


def _atomic_write_json(path: str, obj: Any) -> None:
    tmp_path = path + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2, sort_keys=True)
        f.write("\n")
    os.replace(tmp_path, path)


def _ensure_within_dir(path: str, base_dir: str) -> None:
    base = os.path.realpath(base_dir)
    p = os.path.realpath(path)
    if not (p == base or p.startswith(base + os.sep)):
        raise ValueError("目标路径不在 target-dir 下")


def _choose_target_path(
    target_dir: str,
    date_str: str,
    category: str,
    summary: str,
    slug: str,
    slug_to_file: Dict[str, str],
) -> str:
    base_name = f"{date_str}_{category}_{summary}.md"
    base_name = _sanitize_filename_part(base_name)
    if not base_name.lower().endswith(".md"):
        base_name += ".md"
    candidate = os.path.join(target_dir, base_name)

    existing_path = slug_to_file.get(slug)
    if existing_path:
        existing_abs = os.path.join(target_dir, existing_path) if not os.path.isabs(existing_path) else existing_path
        existing_abs = os.path.realpath(existing_abs)
        if os.path.exists(existing_abs):
            if os.path.realpath(candidate) == existing_abs:
                return candidate
            return candidate

    if not os.path.exists(candidate):
        return candidate

    alt = os.path.join(target_dir, _sanitize_filename_part(base_name[:-3] + f"_{slug}.md"))
    if not os.path.exists(alt):
        return alt
    i = 2
    while True:
        alt2 = os.path.join(target_dir, _sanitize_filename_part(base_name[:-3] + f"_{slug}_{i}.md"))
        if not os.path.exists(alt2):
            return alt2
        i += 1


def _write_text_if_changed(path: str, text: str) -> bool:
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                old = f.read()
            if old == text:
                return False
        except Exception:
            pass
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return True


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--token-file", required=True)
    ap.add_argument("--target-dir", required=True)
    ap.add_argument("--state-file", required=True)
    ap.add_argument("--since-days", type=int, default=1)
    ap.add_argument("--tz", default="Asia/Shanghai")
    ap.add_argument("--tz-param", default="8:0")
    args = ap.parse_args()

    try:
        token = _read_token_file(args.token_file)
    except Exception as e:
        print(str(e), file=sys.stderr)
        return 2

    target_dir = args.target_dir
    if not os.path.isdir(target_dir):
        print(f"target-dir 不存在或不是目录: {target_dir}", file=sys.stderr)
        return 2

    state, state_exists = _load_state(args.state_file)
    tzinfo = _tz_offset_from_param(args.tz_param)

    if not state_exists:
        start_ts = int(time.time()) - max(0, int(args.since_days)) * 86400
        state.latest_updated_at = max(0, start_ts)
        state.latest_slug = ""

    overall_seen: set[str] = set()
    wrote = 0
    updated = 0
    skipped = 0

    cursor_updated_at = int(state.latest_updated_at or 0)
    cursor_slug = str(state.latest_slug or "")

    new_latest_updated_at = cursor_updated_at
    new_latest_slug = cursor_slug

    while True:
        memos = _get_updated_memos(
            token=token,
            latest_updated_at=cursor_updated_at,
            latest_slug=cursor_slug,
            tz_param=args.tz_param,
            limit=200,
        )
        if not memos:
            break

        for memo in memos:
            slug = str(memo.get("slug") or "").strip()
            if not slug or slug in overall_seen:
                continue
            overall_seen.add(slug)

            created_at_raw = memo.get("created_at")
            updated_at_raw = memo.get("updated_at")
            created_dt = _parse_flomo_datetime(created_at_raw, tzinfo)
            updated_dt = _parse_flomo_datetime(updated_at_raw, tzinfo)
            created_str = str(created_at_raw or "").strip()
            if created_dt:
                created_str = created_dt.strftime("%Y-%m-%d %H:%M:%S")

            updated_ts = int(updated_dt.timestamp()) if updated_dt else None
            if updated_ts is None:
                if isinstance(updated_at_raw, (int, float)):
                    updated_ts = int(updated_at_raw)
                else:
                    updated_ts = cursor_updated_at

            tags = memo.get("tags") or []
            tags = [str(t).lstrip("#").strip() for t in tags if str(t).strip()]

            category = "未分类"
            if tags:
                category = tags[0].split("/")[-1].strip() or tags[0].strip() or "未分类"

            date_str = created_str[:10] if len(created_str) >= 10 else datetime.now(tzinfo).strftime("%Y-%m-%d")

            content_md = html_to_markdown(str(memo.get("content") or ""))
            summary = _summarize_one_line(content_md, max_len=20)

            category_part = _sanitize_filename_part(category)
            summary_part = _sanitize_filename_part(summary)

            target_path = _choose_target_path(
                target_dir=target_dir,
                date_str=_sanitize_filename_part(date_str),
                category=category_part,
                summary=summary_part,
                slug=slug,
                slug_to_file=state.slug_to_file,
            )
            _ensure_within_dir(target_path, target_dir)

            old_rel = state.slug_to_file.get(slug)
            old_abs = None
            if old_rel:
                old_abs = os.path.join(target_dir, old_rel) if not os.path.isabs(old_rel) else old_rel
                old_abs = os.path.realpath(old_abs)
                if old_abs and os.path.realpath(target_path) != old_abs and os.path.exists(old_abs):
                    try:
                        os.remove(old_abs)
                    except Exception:
                        pass

            frontmatter = _build_frontmatter(created_str=created_str, tags=tags)
            md_text = frontmatter + "\n\n" + (content_md.strip() + "\n" if content_md.strip() else "")

            changed = _write_text_if_changed(target_path, md_text)
            if changed:
                if old_rel and old_abs and os.path.realpath(target_path) != old_abs:
                    updated += 1
                else:
                    wrote += 1
            else:
                skipped += 1

            rel = os.path.relpath(target_path, start=target_dir)
            state.slug_to_file[slug] = rel

            if updated_ts > new_latest_updated_at or (updated_ts == new_latest_updated_at and slug > new_latest_slug):
                new_latest_updated_at = updated_ts
                new_latest_slug = slug

        last_memo = memos[-1]
        last_slug = str(last_memo.get("slug") or "").strip()
        last_updated_dt = _parse_flomo_datetime(last_memo.get("updated_at"), tzinfo)
        last_updated_ts = int(last_updated_dt.timestamp()) if last_updated_dt else cursor_updated_at
        cursor_updated_at = last_updated_ts
        cursor_slug = last_slug

        if len(memos) < 200:
            break

    if overall_seen:
        state.latest_updated_at = new_latest_updated_at
        state.latest_slug = new_latest_slug

    _ensure_within_dir(args.state_file, target_dir)
    _atomic_write_json(
        args.state_file,
        {
            "latest_updated_at": int(state.latest_updated_at or 0),
            "latest_slug": state.latest_slug or "",
            "slug_to_file": state.slug_to_file,
        },
    )

    print(
        json.dumps(
            {
                "created": wrote,
                "updated": updated,
                "skipped": skipped,
                "cursor": {"latest_updated_at": state.latest_updated_at, "latest_slug": state.latest_slug},
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

