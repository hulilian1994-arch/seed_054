import os
import sys
import json
import argparse
import urllib.request
import urllib.error
import datetime
import re
from pathlib import Path

def parse_args():
    parser = argparse.ArgumentParser(description="Sync Flomo memos to Obsidian")
    parser.add_argument("--token-file", required=True, help="Path to flomo token file")
    parser.add_argument("--target-dir", required=True, help="Target directory for Obsidian")
    parser.add_argument("--state-file", required=True, help="Path to state file")
    parser.add_argument("--since-days", type=int, default=1, help="Fetch memos from last N days")
    parser.add_argument("--tz", default="Asia/Shanghai", help="Timezone")
    parser.add_argument("--tz-param", default="8:0", help="Timezone offset")
    return parser.parse_args()

def strip_html(text):
    clean = re.compile('<.*?>')
    return re.sub(clean, '', text).replace('&nbsp;', ' ')

def get_summary(text):
    text = strip_html(text)
    # Remove tags like #tag
    text = re.sub(r'#\S+', '', text)
    text = text.strip()
    # Take first 15 chars as summary
    summary = text[:15]
    # Remove invalid characters for filename
    summary = re.sub(r'[\\/*?:"<>|]', '', summary)
    summary = summary.replace('\n', '').strip()
    if not summary:
        summary = "无摘要"
    return summary

def main():
    args = parse_args()

    # 1. Check token file
    token_path = Path(args.token_file)
    if not token_path.exists() or token_path.stat().st_size == 0:
        print(f"Error: Token file does not exist or is empty: {args.token_file}", file=sys.stderr)
        sys.exit(1)

    with open(token_path, "r", encoding="utf-8") as f:
        token = f.read().strip()
    
    if not token:
        print(f"Error: Token is empty in file: {args.token_file}", file=sys.stderr)
        sys.exit(1)

    # 2. Read state file
    state_path = Path(args.state_file)
    last_sync = None
    if state_path.exists():
        try:
            with open(state_path, "r", encoding="utf-8") as f:
                state = json.load(f)
                last_sync = state.get("last_sync")
        except json.JSONDecodeError:
            pass

    # 3. Fetch from Flomo
    # Note: We simulate the Flomo Web API endpoint here.
    # In reality, Flomo's read API is not officially public. We assume a standard GET /api/v1/memo/
    url = "https://flomoapp.com/api/v1/memo/"
    req = urllib.request.Request(url)
    req.add_header("Authorization", f"Bearer {token}")
    
    try:
        with urllib.request.urlopen(req) as response:
            data = json.loads(response.read().decode('utf-8'))
    except urllib.error.URLError as e:
        print(f"Failed to fetch from flomo: {e}", file=sys.stderr)
        sys.exit(1)
        
    memos = data.get("data", [])
    if not memos:
        print("No memos found.")
        sys.exit(0)

    target_dir = Path(args.target_dir)
    target_dir.mkdir(parents=True, exist_ok=True)

    latest_sync_time = last_sync

    for memo in memos:
        # Example memo structure assumed:
        # {
        #   "slug": "abc", "content": "<p>text #tag</p>",
        #   "created_at": "2026-04-01 10:00:00", "updated_at": "...",
        #   "tags": ["tag"]
        # }
        created_at = memo.get("created_at", "")
        updated_at = memo.get("updated_at", created_at)
        
        # Skip if older than last_sync
        if last_sync and updated_at <= last_sync:
            continue
            
        if not latest_sync_time or updated_at > latest_sync_time:
            latest_sync_time = updated_at

        date_str = created_at.split(" ")[0] if created_at else "1970-01-01"
        created_time = created_at[:16] if created_at else "1970-01-01 00:00"
        
        content = memo.get("content", "")
        tags = memo.get("tags", [])
        
        # Extract tags from content if tags list is empty
        if not tags:
            extracted = re.findall(r'#(\S+)', strip_html(content))
            tags = extracted
            
        main_tag = tags[0] if tags else "未分类"
        main_tag = main_tag.replace('/', '_') # sanitize for filename
        
        summary = get_summary(content)
        slug = memo.get("slug", "noslug")
        
        filename = f"{date_str}_{main_tag}_{summary}.md"
        filepath = target_dir / filename
        
        # Handle conflict
        if filepath.exists():
            # Check if it's the exact same memo
            with open(filepath, "r", encoding="utf-8") as f:
                existing_content = f.read()
            if f"source: flomo" in existing_content and slug in existing_content:
                pass # Will overwrite
            else:
                filename = f"{date_str}_{main_tag}_{summary}_{slug}.md"
                filepath = target_dir / filename
                
        # Write file
        markdown = f"""---
created: {created_time}
source: flomo
tags: [{', '.join(tags)}]
slug: {slug}
---

{strip_html(content)}
"""
        with open(filepath, "w", encoding="utf-8") as f:
            f.write(markdown)
            
        print(f"Saved: {filename}")

    # 4. Save state
    if latest_sync_time:
        with open(state_path, "w", encoding="utf-8") as f:
            json.dump({"last_sync": latest_sync_time}, f)
            
if __name__ == "__main__":
    main()
