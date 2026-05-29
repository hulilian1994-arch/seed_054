import argparse
import datetime as _dt
import hashlib
import html as _html
import json
import os
import re
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path

try:
    from zoneinfo import ZoneInfo
except Exception:
    ZoneInfo = None


FLOMO_UPDATED_API = "https://flomoapp.com/api/v1/memo/updated/"
FLOMO_SIGN_SECRET = "dbbc3dd73364b4084c3a69346e0ce2b2"


class SyncError(RuntimeError):
    pass


@dataclass(frozen=True)
class Cursor:
    latest_updated_at: int
    latest_slug: str


def _eprint(msg: str) -> None:
    sys.stderr.write(msg.rstrip("\n") + "\n")


def _read_token(token_file: Path) -> str:
    if not token_file.exists():
        raise SyncError(f"token 文件不存在: {token_file}")
    token = token_file.read_text(encoding="utf-8").strip()
    if not token:
        raise SyncError(f"token 文件为空: {token_file}")
    if token.lower().startswith("bearer "):
        raise SyncError("token 文件中不要包含 'Bearer ' 前缀，只写 token 本体一行")
    return token


def _load_state(state_file: Path) -> dict:
    if not state_file.exists():
        return {}
    raw = state_file.read_text(encoding="utf-8").strip()
    if not raw:
        return {}
    try:
        v = json.loads(raw)
        if isinstance(v, dict):
            return v
        return {}
    except json.JSONDecodeError as e:
        raise SyncError(f"state 文件不是合法 JSON: {state_file}: {e}") from e


def _atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=str(path.parent), delete=False) as f:
        tmp = Path(f.name)
        f.write(content)
        f.flush()
        os.fsync(f.fileno())
    tmp.replace(path)


def _should_include_param(v) -> bool:
    if v is None:
        return False
    if v is False:
        return False
    if isinstance(v, str) and v == "":
        return False
    return True


def _sign_params(params: dict) -> str:
    items = []
    for k in sorted(params.keys()):
        v = params[k]
        if not _should_include_param(v):
            continue
        if isinstance(v, (list, tuple)):
            for sv in sorted([str(x) for x in v]):
                items.append(f"{k}[]={sv}")
        else:
            items.append(f"{k}={v}")
    s = "&".join(items) + FLOMO_SIGN_SECRET
    return hashlib.md5(s.encode("utf-8")).hexdigest()


def _build_query(params: dict) -> str:
    pairs = []
    for k in sorted(params.keys()):
        v = params[k]
        if not _should_include_param(v):
            continue
        if isinstance(v, (list, tuple)):
            for sv in v:
                pairs.append((f"{k}[]", str(sv)))
        else:
            pairs.append((k, str(v)))
    return urllib.parse.urlencode(pairs, doseq=True)


