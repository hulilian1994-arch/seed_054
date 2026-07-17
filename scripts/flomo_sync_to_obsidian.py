#!/usr/bin/env python3
import argparse
import datetime as dt
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, Iterable, List, Optional, Tuple


def _eprint(msg: str) -> None:
    print(msg, file=sys.stderr)


def _read_token(token_file: str) -> str:
    try:
        with open(token_file, "r", encoding="utf-8") as f:
            token = f.readline().strip()
    except FileNotFoundError:
        raise ValueError(f"token 文件不存在：{token_file}")
    except OSError as e:
        raise ValueError(f"读取 token 文件失败：{token_file} ({e})")
    if not token:
        raise ValueError(f"token 文件为空：{token_file}")
    if " " in token:
        token = token.split()[0].strip()
    if not token:
        raise ValueError(f"token 文件内容无效：{token_file}")
    return token


def _parse_tz_param(s: str) -> dt.timezone:
    m = re.fullmatch(r"([+-]?\d{1,2}):(\d{1,2})", s.strip())
    if not m:
        raise ValueError(f"--tz-param 格式应为 H:M，例如 8:0，实际：{s}")
    h = int(m.group(1))
    mm = int(m.group(2))
    sign = 1
    if h < 0:
        sign = -1
    offset = dt.timedelta(hours=abs(h), minutes=mm) * sign
    return dt.timezone(offset)


def _get_tz(tz_name: str, tz_param: Optional[str]) -> dt.tzinfo:
    if tz_name:
        try:
            from zoneinfo import ZoneInfo

            return ZoneInfo(tz_name)
        except Exception:
            pass
    if tz_param:
        return _parse_tz_param(tz_param)
    return dt.timezone.utc


def _ensure_dir(path: str) -> None:
    os.makedirs(path, exist_ok=True)


def _load_state(state_file: str) -> Dict[str, Any]:
    try:
        with open(state_file, "r", encoding="utf-8") as f:
            obj = json.load(f)
        if isinstance(obj, dict):
            return obj
        return {}
    except FileNotFoundError:
        return {}
    except Exception:
        return {}


def _write_state(state_file: str, state: Dict[str, Any]) -> None:
    parent = os.path.dirname(state_file)
    if parent:
        _ensure_dir(parent)
    tmp = state_file + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2, sort_keys=True)
        f.write("\n")
    os.replace(tmp, state_file)


def _iso_to_dt(value: Any) -> Optional[dt.datetime]:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        ts = float(value)
        if ts > 1e12:
            ts = ts / 1000.0
        try:
            return dt.datetime.fromtimestamp(ts, tz=dt.timezone.utc)
        except Exception:
            return None
    if isinstance(value, str):
        s = value.strip()
        if not s:
            return None
        s = s.replace("Z", "+00:00")
        try:
            v = dt.datetime.fromisoformat(s)
            if v.tzinfo is None:
                v = v.replace(tzinfo=dt.timezone.utc)
            return v
        except Exception:
            return None
    return None


def _to_local(value: Optional[dt.datetime], tz: dt.tzinfo) -> Optional[dt.datetime]:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=dt.timezone.utc)
    try:
        return value.astimezone(tz)
    except Exception:
        return value


def _extract_tags_from_content(content: str) -> List[str]:
    seen: set = set()
    out: List[str] = []
    for m in re.finditer(r"(?<!\w)#([^\s#]+)", content):
        t = m.group(1).strip()
        if not t:
            continue
        if t in seen:
            continue
        seen.add(t)
        out.append(t)
    return out


def _normalize_tags(raw_tags: Any, content: str) -> List[str]:
    out: List[str] = []
    seen: set = set()
    if isinstance(raw_tags, list):
        for x in raw_tags:
            if isinstance(x, str):
                t = x.strip().lstrip("#")
            elif isinstance(x, dict):
                t = str(x.get("name") or x.get("tag") or x.get("title") or "").strip().lstrip("#")
            else:
                t = str(x).strip().lstrip("#")
            if not t or t in seen:
                continue
            seen.add(t)
            out.append(t)
    for t in _extract_tags_from_content(content):
        if t in seen:
            continue
        seen.add(t)
        out.append(t)
    return out


def _first_non_empty_line(text: str) -> str:
    for line in text.splitlines():
        s = line.strip()
        if s:
            return s
    return ""


