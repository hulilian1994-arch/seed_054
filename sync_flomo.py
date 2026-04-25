import os
import json
import time
import re
from datetime import datetime
from playwright.sync_api import sync_playwright

OUTPUT_DIR = "/workspace/思维碎片/"
SYNC_RECORD_FILE = os.path.join(OUTPUT_DIR, ".last_sync.json")

def load_last_sync_time():
    if os.path.exists(SYNC_RECORD_FILE):
        with open(SYNC_RECORD_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data.get("last_sync_time", "1970-01-01 00:00:00")
    return "1970-01-01 00:00:00"

def save_last_sync_time(sync_time):
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    with open(SYNC_RECORD_FILE, "w", encoding="utf-8") as f:
        json.dump({"last_sync_time": sync_time}, f)

def format_to_markdown(memo):
    try:
        import markdownify
        content = markdownify.markdownify(memo.get("content", ""))
    except ImportError:
        content = memo.get("content", "")
        content = re.sub(r'<[^>]+>', '', content)
    
    created_at = memo.get("created_at", "")
    slug = memo.get("slug", "memo")
    tags = memo.get("tags", [])
    
    md_content = f"---\n"
    md_content += f"created_at: {created_at}\n"
    md_content += f"updated_at: {memo.get('updated_at', '')}\n"
    md_content += f"slug: {slug}\n"
    if tags:
        md_content += f"tags: {', '.join(tags)}\n"
    md_content += f"---\n\n"
    md_content += content.strip()
    
    return md_content

def main():
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    last_sync = load_last_sync_time()
    print(f"上次同步时间: {last_sync}")
    
    new_memos = []
    memos_data = []
    
    with sync_playwright() as p:
        user_data_dir = "/workspace/.flomo_browser_profile"
        # In CI/headless environments, headless must be True unless Xvfb is running.
        # But if you run this locally, set headless=False to log in.
        # Check if we are running in CI or non-interactive environment
        is_ci = os.environ.get("CI") == "true" or not os.environ.get("DISPLAY")
        
        try:
            browser = p.chromium.launch_persistent_context(
                user_data_dir=user_data_dir,
                headless=is_ci,
                args=["--no-sandbox", "--disable-setuid-sandbox"]
            )
        except Exception as e:
            print(f"Failed to launch browser: {e}")
            return

        page = browser.new_page()
        
        def handle_response(response):
            if "api/v1/memo" in response.url and response.status == 200:
                if response.request.method == "GET":
                    try:
                        data = response.json()
                        if "data" in data:
                            memos_data.extend(data["data"])
                        elif isinstance(data, list):
                            memos_data.extend(data)
                    except Exception as e:
                        pass

        page.on("response", handle_response)
        
        print("正在打开 flomo 网页版...")
        page.goto("https://v.flomoapp.com/")
        
        try:
            page.wait_for_load_state("networkidle")
            
            if "login" in page.url:
                print("【注意】检测到未登录！")
                if is_ci:
                    print("当前为无头(CI)环境，无法进行交互式登录。")
                    print("请在本地有图形界面的环境中运行此脚本，或者提供已经登录的 user_data_dir。")
                    browser.close()
                    return
                else:
                    print("请在弹出的浏览器窗口中完成登录。等待登录完成...")
                    page.wait_for_url("**/mine**", timeout=0)
                    print("登录成功！")
            
            print("等待获取思维碎片...")
            page.wait_for_timeout(5000)
            
            if not memos_data:
                print("未拦截到数据，尝试刷新页面获取...")
                page.reload()
                page.wait_for_timeout(8000)
                
        except Exception as e:
            print(f"执行过程中发生错误: {e}")
            
        print(f"总共拦截到 {len(memos_data)} 条记录。")
        
        latest_time = last_sync
        
        # Deduplicate memos by slug
        seen_slugs = set()
        unique_memos = []
        for m in memos_data:
            slug = m.get("slug")
            if slug not in seen_slugs:
                seen_slugs.add(slug)
                unique_memos.append(m)
        
        for memo in unique_memos:
            memo_time = memo.get("updated_at") or memo.get("created_at")
            if not memo_time:
                continue
                
            if memo_time > last_sync:
                new_memos.append(memo)
                if memo_time > latest_time:
                    latest_time = memo_time
                    
        print(f"筛选出 {len(new_memos)} 条新记录（自上次同步后更新或新增的）。")
        
        for memo in new_memos:
            slug = memo.get("slug", "memo")
            md_content = format_to_markdown(memo)
            
            created_at = memo.get("created_at", "unknown").replace(":", "-").replace(" ", "_")
            filename = f"{created_at}_{slug}.md"
            filepath = os.path.join(OUTPUT_DIR, filename)
            
            with open(filepath, "w", encoding="utf-8") as f:
                f.write(md_content)
                
            print(f"已保存: {filename}")
            
        if new_memos:
            save_last_sync_time(latest_time)
            print(f"已将最新同步时间更新为: {latest_time}")
        else:
            print("没有新的思维碎片需要同步。")
            
        browser.close()

if __name__ == "__main__":
    main()