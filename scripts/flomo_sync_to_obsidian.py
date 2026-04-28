import os
import sys
import json
import argparse
import re
import urllib.request
import urllib.error
from datetime import datetime, timedelta, timezone

def parse_args():
    parser = argparse.ArgumentParser(description="Flomo to Obsidian Sync")
    parser.add_argument("--token-file", required=True, help="Path to token file")
    parser.add_argument("--target-dir", required=True, help="Target directory for markdown files")
    parser.add_argument("--state-file", required=True, help="Path to state file")
    parser.add_argument("--since-days", type=int, default=1, help="Days to look back if no state")
    parser.add_argument("--tz", default="Asia/Shanghai", help="Timezone name")
    parser.add_argument("--tz-param", default="8:0", help="Timezone offset (hours:minutes)")
    return parser.parse_args()

def get_tz(tz_param):
    try:
        parts = tz_param.split(':')
        h = int(parts[0])
        m = int(parts[1]) if len(parts) > 1 else 0
        if h < 0:
            m = -m
        return timezone(timedelta(hours=h, minutes=m))
    except Exception:
        return timezone.utc

def clean_text(text):
    text = re.sub(r'<[^>]+>', '', text)
    text = re.sub(r'#\S+', '', text)
    text = text.replace('\n', ' ').strip()
    return text

def generate_filename(memo, tz):
    created_at = memo.get('created_at', '')
    if created_at:
        try:
            dt = datetime.fromisoformat(created_at.replace('Z', '+00:00')).astimezone(tz)
            date_str = dt.strftime('%Y-%m-%d')
        except ValueError:
            date_str = datetime.now(tz).strftime('%Y-%m-%d')
    else:
        date_str = datetime.now(tz).strftime('%Y-%m-%d')

    tags = memo.get('tags', [])
    first_tag = "无标签"
    if tags:
        first_tag = str(tags[0]).replace('#', '').strip()
    
    content = memo.get('content', '')
    summary = clean_text(content)[:15].replace('/', '_').replace('\\', '_')
    if not summary:
        summary = "无标题"
    
    return f"{date_str}_{first_tag}_{summary}"

def main():
    args = parse_args()
    
    if not os.path.exists(args.token_file):
        print(f"Error: Token file '{args.token_file}' does not exist.")
        sys.exit(1)
        
    with open(args.token_file, 'r', encoding='utf-8') as f:
        token = f.read().strip()
        
    if not token:
        print(f"Error: Token file '{args.token_file}' is empty.")
        sys.exit(1)

    os.makedirs(args.target_dir, exist_ok=True)
    
    state = {}
    if os.path.exists(args.state_file):
        try:
            with open(args.state_file, 'r', encoding='utf-8') as f:
                state = json.load(f)
        except Exception:
            pass

    tz = get_tz(args.tz_param)
    last_sync = state.get("last_sync_time")
    if not last_sync:
        start_time = datetime.now(timezone.utc) - timedelta(days=args.since_days)
        last_sync = start_time.isoformat()

    print(f"Syncing memos since {last_sync}...")
    
    url = "https://flomoapp.com/api/v1/memo/"
    req = urllib.request.Request(url)
    req.add_header("Authorization", f"Bearer {token}")
    req.add_header("Content-Type", "application/json")
    
    try:
        response = urllib.request.urlopen(req)
        data = json.loads(response.read().decode('utf-8'))
        memos = data.get("data", [])
    except urllib.error.URLError as e:
        print(f"Failed to fetch from flomo: {e}")
        sys.exit(1)

    new_last_sync = last_sync
    processed_count = 0
    
    for memo in memos:
        updated_at = memo.get('updated_at', '')
        if updated_at and updated_at <= last_sync:
            continue
            
        if updated_at > new_last_sync:
            new_last_sync = updated_at
            
        slug = memo.get('slug', 'unknown')
        base_name = generate_filename(memo, tz)
        
        file_name = f"{base_name}.md"
        file_path = os.path.join(args.target_dir, file_name)
        
        if os.path.exists(file_path):
            file_name = f"{base_name}_{slug}.md"
            file_path = os.path.join(args.target_dir, file_name)
            
        tags = memo.get('tags', [])
        tags_yaml = json.dumps(tags, ensure_ascii=False)
        
        created_at_raw = memo.get('created_at', '')
        try:
            created_at_local = datetime.fromisoformat(created_at_raw.replace('Z', '+00:00')).astimezone(tz)
            created_str = created_at_local.strftime('%Y-%m-%d %H:%M:%S')
        except ValueError:
            created_str = created_at_raw
            
        content = memo.get('content', '')
        
        markdown = f"---\ncreated: {created_str}\nsource: flomo\ntags: {tags_yaml}\n---\n{content}\n"
        with open(file_path, 'w', encoding='utf-8') as f:
            f.write(markdown)
            
        processed_count += 1
        print(f"Saved: {file_name}")

    state["last_sync_time"] = new_last_sync
    with open(args.state_file, 'w', encoding='utf-8') as f:
        json.dump(state, f, ensure_ascii=False, indent=2)
        
    print(f"Sync complete. {processed_count} memos saved.")

if __name__ == "__main__":
    main()
