#!/usr/bin/env python3

import argparse
import json
import os
import re
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

try:
    from zoneinfo import ZoneInfo
except Exception:
    ZoneInfo = None


DEFAULT_FLOMO_BASE_URLS = [
    "https://flomoapp.com/api/v1/memo/",
    "https://api.flomoapp.com/v1/memo/",
]

DEFAULT_CATEGORY_TAGS = [
    "产品思考",
    "技术思考",
    "灵感",
    "读书笔记",
    "生活",
]


class SyncError(Exception):
    pass


def _read_token(token_file: str) -> str:
    p = Path(token_file)
    if not p.exists():
        raise SyncError(f"token 文件不存在: {token_file}")
    token = p.read_text(encoding="utf-8").strip()
    if not token:
        raise SyncError(f"token 文件为空: {token_file}")
    return token


def _parse_tz(tz_name: str | None, tz_param: str | None):
    if tz_name and ZoneInfo is not None:
        try:
            return ZoneInfo(tz_name)
        except Exception:
            pass

    if tz_param:
        m = re.fullmatch(r"([+-]?\d{1,2}):(\d{1,2})", tz_param.strip())
        if m:
            h = int(m.group(1))
            minute = int(m.group(2))
            return timezone(timedelta(hours=h, minutes=minute))

    return timezone.utc


def _parse_dt(value):
    if value is None:
        return None
    if isinstance(value, (int, float)):
        try:
            return datetime.fromtimestamp(float(value), tz=timezone.utc)
        except Exception:
            return None
    if not isinstance(value, str):
        return None
    s = value.strip()
    if not s:
        return None
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except Exception:
        return None


def _http_get_json(url: str, headers: dict[str, str], timeout_s: int = 30):
    req = urllib.request.Request(url, method="GET", headers=headers)
    with urllib.request.urlopen(req, timeout=timeout_s) as resp:
        raw = resp.read()
    try:
        return json.loads(raw.decode("utf-8"))
    except Exception:
        return json.loads(raw.decode("utf-8-sig"))


def _build_url(base: str, params: dict[str, str | int | None]):
    q = {k: v for k, v in params.items() if v is not None}
    if not q:
        return base
    return base + ("&" if "?" in base else "?") + urllib.parse.urlencode(q)


def _coerce_memo_list(payload):
    if isinstance(payload, list):
        return payload, None
    if isinstance(payload, dict):
        for key in ("results", "data", "items", "memos"):
            v = payload.get(key)
            if isinstance(v, list):
                return v, payload
    raise SyncError("flomo API 响应格式无法识别（非 list/dict-results）")


def _extract_tags(memo: dict) -> list[str]:
    for key in ("tags", "tag_list", "tagList"):
        v = memo.get(key)
        if isinstance(v, list):
            out = []
            for t in v:
                if not isinstance(t, str):
                    continue
                tt = t.strip()
                if not tt:
                    continue
                if tt.startswith("#"):
                    tt = tt[1:]
                out.append(tt)
            return out
    content = memo.get("content")
    if isinstance(content, str):
        out = []
        for m in re.finditer(r"(?<!\S)#([^\s#，,。！？!?:：；;]+)", content):
            out.append(m.group(1))
        return out
    return []


def _pick_category(tags: list[str]) -> str:
    normalized = []
    for t in tags:
        tt = t.strip()
        if tt.startswith("#"):
            tt = tt[1:]
        if tt:
            normalized.append(tt)

    s = set(normalized)
    for c in DEFAULT_CATEGORY_TAGS:
        if c in s:
            return c
    if normalized:
        return normalized[0]
    return "未分类"


def _strip_tags_from_text(text: str, tags: list[str]) -> str:
    out = text
    for t in tags:
        if not t:
            continue
        out = out.replace(f"#{t}", "")
    return out


def _extract_summary(content: str, tags: list[str], max_len: int = 30) -> str:
    s = content.replace("\r\n", "\n").replace("\r", "\n")
    s = " ".join([x.strip() for x in s.split("\n") if x.strip()])
    s = re.sub(r"https?://\S+", "", s)
    s = _strip_tags_from_text(s, tags)
    s = re.sub(r"\s+", " ", s).strip()
    if not s:
        return "无标题"
    if len(s) <= max_len:
        return s
    return s[:max_len].rstrip()


