import os
import json
import time
import datetime
from playwright.sync_api import sync_playwright
import re

WORKSPACE_DIR = "/workspace/思维碎片/"
STATE_FILE = "flomo_state.json"
LAST_SYNC_FILE = "last_sync.json"

def get_last_sync_time():
    if os.path.exists(LAST_SYNC_FILE):
        try:
            with open(LAST_SYNC_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                return data.get("last_sync_time", "1970-01-01 00:00:00")
        except:
            pass
    return "1970-01-01 00:00:00"

def update_last_sync_time():
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with open(LAST_SYNC_FILE, "w", encoding="utf-8") as f:
        json.dump({"last_sync_time": now}, f, ensure_ascii=False, indent=4)
    return now

def clean_html(raw_html):
    # 简单的清理 HTML 标签的函数
    cleanr = re.compile('<.*?>')
    cleantext = re.sub(cleanr, '', raw_html)
    return cleantext.replace('&nbsp;', ' ').strip()

def main():
    os.makedirs(WORKSPACE_DIR, exist_ok=True)
    last_sync = get_last_sync_time()
    try:
        last_sync_dt = datetime.datetime.strptime(last_sync, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        last_sync_dt = datetime.datetime.strptime("1970-01-01 00:00:00", "%Y-%m-%d %H:%M:%S")
        
    print(f"上次同步时间: {last_sync}")

    memos = []

    with sync_playwright() as p:
        print("启动浏览器...")
        # 默认设置为 False 以便本地运行可以弹出窗口进行登录
        # 如果在无图形界面的服务器上运行，请将 headless 设置为 True，并提前准备好 flomo_state.json 文件
        is_headless = os.getenv("HEADLESS", "false").lower() == "true"
        browser = p.chromium.launch(headless=is_headless)
        
        storage_state = STATE_FILE if os.path.exists(STATE_FILE) else None
        context = browser.new_context(storage_state=storage_state)
        page = context.new_page()

        # 监听并拦截响应以获取 memo 数据
        def handle_response(response):
            if "api/v1/memo" in response.url and response.request.method == "GET":
                try:
                    data = response.json()
                    if data.get("code") == 0 and "data" in data:
                        print(f"成功拦截到接口数据，包含 {len(data['data'])} 条碎片。")
                        memos.extend(data["data"])
                except Exception as e:
                    print(f"解析 JSON 失败: {e}")

        page.on("response", handle_response)

        print("访问 flomo 网页版...")
        page.goto("https://v.flomoapp.com/")
        
        # 检查是否在登录页面
        if "login" in page.url or page.locator("input[placeholder='手机号 / 邮箱']").is_visible():
            print("=====================================================")
            print("检测到未登录！请在弹出的浏览器窗口中完成登录。")
            print("登录完成后，脚本将自动继续执行。请不要关闭浏览器窗口！")
            print("=====================================================")
            # 等待 URL 变为首页，超时时间设为长一点（例如 5 分钟）
            page.wait_for_url("https://v.flomoapp.com/", timeout=300000)
            print("登录成功！保存登录状态...")
            context.storage_state(path=STATE_FILE)
        else:
            print("已检测到登录状态。")
            
        # 登录成功后，页面会自动加载碎片的接口。等待最多10秒钟以便拦截接口数据
        for _ in range(10):
            if memos:
                break
            page.wait_for_timeout(1000)
            
        # 如果 memos 还是空的，可能接口在我们注册拦截器前已经请求完了
        if not memos:
            print("尚未拦截到数据，正在刷新页面以重新获取...")
            page.reload()
            for _ in range(10):
                if memos:
                    break
                page.wait_for_timeout(1000)
            
        browser.close()

    if not memos:
        print("未能获取到思维碎片数据。")
        return

    print(f"\n共获取到 {len(memos)} 条思维碎片。")
    
    # 筛选出新增的（根据创建时间）
    new_memos = []
    for memo in memos:
        created_at_str = memo.get("created_at")
        if not created_at_str:
            continue
            
        try:
            created_at_dt = datetime.datetime.strptime(created_at_str, "%Y-%m-%d %H:%M:%S")
            if created_at_dt > last_sync_dt:
                new_memos.append(memo)
        except ValueError:
            pass

    print(f"其中有 {len(new_memos)} 条是自上次同步以来新增的。")
    
    # 保存为 Markdown
    saved_count = 0
    for memo in new_memos:
        content = memo.get("content", "")
        # 简单清理 HTML
        text_content = clean_html(content)
        
        slug = memo.get("slug", memo.get("id", str(int(time.time()))))
        created_at = memo.get("created_at", "unknown_date")
        
        # 构建安全的文件名
        safe_date = created_at.replace(":", "-").replace(" ", "_")
        filename = f"{safe_date}_{slug}.md"
        filepath = os.path.join(WORKSPACE_DIR, filename)
        
        with open(filepath, "w", encoding="utf-8") as f:
            f.write(f"--- \n")
            f.write(f"slug: {slug}\n")
            f.write(f"created_at: {created_at}\n")
            f.write(f"updated_at: {memo.get('updated_at', '')}\n")
            f.write(f"source: {memo.get('source', '')}\n")
            f.write(f"--- \n\n")
            f.write(text_content)
            
        saved_count += 1

    if saved_count > 0:
        update_last_sync_time()
        print(f"\n成功保存 {saved_count} 条新增思维碎片到 {WORKSPACE_DIR}！")
    else:
        print("\n没有需要保存的新增思维碎片。")

if __name__ == "__main__":
    main()
