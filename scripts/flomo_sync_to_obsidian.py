import argparse
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
try:
    from zoneinfo import ZoneInfo
except ImportError:
    import pytz
    ZoneInfo = pytz.timezone

import flomo
from bs4 import BeautifulSoup
import html2text

def clean_filename(text):
    return re.sub(r'[\\/*?:"<>|]', "", text).strip()

def get_summary(content):
    soup = BeautifulSoup(content, "html.parser")
    text = soup.get_text(separator=' ', strip=True)
    # Remove tags from summary
    text = re.sub(r'#\S+', '', text).strip()
    if not text:
        return "无内容"
    # Take first 15 chars as summary
    summary = text[:15].strip()
    return clean_filename(summary)

def format_date(date_str, tz_name="Asia/Shanghai"):
    # flomo usually returns "YYYY-MM-DD HH:MM:SS" in Asia/Shanghai
    try:
        dt = datetime.fromisoformat(date_str.replace(" ", "T"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=ZoneInfo(tz_name))
        return dt.strftime("%Y-%m-%d %H:%M")
    except Exception:
        return date_str

def main():
    parser = argparse.ArgumentParser(description="Sync flomo memos to Obsidian.")
    parser.add_argument("--token-file", required=True, help="Path to token file")
    parser.add_argument("--target-dir", required=True, help="Path to target directory")
    parser.add_argument("--state-file", required=True, help="Path to state file")
    parser.add_argument("--since-days", type=int, default=1, help="Days to fetch if no state file")
    parser.add_argument("--tz", default="Asia/Shanghai", help="Timezone string")
    parser.add_argument("--tz-param", default="8:0", help="Timezone parameter for API")

    args = parser.parse_args()

    if not os.path.exists(args.token_file):
        print(f"Error: Token file {args.token_file} does not exist.", file=sys.stderr)
        sys.exit(1)

    with open(args.token_file, "r", encoding="utf-8") as f:
        token = f.read().strip()
    if not token:
        print(f"Error: Token file {args.token_file} is empty.", file=sys.stderr)
        sys.exit(1)

    os.makedirs(args.target_dir, exist_ok=True)

    last_sync_time = None
    if os.path.exists(args.state_file):
        try:
            with open(args.state_file, "r", encoding="utf-8") as f:
                state = json.load(f)
                last_sync_str = state.get("last_sync_time")
                if last_sync_str:
                    last_sync_time = datetime.fromisoformat(last_sync_str)
        except Exception as e:
            print(f"Warning: failed to read state file: {e}")

    if last_sync_time is None:
        last_sync_time = datetime.now(ZoneInfo(args.tz)) - timedelta(days=args.since_days)
    elif last_sync_time.tzinfo is None:
        last_sync_time = last_sync_time.replace(tzinfo=timezone.utc) # assume UTC if naive

    # Ensure last_sync_time is aware
    if last_sync_time.tzinfo is None:
         last_sync_time = last_sync_time.replace(tzinfo=ZoneInfo(args.tz))

    flomo_client = flomo.Flomo(token)
    
    memos_to_sync = []
    latest_slug = ""
    latest_updated_at = 0
    
    while True:
        params = {}
        if latest_slug and latest_updated_at:
            params["latest_slug"] = latest_slug
            params["latest_updated_at"] = latest_updated_at
        
        try:
            memos = flomo_client.request(params)
        except Exception as e:
            print(f"Error fetching from flomo: {e}", file=sys.stderr)
            sys.exit(1)
            
        if not memos:
            break
            
        should_continue = False
        for memo in memos:
            updated_at_str = memo.get("updated_at")
            if updated_at_str:
                try:
                    memo_updated_at = datetime.fromisoformat(updated_at_str.replace(" ", "T"))
                    if memo_updated_at.tzinfo is None:
                        memo_updated_at = memo_updated_at.replace(tzinfo=ZoneInfo(args.tz))
                except Exception:
                    memo_updated_at = datetime.now(ZoneInfo(args.tz))
            else:
                memo_updated_at = datetime.now(ZoneInfo(args.tz))
                
            if memo_updated_at >= last_sync_time:
                memos_to_sync.append(memo)
                should_continue = True
            else:
                should_continue = False
                break
                
        if not should_continue or len(memos) < flomo_client.limit:
            break
            
        latest_slug = memos[-1]["slug"]
        latest_updated_at = int(datetime.fromisoformat(memos[-1]["updated_at"].replace(" ", "T")).timestamp())

    # Write to obsidian
    h2t = html2text.HTML2Text()
    h2t.ignore_links = False
    
    for memo in reversed(memos_to_sync): # Write oldest first so created_at ordering is natural if needed
        # Parse tags
        tags = memo.get("tags", [])
        
        # Determine category tag
        category = "未分类"
        if tags:
            # Use the first tag, remove leading #
            category = clean_filename(tags[0].lstrip('#'))
            
        created_str = memo.get("created_at", "")
        created_formatted = format_date(created_str, args.tz)
        
        # File naming: YYYY-MM-DD_分类标签_一句话摘要.md
        try:
            dt_created = datetime.fromisoformat(created_str.replace(" ", "T"))
            date_prefix = dt_created.strftime("%Y-%m-%d")
        except:
            date_prefix = "1970-01-01"
            
        summary = get_summary(memo.get("content", ""))
        
        base_filename = f"{date_prefix}_{category}_{summary}"
        filepath = os.path.join(args.target_dir, f"{base_filename}.md")
        
        slug = memo.get("slug", "")
        if os.path.exists(filepath):
            filepath = os.path.join(args.target_dir, f"{base_filename}_{slug}.md")
            
        # Format tags for frontmatter
        yaml_tags = ", ".join([f'"{t.lstrip("#")}"' for t in tags]) if tags else ""
        frontmatter = f"---\ncreated: {created_formatted}\nsource: flomo\ntags: [{yaml_tags}]\n---\n\n"
        
        # Content
        content_md = h2t.handle(memo.get("content", ""))
        
        with open(filepath, "w", encoding="utf-8") as f:
            f.write(frontmatter + content_md)
            
    # Update state file
    now_utc = datetime.now(timezone.utc)
    state_data = {
        "last_sync_time": now_utc.isoformat()
    }
    with open(args.state_file, "w", encoding="utf-8") as f:
        json.dump(state_data, f, indent=2)

if __name__ == "__main__":
    main()