def _sanitize_filename_part(s: str) -> str:
    t = re.sub(r"[\\/:*?\"<>|]", "_", s)
    t = re.sub(r"[\u0000-\u001f\u007f]", "", t)
    t = t.strip().strip(".")
    t = re.sub(r"\s+", "", t)
    return t or "无标题"


def _atomic_write_text(path: Path, text: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", delete=False, dir=str(path.parent)) as f:
        f.write(text)
        tmp = f.name
    os.replace(tmp, path)


def _unique_path(target_dir: Path, base_filename: str, slug: str):
    p = target_dir / base_filename
    if not p.exists():
        return p
    stem = p.stem
    suffix = p.suffix
    candidate = target_dir / f"{stem}__{slug}{suffix}"
    if not candidate.exists():
        return candidate
    for i in range(2, 1000):
        candidate = target_dir / f"{stem}__{slug}-{i}{suffix}"
        if not candidate.exists():
            return candidate
    raise SyncError(f"无法生成不重名文件名: {base_filename}")


def _format_frontmatter(created_local: datetime, tags: list[str]) -> str:
    tags_str = ", ".join([json.dumps(t, ensure_ascii=False) for t in tags])
    return (
        "---\n"
        f"created: {created_local.strftime('%Y-%m-%d %H:%M')}\n"
        "source: flomo\n"
        f"tags: [{tags_str}]\n"
        "---\n"
    )


def _memo_content(memo: dict) -> str:
    for key in ("content", "text", "body"):
        v = memo.get(key)
        if isinstance(v, str):
            return v.strip()
    return ""


def _memo_id(memo: dict) -> str | None:
    for key in ("id", "memo_id", "memoId", "slug"):
        v = memo.get(key)
        if isinstance(v, (str, int)):
            s = str(v).strip()
            if s:
                return s
    return None


def _memo_created_dt(memo: dict) -> datetime | None:
    for key in ("created_at", "createdAt", "created", "create_time", "created_time"):
        dt = _parse_dt(memo.get(key))
        if dt is not None:
            return dt
    return None


def _memo_updated_dt(memo: dict) -> datetime | None:
    for key in ("updated_at", "updatedAt", "updated", "update_time", "updated_time"):
        dt = _parse_dt(memo.get(key))
        if dt is not None:
            return dt
    return None


@dataclass
class SyncState:
    last_updated_at: datetime | None
    id_to_file: dict[str, str]

    @staticmethod
    def load(path: Path):
        if not path.exists():
            return SyncState(last_updated_at=None, id_to_file={})
        try:
            obj = json.loads(path.read_text(encoding="utf-8"))
        except Exception as e:
            raise SyncError(f"state 文件无法解析: {path} ({e})")
        last = _parse_dt(obj.get("last_updated_at"))
        m = obj.get("id_to_file") or {}
        if not isinstance(m, dict):
            m = {}
        id_to_file = {}
        for k, v in m.items():
            if isinstance(k, str) and isinstance(v, str):
                id_to_file[k] = v
        return SyncState(last_updated_at=last, id_to_file=id_to_file)

    def save(self, path: Path):
        payload = {
            "version": 1,
            "last_updated_at": self.last_updated_at.isoformat() if self.last_updated_at else None,
            "id_to_file": self.id_to_file,
        }
        _atomic_write_text(path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def _fetch_recent_memos(token: str, start_dt: datetime):
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
        "User-Agent": "flomo-sync-to-obsidian/1.0",
    }

    last_err = None
    for base in DEFAULT_FLOMO_BASE_URLS:
        offset = 0
        limit = 100
        collected = []
        try:
            for _ in range(0, 3000, limit):
                url = _build_url(base, {"offset": offset, "limit": limit})
                payload = _http_get_json(url, headers=headers)
                memos, envelope = _coerce_memo_list(payload)
                if not memos:
                    break
                for memo in memos:
                    if not isinstance(memo, dict):
                        continue
                    updated = _memo_updated_dt(memo) or _memo_created_dt(memo)
                    if updated is None:
                        collected.append(memo)
                        continue
                    if updated >= start_dt:
                        collected.append(memo)
                last_memo = None
                for memo in reversed(memos):
                    if isinstance(memo, dict):
                        last_memo = memo
                        break
                last_dt = None
                if last_memo is not None:
                    last_dt = _memo_updated_dt(last_memo) or _memo_created_dt(last_memo)
                if last_dt is not None and last_dt < start_dt:
                    break
                if envelope and isinstance(envelope.get("next"), str) and envelope.get("next"):
                    base = envelope["next"]
                    offset = 0
                else:
                    if len(memos) < limit:
                        break
                    offset += limit
            return collected
        except urllib.error.HTTPError as e:
            last_err = f"{base} HTTP {e.code}: {e.reason}"
            continue
        except urllib.error.URLError as e:
            last_err = f"{base} 网络错误: {e.reason}"
            continue
        except Exception as e:
            last_err = f"{base} 失败: {e}"
            continue

    raise SyncError(f"无法从 flomo 拉取 memo（已尝试多个 API 地址），最后错误：{last_err}")


def _render_markdown(created_local: datetime, tags: list[str], content: str) -> str:
    front = _format_frontmatter(created_local, tags)
    body = content.strip()
    if body:
        return front + "\n" + body + "\n"
    return front + "\n"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--token-file", required=True)
    parser.add_argument("--target-dir", required=True)
    parser.add_argument("--state-file", required=True)
    parser.add_argument("--since-days", type=int, default=1)
    parser.add_argument("--tz", default=None)
    parser.add_argument("--tz-param", default=None)
    args = parser.parse_args()

    token = _read_token(args.token_file)

    target_dir = Path(args.target_dir)
    state_path = Path(args.state_file)

    tzinfo = _parse_tz(args.tz, args.tz_param)
    now = datetime.now(tz=tzinfo)
    base_start = (now - timedelta(days=max(0, args.since_days))).astimezone(timezone.utc)

    state = SyncState.load(state_path)
    if state.last_updated_at is not None:
        cursor_start = (state.last_updated_at - timedelta(minutes=5)).astimezone(timezone.utc)
        start_dt = max(base_start, cursor_start)
    else:
        start_dt = base_start

    memos = _fetch_recent_memos(token, start_dt=start_dt)

    written = 0
    max_updated = state.last_updated_at

    for memo in memos:
        memo_dict = memo if isinstance(memo, dict) else {}
        memo_id = _memo_id(memo_dict)
        created = _memo_created_dt(memo_dict) or _memo_updated_dt(memo_dict) or datetime.now(tz=timezone.utc)
        updated = _memo_updated_dt(memo_dict) or created
        if max_updated is None or updated > max_updated:
            max_updated = updated

        tags = _extract_tags(memo_dict)
        category = _pick_category(tags)
        content = _memo_content(memo_dict)
        summary = _extract_summary(content, tags)

        created_local = created.astimezone(tzinfo)
        date_str = created_local.strftime("%Y-%m-%d")

        safe_category = _sanitize_filename_part(category)
        safe_summary = _sanitize_filename_part(summary)
        base_filename = f"{date_str}_{safe_category}_{safe_summary}.md"

        if memo_id and memo_id in state.id_to_file:
            filename = state.id_to_file[memo_id]
            path = target_dir / filename
        else:
            slug = re.sub(r"[^a-zA-Z0-9]+", "", (memo_id or ""))[:8] or created_local.strftime("%H%M%S")
            path = _unique_path(target_dir, base_filename, slug)
            if memo_id:
                state.id_to_file[memo_id] = path.name

        md = _render_markdown(created_local, tags, content)
        _atomic_write_text(path, md)
        written += 1

    state.last_updated_at = max_updated
    state.save(state_path)

    print(
        json.dumps(
            {
                "fetched": len(memos),
                "written": written,
                "state_file": str(state_path),
                "start_utc": start_dt.isoformat(),
                "last_updated_at": state.last_updated_at.isoformat() if state.last_updated_at else None,
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    try:
        main()
    except SyncError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        sys.exit(1)
