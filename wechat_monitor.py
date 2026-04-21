#!/usr/bin/env python3
import json
import os
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path
import urllib.request
import urllib.error

SCRIPT_DIR = Path(__file__).parent.absolute()
CONFIG_FILE = SCRIPT_DIR / "wechat_monitor_config.json"
STATE_FILE = SCRIPT_DIR / "wechat_monitor_state.json"
OUTPUT_DIR = SCRIPT_DIR / "wechat_articles"

def load_config():
    if not CONFIG_FILE.exists():
        raise FileNotFoundError(f"配置文件不存在: {CONFIG_FILE}")
    with open(CONFIG_FILE, 'r', encoding='utf-8') as f:
        return json.load(f)

def load_state():
    if STATE_FILE.exists():
        with open(STATE_FILE, 'r', encoding='utf-8') as f:
            return json.load(f)
    return {"seen_articles": [], "last_check": None}

def save_state(state):
    with open(STATE_FILE, 'w', encoding='utf-8') as f:
        json.dump(state, f, ensure_ascii=False, indent=2)

def fetch_rss(rss_url):
    headers = {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Accept": "application/rss+xml, application/xml, text/xml, */*"
    }
    
    req = urllib.request.Request(rss_url, headers=headers)
    
    try:
        with urllib.request.urlopen(req, timeout=30) as response:
            return response.read().decode('utf-8')
    except urllib.error.HTTPError as e:
        print(f"请求失败: {e.code} - {e.reason}")
        return None
    except Exception as e:
        print(f"请求异常: {e}")
        return None

def parse_rss(xml_content):
    articles = []
    try:
        root = ET.fromstring(xml_content)
        
        ns = {
            'atom': 'http://www.w3.org/2005/Atom',
            'content': 'http://purl.org/rss/1.0/modules/content/'
        }
        
        channel = root.find('channel')
        if channel is None:
            channel = root
        
        for item in channel.findall('item'):
            title_elem = item.find('title')
            link_elem = item.find('link')
            pub_date_elem = item.find('pubDate')
            
            title = title_elem.text if title_elem is not None and title_elem.text else "无标题"
            link = link_elem.text if link_elem is not None and link_elem.text else ""
            pub_date = pub_date_elem.text if pub_date_elem is not None else ""
            
            guid_elem = item.find('guid')
            article_id = guid_elem.text if guid_elem is not None and guid_elem.text else link
            
            articles.append({
                "id": article_id,
                "title": title,
                "link": link,
                "pub_date": pub_date
            })
        
        if not articles:
            for entry in root.findall('{http://www.w3.org/2005/Atom}entry'):
                title_elem = entry.find('{http://www.w3.org/2005/Atom}title')
                link_elem = entry.find('{http://www.w3.org/2005/Atom}link')
                pub_date_elem = entry.find('{http://www.w3.org/2005/Atom}published')
                id_elem = entry.find('{http://www.w3.org/2005/Atom}id')
                
                title = title_elem.text if title_elem is not None and title_elem.text else "无标题"
                link = link_elem.get('href', '') if link_elem is not None else ""
                pub_date = pub_date_elem.text if pub_date_elem is not None else ""
                article_id = id_elem.text if id_elem is not None and id_elem.text else link
                
                articles.append({
                    "id": article_id,
                    "title": title,
                    "link": link,
                    "pub_date": pub_date
                })
        
    except ET.ParseError as e:
        print(f"RSS 解析错误: {e}")
    except Exception as e:
        print(f"解析异常: {e}")
    
    return articles

def save_new_article(article, account_name):
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    safe_title = "".join(c for c in article["title"] if c.isalnum() or c in " _-")[:50]
    filename = f"{timestamp}_{safe_title}.json"
    
    file_path = OUTPUT_DIR / filename
    
    record = {
        "account": account_name,
        "title": article["title"],
        "link": article["link"],
        "pub_date": article["pub_date"],
        "detected_at": datetime.now().isoformat()
    }
    
    with open(file_path, 'w', encoding='utf-8') as f:
        json.dump(record, f, ensure_ascii=False, indent=2)
    
    print(f"发现新文章: {article['title']}")
    print(f"链接: {article['link']}")
    print(f"已保存到: {file_path}")
    
    return str(file_path)

def check_wechat_articles():
    print(f"[{datetime.now().isoformat()}] 开始检测公众号新文章...")
    
    try:
        config = load_config()
    except FileNotFoundError as e:
        print(f"错误: {e}")
        return False
    
    accounts = config.get("accounts", [])
    if not accounts:
        print("错误: 配置中没有公众号信息")
        return False
    
    state = load_state()
    seen_articles = set(state.get("seen_articles", []))
    new_articles_found = 0
    
    for account in accounts:
        name = account.get("name", "未知公众号")
        rss_url = account.get("rss_url", "")
        
        if not rss_url:
            print(f"跳过 {name}: 未配置 RSS 地址")
            continue
        
        print(f"\n检测公众号: {name}")
        print(f"RSS 地址: {rss_url}")
        
        xml_content = fetch_rss(rss_url)
        if not xml_content:
            print(f"获取 {name} 的 RSS 失败")
            continue
        
        articles = parse_rss(xml_content)
        if not articles:
            print(f"{name} 没有解析到文章")
            continue
        
        print(f"获取到 {len(articles)} 篇文章")
        
        for article in articles:
            article_id = article.get("id", "")
            if article_id and article_id not in seen_articles:
                save_new_article(article, name)
                seen_articles.add(article_id)
                new_articles_found += 1
    
    state["seen_articles"] = list(seen_articles)
    state["last_check"] = datetime.now().isoformat()
    save_state(state)
    
    print(f"\n检测完成，发现 {new_articles_found} 篇新文章")
    return True

if __name__ == "__main__":
    check_wechat_articles()
