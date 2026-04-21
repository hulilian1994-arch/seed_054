#!/usr/bin/env python3
import json
import os
import re
from datetime import datetime
from pathlib import Path
import urllib.request
import urllib.error

SCRIPT_DIR = Path(__file__).parent.absolute()
CONFIG_FILE = SCRIPT_DIR / "flomo_config.json"
STATE_FILE = SCRIPT_DIR / "flomo_sync_state.json"

def load_config():
    if not CONFIG_FILE.exists():
        raise FileNotFoundError(f"配置文件不存在: {CONFIG_FILE}")
    with open(CONFIG_FILE, 'r', encoding='utf-8') as f:
        return json.load(f)

def load_state():
    if STATE_FILE.exists():
        with open(STATE_FILE, 'r', encoding='utf-8') as f:
            return json.load(f)
    return {"last_sync_time": None, "synced_ids": []}

def save_state(state):
    with open(STATE_FILE, 'w', encoding='utf-8') as f:
        json.dump(state, f, ensure_ascii=False, indent=2)

def fetch_memo_list(config, since_time=None):
    url = config.get("api_url", "https://flomoapp.com/api/v1/memo/list/")
    cookie = config.get("cookie", "")
    
    headers = {
        "Cookie": cookie,
        "Content-Type": "application/json",
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"
    }
    
    body = {}
    if since_time:
        body["since_time"] = since_time
    
    data = json.dumps(body).encode('utf-8')
    req = urllib.request.Request(url, data=data, headers=headers, method='POST')
    
    try:
        with urllib.request.urlopen(req, timeout=30) as response:
            return json.loads(response.read().decode('utf-8'))
    except urllib.error.HTTPError as e:
        print(f"请求失败: {e.code} - {e.reason}")
        return None
    except Exception as e:
        print(f"请求异常: {e}")
        return None

def sanitize_filename(text, max_length=50):
    text = re.sub(r'[<>:"/\\|?*\n\r]', '', text)
    text = text.strip()[:max_length]
    return text if text else "untitled"

def extract_title(memo_content):
    first_line = memo_content.split('\n')[0].strip()
    title = re.sub(r'^#+\s*', '', first_line)
    return sanitize_filename(title) if title else "无标题"

def format_memo_as_markdown(memo):
    content = memo.get("content", "")
    created_at = memo.get("created_at", "")
    memo_id = memo.get("slug", memo.get("id", ""))
    
    tags = memo.get("tags", [])
    tags_str = " ".join([f"#{tag}" for tag in tags]) if tags else ""
    
    formatted = f"""---
flomo_id: {memo_id}
created_at: {created_at}
tags: {tags_str}
---

{content}
"""
    return formatted

def save_memo_to_obsidian(memo, output_dir):
    output_path = Path(output_dir)
    output_path.mkdir(parents=True, exist_ok=True)
    
    created_at = memo.get("created_at", "")
    if created_at:
        try:
            dt = datetime.fromisoformat(created_at.replace('Z', '+00:00'))
            date_str = dt.strftime("%Y-%m-%d")
        except:
            date_str = datetime.now().strftime("%Y-%m-%d")
    else:
        date_str = datetime.now().strftime("%Y-%m-%d")
    
    title = extract_title(memo.get("content", ""))
    filename = f"{date_str}_{title}.md"
    
    file_path = output_path / filename
    counter = 1
    while file_path.exists():
        filename = f"{date_str}_{title}_{counter}.md"
        file_path = output_path / filename
        counter += 1
    
    content = format_memo_as_markdown(memo)
    with open(file_path, 'w', encoding='utf-8') as f:
        f.write(content)
    
    print(f"已保存: {file_path}")
    return str(file_path)

def sync_flomo_to_obsidian():
    print(f"[{datetime.now().isoformat()}] 开始同步 flomo 到 Obsidian...")
    
    try:
        config = load_config()
    except FileNotFoundError as e:
        print(f"错误: {e}")
        return False
    
    output_dir = config.get("output_dir", "/workspace/思维碎片")
    state = load_state()
    
    since_time = state.get("last_sync_time")
    synced_ids = set(state.get("synced_ids", []))
    
    print(f"上次同步时间: {since_time}")
    print(f"目标目录: {output_dir}")
    
    result = fetch_memo_list(config, since_time)
    if not result:
        print("获取数据失败")
        return False
    
    memos = result.get("memos", result.get("data", []))
    if not memos:
        print("没有新的思维碎片")
        return True
    
    new_synced_ids = []
    for memo in memos:
        memo_id = memo.get("slug", memo.get("id", ""))
        if memo_id and memo_id not in synced_ids:
            save_memo_to_obsidian(memo, output_dir)
            new_synced_ids.append(memo_id)
            synced_ids.add(memo_id)
    
    if new_synced_ids:
        state["last_sync_time"] = datetime.now().isoformat()
        state["synced_ids"] = list(synced_ids)
        save_state(state)
        print(f"同步完成，新增 {len(new_synced_ids)} 条思维碎片")
    else:
        print("没有新增的思维碎片")
    
    return True

if __name__ == "__main__":
    sync_flomo_to_obsidian()