def _summary_from_content(content: str, max_len: int = 32) -> str:
    line = _first_non_empty_line(content)
    if not line:
        line = content.strip()
    line = re.sub(r"(?<!\w)#[^\s#]+", "", line).strip()
    line = re.sub(r"^\s*[-*+]\s+", "", line)
    line = re.sub(r"^\s*\d+\.\s+", "", line)
    line = re.sub(r"\s+", " ", line).strip()
    if not line:
        line = re.sub(r"(?<!\w)#[^\s#]+", "", content)
        line = re.sub(r"\s+", " ", line).strip()
    line = line.replace(" ", "")
    if len(line) > max_len:
        line = line[:max_len]
    return line or "无标题"


def _sanitize_filename_part(s: str) -> str:
    s = s.strip()
    s = s.replace(os.sep, "_")
    s = s.replace("/", "_").replace("\\", "_")
    s = re.sub(r'[<>:"|?*\u0000-\u001f]', "", s)
    s = re.sub(r"\s+", "", s)
    s = s.strip(" .")
    return s or "未命名"


def _render_tags_inline(tags: List[str]) -> str:
    safe = [_sanitize_filename_part(t) for t in tags if t]
    safe = [t for t in safe if t]
    return "[" + ", ".join(safe) + "]"


def _build_markdown(created_local: dt.datetime, tags: List[str], content: str) -> str:
    created_str = created_local.strftime("%Y-%m-%d %H:%M")
    parts = [
        "---",
        f"created: {created_str}",
        "source: flomo",
        f"tags: {_render_tags_inline(tags)}",
        "---",
        "",
        content.rstrip(),
        "",
    ]
    return "\n".join(parts)


def _choose_filename(
    target_dir: str,
    created_local: dt.datetime,
    category: str,
    summary: str,
    memo_id: str,
    used_names: set,
) -> str:
    date_part = created_local.strftime("%Y-%m-%d")
    base = f"{date_part}_{_sanitize_filename_part(category)}_{_sanitize_filename_part(summary)}.md"
    candidate = base
    slug = _sanitize_filename_part(memo_id)[:10] or "memo"
    n = 0
    while True:
        full = os.path.join(target_dir, candidate)
        if candidate not in used_names and not os.path.exists(full):
            used_names.add(candidate)
            return candidate
        if candidate in used_names:
            n += 1
        else:
            n = 0
        suffix = f"__{slug}" if n == 0 else f"__{slug}_{n}"
        candidate = base[:-3] + suffix + ".md"


def _request_json(url: str, token: str, timeout_s: int = 30) -> Any:
    req = urllib.request.Request(url, method="GET")
    req.add_header("Authorization", f"Bearer {token}")
    req.add_header("Accept", "application/json")
    with urllib.request.urlopen(req, timeout=timeout_s) as resp:
        raw = resp.read()
    try:
        return json.loads(raw.decode("utf-8"))
    except Exception:
        return json.loads(raw.decode("utf-8", errors="replace"))


def _unwrap_memo_list(obj: Any) -> List[Dict[str, Any]]:
    if isinstance(obj, list):
        return [x for x in obj if isinstance(x, dict)]
    if isinstance(obj, dict):
        for k in ("data", "memos", "results", "items"):
            v = obj.get(k)
            if isinstance(v, list):
                return [x for x in v if isinstance(x, dict)]
    raise ValueError("API 返回格式无法解析为 memo 列表")


def _pick_field(d: Dict[str, Any], keys: Iterable[str]) -> Any:
    for k in keys:
        if k in d and d[k] is not None:
            return d[k]
    return None


def _normalize_memo(raw: Dict[str, Any], tz: dt.tzinfo) -> Dict[str, Any]:
    memo_id = str(_pick_field(raw, ("id", "memo_id", "memoId", "uuid", "guid")) or "").strip()
    content = str(_pick_field(raw, ("content", "text", "body", "value")) or "")
    created = _iso_to_dt(_pick_field(raw, ("created_at", "createdAt", "created", "create_time", "createTime")))
    updated = _iso_to_dt(_pick_field(raw, ("updated_at", "updatedAt", "updated", "update_time", "updateTime")))
    created_local = _to_local(created or updated, tz)
    updated_local = _to_local(updated or created, tz)
    tags = _normalize_tags(_pick_field(raw, ("tags", "tag_list", "tagList")), content)
    return {
        "id": memo_id or "",
        "content": content,
        "created_local": created_local,
        "updated_local": updated_local,
        "tags": tags,
        "raw": raw,
    }