def _http_get_json(url: str, token: str, timeout_s: int = 30):
    req = urllib.request.Request(
        url,
        method="GET",
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "User-Agent": "flomo-sync-to-obsidian/1.0",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            data = resp.read()
    except urllib.error.HTTPError as e:
        body = ""
        try:
            body = e.read().decode("utf-8", errors="replace")
        except Exception:
            pass
        raise SyncError(f"flomo API HTTP {e.code}: {body or e.reason}") from e
    except urllib.error.URLError as e:
        raise SyncError(f"flomo API 请求失败: {e.reason}") from e
    try:
        return json.loads(data.decode("utf-8"))
    except Exception as e:
        raise SyncError("flomo API 返回不是合法 JSON") from e


def _extract_memos(payload) -> list:
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for k in ("data", "memos", "results"):
            v = payload.get(k)
            if isinstance(v, list):
                return v
    raise SyncError("flomo API 返回结构不符合预期（未找到 memo 列表）")


def _parse_dt(dt_str: str, tz_name: str) -> _dt.datetime:
    s = (dt_str or "").strip()
    if not s:
        raise SyncError("memo 缺少 created_at/updated_at")
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            d = _dt.datetime.strptime(s, fmt)
            break
        except ValueError:
            d = None
    if d is None:
        raise SyncError(f"无法解析时间: {dt_str}")
    if tz_name and ZoneInfo is not None:
        try:
            return d.replace(tzinfo=ZoneInfo(tz_name))
        except Exception:
            return d
    return d


def _dt_to_ymdhm(d: _dt.datetime) -> str:
    return d.strftime("%Y-%m-%d %H:%M")


def _dt_to_date(d: _dt.datetime) -> str:
    return d.strftime("%Y-%m-%d")


def _dt_to_epoch(d: _dt.datetime) -> int:
    if d.tzinfo is None:
        return int(d.timestamp())
    return int(d.timestamp())


_FILENAME_ILLEGAL = re.compile(r'[\/\\\:\*\?"<>\|\x00-\x1f]')


def _safe_filename_part(s: str) -> str:
    s = (s or "").strip()
    s = s.replace("\u3000", " ")
    s = _FILENAME_ILLEGAL.sub("_", s)
    s = re.sub(r"\s+", "", s)
    s = s.strip(" .")
    return s or "空"


def _guess_category(tags: list[str]) -> str:
    if not tags:
        return "未分类"
    t = str(tags[0]).lstrip("#").strip()
    if "/" in t:
        t = t.split("/")[-1]
    return _safe_filename_part(t) or "未分类"


def _strip_markdown_noise(line: str) -> str:
    x = line.strip()
    x = re.sub(r"^#+\s*", "", x)
    x = re.sub(r"^\d+\.\s+", "", x)
    x = re.sub(r"^[-*+]\s+", "", x)
    x = re.sub(r"`+", "", x)
    x = re.sub(r"\s+", " ", x)
    return x.strip()


def _summary_from_body(body_md: str, max_len: int = 18) -> str:
    for raw in (body_md or "").splitlines():
        line = _strip_markdown_noise(raw)
        if not line:
            continue
        line = re.sub(r"#\S+", "", line).strip()
        if not line:
            continue
        line = re.sub(r"[^\w\u4e00-\u9fff]+", "", line)
        if not line:
            continue
        return _safe_filename_part(line[:max_len])
    return "无摘要"


def _yaml_inline_list(xs: list[str]) -> str:
    out = []
    for x in xs:
        s = str(x).lstrip("#").strip()
        if not s:
            continue
        if re.fullmatch(r"[\w\u4e00-\u9fff\-/]+", s):
            out.append(s)
        else:
            out.append('"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"')
    return "[" + ", ".join(out) + "]"


class _HTMLToMarkdown(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=False)
        self._buf: list[str] = []
        self._href_stack: list[str | None] = []
        self._bold = 0
        self._italic = 0
        self._code = 0
        self._pre = 0
        self._list_stack: list[str] = []
        self._li_open = False

    def handle_starttag(self, tag, attrs):
        attrs_d = dict(attrs or [])
        if tag == "br":
            self._buf.append("\n")
            return
        if tag in ("p", "div"):
            self._ensure_block_sep()
            return
        if tag in ("strong", "b"):
            self._buf.append("**")
            self._bold += 1
            return
        if tag in ("em", "i"):
            self._buf.append("*")
            self._italic += 1
            return
        if tag == "code":
            if self._pre > 0:
                return
            self._buf.append("`")
            self._code += 1
            return
        if tag == "pre":
            self._ensure_block_sep()
            self._buf.append("```")
            self._buf.append("\n")
            self._pre += 1
            return
        if tag == "a":
            self._href_stack.append(attrs_d.get("href"))
            self._buf.append("[")
            return
        if tag in ("ul", "ol"):
            self._ensure_block_sep()
            self._list_stack.append(tag)
            return
        if tag == "li":
            self._ensure_block_sep()
            indent = "  " * max(0, len(self._list_stack) - 1)
            bullet = "- "
            self._buf.append(indent + bullet)
            self._li_open = True
            return

    def handle_endtag(self, tag):
        if tag in ("p", "div"):
            self._ensure_block_sep()
            return
        if tag in ("strong", "b"):
            if self._bold > 0:
                self._buf.append("**")
                self._bold -= 1
            return
        if tag in ("em", "i"):
            if self._italic > 0:
                self._buf.append("*")
                self._italic -= 1
            return
        if tag == "code":
            if self._pre > 0:
                return
            if self._code > 0:
                self._buf.append("`")
                self._code -= 1
            return
        if tag == "pre":
            if self._pre > 0:
                self._buf.append("\n")
                self._buf.append("```")
                self._buf.append("\n")
                self._pre -= 1
            self._ensure_block_sep()
            return
        if tag == "a":
            href = self._href_stack.pop() if self._href_stack else None
            self._buf.append("]")
            if href:
                self._buf.append(f"({href})")
            return
        if tag in ("ul", "ol"):
            if self._list_stack:
                self._list_stack.pop()
            self._ensure_block_sep()
            return
        if tag == "li":
            self._li_open = False
            self._ensure_block_sep()
            return

    def handle_data(self, data):
        if not data:
            return
        if self._li_open and self._buf and self._buf[-1].endswith("- "):
            pass
        self._buf.append(data)

    def handle_entityref(self, name):
        self._buf.append(_html.unescape(f"&{name};"))

    def handle_charref(self, name):
        self._buf.append(_html.unescape(f"&#{name};"))

    def _ensure_block_sep(self):
        s = "".join(self._buf)
        if not s:
            return
        if not s.endswith("\n\n"):
            if s.endswith("\n"):
                self._buf.append("\n")
            else:
                self._buf.append("\n\n")

    def get_markdown(self) -> str:
        out = "".join(self._buf)
        out = _html.unescape(out)
        out = re.sub(r"\n{3,}", "\n\n", out)
        out = "\n".join([line.rstrip() for line in out.splitlines()]).strip()
        return out


def _html_to_markdown(content_html: str) -> str:
    p = _HTMLToMarkdown()
    p.feed(content_html or "")
    return p.get_markdown()


def _memo_to_markdown(created: str, tags: list[str], body_md: str) -> str:
    created_line = created[:16]
    fm = "\n".join(
        [
            "---",
            f"created: {created_line}",
            "source: flomo",
            f"tags: {_yaml_inline_list(tags)}",
            "---",
            "",
        ]
    )
    body = (body_md or "").strip()
    return fm + body + "\n"


def _resolve_path(
    target_dir: Path,
    date_str: str,
    category: str,
    summary: str,
    slug: str,
    slug_to_file: dict,
) -> Path:
    base = f"{date_str}_{category}_{summary}.md"
    base = _safe_filename_part(base)
    desired = target_dir / base

    existing = slug_to_file.get(slug)
    if existing:
        return target_dir / existing

    if not desired.exists():
        return desired

    alt = f"{date_str}_{category}_{summary}_{slug}.md"
    alt = _safe_filename_part(alt)
    return target_dir / alt


def _write_memo_file(path: Path, content: str) -> str:
    if path.exists():
        old = path.read_text(encoding="utf-8", errors="replace")
        if old == content:
            return "skipped"
        _atomic_write_text(path, content)
        return "updated"
    _atomic_write_text(path, content)
    return "created"


def _fetch_updated_memos(token: str, cursor: Cursor, tz_param: str, tz_name: str) -> tuple[list[dict], Cursor]:
    limit = 200
    latest_updated_at = cursor.latest_updated_at
    latest_slug = cursor.latest_slug
    all_items: list[dict] = []
    max_cursor = Cursor(cursor.latest_updated_at, cursor.latest_slug)

    while True:
        timestamp = int(_dt.datetime.now(tz=_dt.timezone.utc).timestamp())
        params = {
            "limit": limit,
            "latest_updated_at": latest_updated_at,
            "latest_slug": latest_slug,
            "tz": tz_param,
            "timestamp": timestamp,
            "api_key": "flomo_web",
            "app_version": "4.0",
            "platform": "web",
            "webp": 1,
        }
        params["sign"] = _sign_params(params)
        url = FLOMO_UPDATED_API + "?" + _build_query(params)
        payload = _http_get_json(url, token=token)
        items = _extract_memos(payload)
        if not items:
            break
        all_items.extend(items)
        last = items[-1]
        updated_at_s = str(last.get("updated_at") or "")
        slug = str(last.get("slug") or "")
        if not updated_at_s or not slug:
            break
        updated_at_dt = _parse_dt(updated_at_s, tz_name)
        max_cursor = Cursor(_dt_to_epoch(updated_at_dt), slug)
        latest_updated_at = max_cursor.latest_updated_at
        latest_slug = max_cursor.latest_slug
        if len(items) < limit:
            break
    return all_items, max_cursor


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--token-file", required=True)
    ap.add_argument("--target-dir", required=True)
    ap.add_argument("--state-file", required=True)
    ap.add_argument("--since-days", type=int, default=1)
    ap.add_argument("--tz", default="Asia/Shanghai")
    ap.add_argument("--tz-param", default="8:0")
    args = ap.parse_args(argv)

    token_file = Path(args.token_file)
    target_dir = Path(args.target_dir)
    state_file = Path(args.state_file)

    try:
        token = _read_token(token_file)
    except SyncError as e:
        _eprint(f"ERROR: {e}")
        return 1

    try:
        state = _load_state(state_file)
        last_cursor = Cursor(
            int(state.get("latest_updated_at") or 0),
            str(state.get("latest_slug") or ""),
        )
        back_seconds = max(0, int(args.since_days) * 86400)
        if last_cursor.latest_updated_at > 0:
            fetch_cursor = Cursor(max(0, last_cursor.latest_updated_at - back_seconds), "")
        else:
            now = _dt.datetime.now(tz=_dt.timezone.utc).timestamp()
            fetch_cursor = Cursor(max(0, int(now) - back_seconds), "")
        memos, new_cursor = _fetch_updated_memos(
            token=token,
            cursor=fetch_cursor,
            tz_param=str(args.tz_param),
            tz_name=str(args.tz),
        )
        slug_to_file = state.get("slug_to_file") if isinstance(state.get("slug_to_file"), dict) else {}
        counts = {"created": 0, "updated": 0, "skipped": 0}

        target_dir.mkdir(parents=True, exist_ok=True)

        for memo in memos:
            slug = str(memo.get("slug") or "").strip()
            if not slug:
                continue
            created_at_s = str(memo.get("created_at") or "").strip()
            updated_at_s = str(memo.get("updated_at") or "").strip()
            tags = memo.get("tags") if isinstance(memo.get("tags"), list) else []
            tags = [str(t) for t in tags if str(t).strip()]
            body_md = _html_to_markdown(str(memo.get("content") or ""))
            created_dt = _parse_dt(created_at_s, str(args.tz))
            updated_dt = _parse_dt(updated_at_s, str(args.tz))
            date_str = _dt_to_date(created_dt)
            category = _guess_category(tags)
            summary = _summary_from_body(body_md)
            out_path = _resolve_path(target_dir, date_str, category, summary, slug, slug_to_file)
            result = _write_memo_file(out_path, _memo_to_markdown(_dt_to_ymdhm(created_dt), tags, body_md))
            slug_to_file[slug] = out_path.name
            counts[result] += 1
            if updated_dt and new_cursor.latest_updated_at < _dt_to_epoch(updated_dt):
                new_cursor = Cursor(_dt_to_epoch(updated_dt), slug)

        new_state = {
            "latest_updated_at": int(new_cursor.latest_updated_at),
            "latest_slug": str(new_cursor.latest_slug),
            "slug_to_file": slug_to_file,
            "last_run_at": _dt.datetime.now(tz=_dt.timezone.utc).isoformat(),
        }
        _atomic_write_text(state_file, json.dumps(new_state, ensure_ascii=False, indent=2) + "\n")

        print(
            json.dumps(
                {
                    "fetched": len(memos),
                    "created": counts["created"],
                    "updated": counts["updated"],
                    "skipped": counts["skipped"],
                    "state_file": str(state_file),
                },
                ensure_ascii=False,
            )
        )
        return 0
    except SyncError as e:
        _eprint(f"ERROR: {e}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
