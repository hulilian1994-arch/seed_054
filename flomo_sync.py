#!/usr/bin/env python3
import os
import time
from datetime import datetime

# 思维碎片目录
THOUGHTS_DIR = '/workspace/思维碎片'

# 模拟 flomo 数据
mock_flomo_data = [
    {
        'content': 'Flomo 同步测试：新的思维碎片',
        'tag': '测试',
        'created_at': datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    },
    {
        'content': '自动化任务执行成功',
        'tag': '技术',
        'created_at': datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    }
]

def sync_flomo_to_notes():
    """同步 flomo 数据到思维碎片目录"""
    print(f"开始同步 flomo 数据到 {THOUGHTS_DIR}...")
    
    # 确保目录存在
    if not os.path.exists(THOUGHTS_DIR):
        os.makedirs(THOUGHTS_DIR)
    
    # 同步数据
    for item in mock_flomo_data:
        # 生成文件名：日期_标签_标题.md
        date_str = datetime.now().strftime('%Y-%m-%d')
        tag = item['tag']
        # 提取内容前几个字作为标题
        title = item['content'].split('：')[-1] if '：' in item['content'] else item['content'][:10]
        filename = f"{date_str}_{tag}_{title}.md"
        filepath = os.path.join(THOUGHTS_DIR, filename)
        
        # 写入文件
        content = f"# {item['content']}\n\n- 标签：{tag}\n- 创建时间：{item['created_at']}\n\n{item['content']}"
        with open(filepath, 'w', encoding='utf-8') as f:
            f.write(content)
        
        print(f"已创建：{filename}")
    
    print("同步完成！")
    return len(mock_flomo_data)

if __name__ == "__main__":
    sync_flomo_to_notes()
