import argparse
import hashlib
import json
import os
import re
import sys
import time
import urllib.parse
from datetime import datetime
import urllib.request
from urllib.error import HTTPError, URLError

FLOMO_SIGN_SECRET = "dbbc3dd73364b4084c3a69346e0ce2b2"

def html_to_markdown(html: str) -> str:
    html = re.sub(r'<br\s*/?>', '\n', html, flags=re.I)
    html = re.sub(r'</p\s*>', '\n\n', html, flags=re.I)
    html = re.sub(r'<[^>]+>', '', html)
    html = html.replace('&nbsp;', ' ').replace('&lt;', '<').replace('&gt;', '>').replace('&amp;', '&')
    return html.strip()

def clean_filename(name: str) -> str:
    return re.sub(r'[\/:*?"<>|\n\r]+', '_', name)

def _sign_params(params: dict) -> str:
    items = []
    for k in sorted(params.keys()):
        v = params[k]
        if v is None or v == "":
            continue
        if isinstance(v, (list, tuple)):
            vs = sorted([str(x) for x in v if x or x == 0])
            for x in vs:
                items.append(f"{k}[]={x}")
        else:
            items.append(f"{k}={v}")
    qs = "&".join(items)
    return hashlib.md5((qs + FLOMO_SIGN_SECRET).encode("utf-8")).hexdigest()

def fetch_memos(token: str, tz_param: str, latest_updated_at: int, latest_slug: str):
    base = "https://flomoapp.com/api/v1"
    limit = 500
    params = {
        "limit": limit,
        "latest_updated_at": int(latest_updated_at),
        "latest_slug": str(latest_slug),
        "tz": tz_param,
        "timestamp": int(time.time()),
        "api_key": "flomo_web",
        "app_version": "4.0",
        "platform": "web",
        "webp": "1",
    }
    params["sign"] = _sign_params(params.copy())
    url = f"{base}/memo/updated/?{urllib.parse.urlencode(params)}"
    
    req = urllib.request.Request(url, headers={
        "Authorization": f"Bearer {token}",
        "Accept": "application/json"
    })
    
    try:
        with urllib.request.urlopen(req) as response:
            return json.loads(response.read().decode('utf-8'))
    except HTTPError as e:
        raise RuntimeError(f"HTTPError {e.code}: {e.read().decode('utf-8', 'ignore')}")
    except URLError as e:
        raise RuntimeError(f"URLError: {e.reason}")

def main():
    parser = argparse.ArgumentParser(description="Sync flomo memos to Obsidian")
    parser.add_argument("--token-file", required=True, help="Path to flomo token file")
    parser.add_argument("--target-dir", required=True, help="Target Obsidian directory")
    parser.add_argument("--state-file", required=True, help="Path to sync state file")
    parser.add_argument("--since-days", type=int, default=1, help="Fetch memos since N days ago if no state exists")
    parser.add_argument("--tz", default="Asia/Shanghai", help="Timezone (ignored for API but kept for compatibility)")
    parser.add_argument("--tz-param", default="8:0", help="Timezone param for flomo API")
    
    args = parser.parse_args()
    
    if not os.path.exists(args.token_file):
        print(f"Error: Token file does not exist: {args.token_file}", file=sys.stderr)
        sys.exit(1)
        
    with open(args.token_file, "r", encoding="utf-8") as f:
        token = f.read().strip()
        
    if not token:
        print(f"Error: Token file is empty: {args.token_file}", file=sys.stderr)
        sys.exit(1)
        
    os.makedirs(args.target_dir, exist_ok=True)
    
    latest_updated_at = int(time.time()) - (args.since_days * 86400)
    latest_slug = "0"
    
    if os.path.exists(args.state_file):
        try:
            with open(args.state_file, "r", encoding="utf-8") as f:
                state = json.load(f)
                latest_updated_at = state.get("latest_updated_at", latest_updated_at)
                latest_slug = state.get("latest_slug", latest_slug)
        except json.JSONDecodeError:
            pass
            
    print(f"Fetching memos since timestamp {latest_updated_at}, slug {latest_slug}")
    
    try:
        resp = fetch_memos(token, args.tz_param, latest_updated_at, latest_slug)
    except Exception as e:
        print(f"Error fetching from flomo API: {e}", file=sys.stderr)
        sys.exit(1)
        
    if resp.get("code") != 0:
        print(f"API Error: {resp.get('message', 'Unknown error')}", file=sys.stderr)
        sys.exit(1)
        
    memos = resp.get("data", [])
    if not memos:
        print("No new memos found.")
        sys.exit(0)
        
    new_latest_updated_at = latest_updated_at
    new_latest_slug = latest_slug
    
    for memo in memos:
        slug = memo.get("slug")
        created_at = memo.get("created_at", "")
        updated_at = memo.get("updated_at", "")
        content_html = memo.get("content", "")
        tags = memo.get("tags", [])
        source = memo.get("source", "unknown")
        
        # update cursors
        # Assuming memos are ordered oldest first or we track max
        # Wait, the API might return oldest first or newest first. We just take the max updated_at
        try:
            dt = datetime.strptime(updated_at, "%Y-%m-%d %H:%M:%S")
            ts = int(dt.timestamp())
            if ts > new_latest_updated_at:
                new_latest_updated_at = ts
                new_latest_slug = slug
        except ValueError:
            pass

        content_md = html_to_markdown(content_html)
        
        date_str = created_at.split(' ')[0] if created_at else "1970-01-01"
        
        # Process tags
        clean_tags = []
        for t in tags:
            if isinstance(t, str):
                clean_tags.append(t.lstrip('#'))
            elif isinstance(t, dict):
                clean_tags.append(t.get('name', '').lstrip('#'))
        tags_str = "_".join(clean_tags) if clean_tags else "无标签"
        tags_str = clean_filename(tags_str)
        
        summary = clean_filename(content_md[:15].strip())
        if not summary:
            summary = "无内容"
            
        base_filename = f"{date_str}_{tags_str}_{summary}"
        filename = f"{base_filename}.md"
        filepath = os.path.join(args.target_dir, filename)
        
        if os.path.exists(filepath):
            filename = f"{base_filename}_{slug}.md"
            filepath = os.path.join(args.target_dir, filename)
            
        frontmatter = [
            "---",
            f"created: {created_at}",
            f"source: {source}"
        ]
        if clean_tags:
            frontmatter.append("tags:")
            for t in clean_tags:
                frontmatter.append(f"  - {t}")
        frontmatter.append("---\n")
        
        full_content = "\n".join(frontmatter) + content_md + "\n"
        
        with open(filepath, "w", encoding="utf-8") as f:
            f.write(full_content)
            
        print(f"Saved: {filename}")
        
    with open(args.state_file, "w", encoding="utf-8") as f:
        json.dump(
            {"latest_updated_at": new_latest_updated_at, "latest_slug": new_latest_slug}, 
            f, indent=2
        )

if __name__ == "__main__":
    main()
