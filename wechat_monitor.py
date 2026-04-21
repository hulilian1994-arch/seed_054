import requests
from bs4 import BeautifulSoup
import time
import schedule

# 存储最新一篇文章的标题和链接，用于避免重复推送
latest_article_title = None

def get_latest_article():
    global latest_article_title
    account_name = "suibe青春统数"
    
    # 搜狗微信搜索接口（作为免登录抓取微信公众号文章的常用入口）
    url = f"https://weixin.sogou.com/weixin?type=1&query={account_name}&ie=utf8&s_from=input&_sug_=n&_sug_type_="
    
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        "Connection": "keep-alive"
    }
    
    try:
        print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] 正在检测公众号「{account_name}」是否有新文章...")
        response = requests.get(url, headers=headers, timeout=10)
        response.raise_for_status()
        
        soup = BeautifulSoup(response.text, 'html.parser')
        
        # 搜狗微信搜索页面中，公众号列表对应的 ul
        account_list = soup.find('ul', class_='news-list2')
        if not account_list:
            print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] 未找到公众号列表，可能触发了搜狗的反爬验证码机制。")
            return
            
        # 提取第一个公众号结果（通常是完全匹配的结果）
        first_account = account_list.find('li')
        if not first_account:
            print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] 未匹配到相关公众号。")
            return
            
        # 搜狗搜索结果中会展示公众号的最新群发文章（通常在 dl 标签内）
        latest_dl = first_account.find('dl')
        if latest_dl and latest_dl.find('a'):
            a_tag = latest_dl.find('a')
            title = a_tag.text.strip()
            # 搜狗搜索的链接通常是相对路径
            link = a_tag.get('href')
            if link and link.startswith('/'):
                link = f"https://weixin.sogou.com{link}"
                
            # 判断是否是新文章
            if title != latest_article_title:
                print("\n======================================")
                print(f"📢 发现新文章发布！")
                print(f"📌 标题: {title}")
                print(f"🔗 链接: {link}")
                print("======================================\n")
                latest_article_title = title
            else:
                print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] 暂无新文章发布。最新文章仍为：《{title}》")
        else:
            print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] 未在该页面找到最新文章信息。")
            
    except requests.exceptions.RequestException as e:
        print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] 网络请求失败: {e}")
    except Exception as e:
        print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] 解析过程发生错误: {e}")

def main():
    print("======================================")
    print("🚀 微信公众号监控脚本已启动")
    print("🎯 监控目标: suibe青春统数")
    print("⏱️  检测频率: 每 5 分钟")
    print("======================================\n")
    
    # 启动时先立即执行一次检测
    get_latest_article()
    
    # 设定定时任务：每 5 分钟执行一次
    schedule.every(5).minutes.do(get_latest_article)
    
    # 保持脚本持续运行
    while True:
        schedule.run_pending()
        time.sleep(1)

if __name__ == "__main__":
    main()