def _iter_memos(token: str) -> List[Dict[str, Any]]:
    bases = [
        "https://flomoapp.com/api/v1/memo/",
        "https://api.flomoapp.com/v1/memo/",
    ]
    last_err: Optional[Exception] = None
    for base in bases:
        try:
            offset = 0
            limit = 100
            all_items: List[Dict[str, Any]] = []
            for _ in range(0, 200):
                qs = urllib.parse.urlencode({"offset": offset, "limit": limit})
                url = base + "?" + qs
                obj = _request_json(url, token=token)
                page = _unwrap_memo_list(obj)
                if not page:
                    break
                all_items.extend(page)
                if len(page) < limit:
                    break
                offset += limit
            if all_items:
                return all_items
            raise ValueError("API 返回空列表")
        except Exception as e:
            last_err = e
            continue
    raise ValueError(f"拉取 flomo 失败：{last_err}")


def main(argv: Optional[List[str]] = None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--token-file", required=True)
    p.add_argument("--target-dir", required=True)
    p.add_argument("--state-file", required=True)
    p.add_argument("--since-days", type=int, default=1)
    p.add_argument("--tz", default="")
    p.add_argument("--tz-param", default=None)
    args = p.parse_args(argv)

    try:
        token = _read_token(args.token_file)
    except ValueError as e:
        _eprint(str(e))
        return 2

    tz = _get_tz(args.tz, args.tz_param)
    now_local = dt.datetime.now(tz=tz)
    since_local = now_local - dt.timedelta(days=max(args.since_days, 0))

    state = _load_state(args.state_file)
    cursor_raw = state.get("cursor") or state.get("last_sync") or state.get("lastSync")
    cursor_dt = _to_local(_iso_to_dt(cursor_raw), tz)
    effective_since = since_local
    if cursor_dt and cursor_dt > effective_since:
        effective_since = cursor_dt

    raw_items = _iter_memos(token=token)
    memos = [_normalize_memo(x, tz=tz) for x in raw_items]

    selected: List[Dict[str, Any]] = []
    for m in memos:
        t = m["updated_local"] or m["created_local"]
        if t is None or t >= effective_since:
            selected.append(m)

    mapping: Dict[str, str] = {}
    if isinstance(state.get("memo_files"), dict):
        mapping = {str(k): str(v) for k, v in state["memo_files"].items()}

    used_names: set = set()
    for name in mapping.values():
        used_names.add(os.path.basename(name))

    writes: List[Tuple[str, str, str]] = []
    max_seen_time: Optional[dt.datetime] = None
    for m in selected:
        memo_id = m["id"] or ""
        created_local = m["created_local"] or m["updated_local"] or now_local
        updated_local = m["updated_local"] or created_local
        if max_seen_time is None or updated_local > max_seen_time:
            max_seen_time = updated_local

        tags: List[str] = m["tags"]
        category = tags[0] if tags else "未分类"
        summary = _summary_from_content(m["content"])
        content = m["content"]

        rel_name = mapping.get(memo_id) if memo_id else None
        if rel_name:
            rel_name = os.path.basename(rel_name)
            path = os.path.join(args.target_dir, rel_name)
            used_names.add(rel_name)
        else:
            rel_name = _choose_filename(
                target_dir=args.target_dir,
                created_local=created_local,
                category=category,
                summary=summary,
                memo_id=memo_id or summary,
                used_names=used_names,
            )
            path = os.path.join(args.target_dir, rel_name)

        md = _build_markdown(created_local=created_local, tags=tags, content=content)
        writes.append((memo_id, rel_name, md))

    _ensure_dir(args.target_dir)
    for memo_id, rel_name, md in writes:
        path = os.path.join(args.target_dir, rel_name)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(md)
        os.replace(tmp, path)
        if memo_id:
            mapping[memo_id] = rel_name

    state["last_sync"] = now_local.isoformat()
    if max_seen_time is not None:
        state["cursor"] = max_seen_time.isoformat()
    else:
        state["cursor"] = now_local.isoformat()
    state["memo_files"] = mapping
    _write_state(args.state_file, state)

    print(
        json.dumps(
            {
                "target_dir": args.target_dir,
                "state_file": args.state_file,
                "since": effective_since.isoformat(),
                "fetched": len(raw_items),
                "synced": len(writes),
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
