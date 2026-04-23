import argparse
import os
import sys
import json
import datetime
import re
import urllib.request
import urllib.error

try:
    from flomo import Flomo, Parser
    import html2text
except ImportError:
    print("Required packages (flomo, html2text) are not installed.")
    sys.exit(1)

def parse_args():
    parser = argparse.ArgumentParser(description="Sync flomo memos to Obsidian")
    parser.add_argument('--token-file', required=True, help='Path to token file')
    parser.add_argument('--target-dir', required=True, help='Directory to save markdown files')
    parser.add_argument('--state-file', required=True, help='Path to state file')
    parser.add_argument('--since-days', type=int, default=1, help='Fetch memos from last N days')
    parser.add_argument('--tz', default='Asia/Shanghai', help='Timezone name')
    parser.add_argument('--tz-param', default='8:0', help='Timezone parameter for API')
    return parser.parse_args()

def generate_filename(memo, text, existing_names):
    # Parse created_at "2026-04-06 09:12:00"
    try:
        created_dt = datetime.datetime.strptime(memo['created_at'], '%Y-%m-%d %H:%M:%S')
    except ValueError:
        created_dt = datetime.datetime.fromisoformat(memo['created_at'])
        
    date_str = created_dt.strftime('%Y-%m-%d')
    
    tags = memo.get('tags', [])
    if tags:
        category = tags[0]
        if len(tags) > 1:
            summary = "".join(tags[1:])
        else:
            clean_text = re.sub(r'#\S+', '', text).strip()
            first_line = clean_text.split('\n')[0].strip()
            summary = re.sub(r'[^\w]', '', first_line)[:15]
    else:
        category = "未分类"
        clean_text = re.sub(r'#\S+', '', text).strip()
        first_line = clean_text.split('\n')[0].strip()
        summary = re.sub(r'[^\w]', '', first_line)[:15]
        
    if not summary:
        summary = "碎片"
        
    base_name = f"{date_str}_{category}_{summary}"
    
    slug = memo.get('slug', 'unknown')
    final_name = f"{base_name}.md"
    if final_name in existing_names:
        final_name = f"{base_name}_{slug}.md"
        
    return final_name

def main():
    args = parse_args()
    
    if not os.path.exists(args.token_file):
        print(f"Error: Token file {args.token_file} does not exist.")
        sys.exit(1)
        
    with open(args.token_file, 'r', encoding='utf-8') as f:
        token = f.read().strip()
        
    if not token:
        print(f"Error: Token file {args.token_file} is empty.")
        sys.exit(1)
        
    os.makedirs(args.target_dir, exist_ok=True)
    
    state = {}
    if os.path.exists(args.state_file):
        with open(args.state_file, 'r', encoding='utf-8') as f:
            try:
                state = json.load(f)
            except json.JSONDecodeError:
                state = {}
            
    latest_updated_at = state.get('latest_updated_at')
    
    if not latest_updated_at:
        since_time = datetime.datetime.now() - datetime.timedelta(days=args.since_days)
        latest_updated_at = int(since_time.timestamp())
        
    print(f"Fetching memos updated since {latest_updated_at}")
    
    flomo_client = Flomo(token)
    memos_to_save = []
    
    try:
        params = {}
        while True:
            batch = flomo_client.request(params)
            if not batch:
                break
                
            reached_end = False
            for memo in batch:
                try:
                    updated_at_dt = datetime.datetime.strptime(memo["updated_at"], '%Y-%m-%d %H:%M:%S')
                except ValueError:
                    updated_at_dt = datetime.datetime.fromisoformat(memo["updated_at"])
                    
                updated_at_ts = int(updated_at_dt.timestamp())
                
                if updated_at_ts <= latest_updated_at:
                    reached_end = True
                    break
                    
                memos_to_save.append(memo)
                
            if reached_end:
                break
                
            if len(batch) < flomo_client.limit:
                break
                
            last_memo = batch[-1]
            try:
                last_dt = datetime.datetime.strptime(last_memo["updated_at"], '%Y-%m-%d %H:%M:%S')
            except ValueError:
                last_dt = datetime.datetime.fromisoformat(last_memo["updated_at"])
                
            params = {
                "latest_slug": last_memo["slug"],
                "latest_updated_at": int(last_dt.timestamp())
            }
            
    except Exception as e:
        print(f"Error fetching memos: {e}")
        sys.exit(1)
        
    existing_files = set(os.listdir(args.target_dir))
    new_latest_updated_at = latest_updated_at
    
    h = html2text.HTML2Text()
    h.ignore_links = False
    
    saved_count = 0
    
    # Process memos in reverse (oldest to newest) to correctly update latest_updated_at
    for memo in reversed(memos_to_save):
        try:
            updated_at_dt = datetime.datetime.strptime(memo["updated_at"], '%Y-%m-%d %H:%M:%S')
        except ValueError:
            updated_at_dt = datetime.datetime.fromisoformat(memo["updated_at"])
            
        updated_at_ts = int(updated_at_dt.timestamp())
        
        if updated_at_ts > new_latest_updated_at:
            new_latest_updated_at = updated_at_ts
            
        text = h.handle(memo['content']).strip()
        filename = generate_filename(memo, text, existing_files)
        filepath = os.path.join(args.target_dir, filename)
        
        try:
            created_dt = datetime.datetime.strptime(memo['created_at'], '%Y-%m-%d %H:%M:%S')
        except ValueError:
            created_dt = datetime.datetime.fromisoformat(memo['created_at'])
            
        created_str = created_dt.strftime('%Y-%m-%d %H:%M')
        
        tags = memo.get('tags', [])
        # Format tags properly for frontmatter, without quotes
        tags_str = ", ".join(tags)
        
        content = f"---\n"
        content += f"created: {created_str}\n"
        content += f"source: flomo\n"
        content += f"tags: [{tags_str}]\n"
        content += f"---\n\n"
        content += text + "\n"
        
        with open(filepath, 'w', encoding='utf-8') as f:
            f.write(content)
            
        existing_files.add(filename)
        print(f"Saved {filename}")
        saved_count += 1
        
    state['latest_updated_at'] = new_latest_updated_at
    with open(args.state_file, 'w', encoding='utf-8') as f:
        json.dump(state, f, indent=2)
        
    print(f"Sync complete. Saved {saved_count} memos. Updated cursor to {new_latest_updated_at}.")

if __name__ == "__main__":
    main()
