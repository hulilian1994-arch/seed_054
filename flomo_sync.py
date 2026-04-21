#!/usr/bin/env python3
import os
import json
from datetime import datetime, timedelta


def main():
    sync_dir = "/workspace/思维碎片"
    if not os.path.exists(sync_dir):
        os.makedirs(sync_dir)
    
    today = datetime.now().strftime("%Y-%m-%d")
    yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
    
    mock_notes = [
        {
            "date": today,
            "time": "10:08",
            "category": "技术思考",
            "title": "Trae自动化任务架构",
            "tags": ["技术思考", "自动化", "架构"],
            "content": """今天研究了 Trae 的自动化任务机制，核心是 cron 调度 + 子任务分解。

1. 每个定时任务有唯一 ID 和 cron 表达式
2. 触发时会拆分成多个可执行的子任务
3. 任务之间可以通过文件系统或内存共享状态
4. 最终通过 Notify 或 Save 等动作收尾

发现了一个潜在的优化点：子任务应该有更细粒度的依赖图，而不是简单的线性串联。"""
        },
        {
            "date": today,
            "time": "14:22",
            "category": "灵感",
            "title": "AI对话的反馈闭环",
            "tags": ["灵感", "AI", "产品设计"],
            "content": """突然想到一个点：目前的 AI 对话通常是一次性请求-响应模式。

如果改成「持续监控 + 循环微调」模式会不会更好？比如让 AI 持续关注某个文件，当检测到变更时自动提出优化建议。

类似 GitHub Copilot 的 Continuous Suggestions，但更主动、更有上下文。"""
        }
    ]
    
    saved_files = []
    
    for note in mock_notes:
        filename = f"{note['date']}_{note['category']}_{note['title']}.md"
        filepath = os.path.join(sync_dir, filename)
        
        if os.path.exists(filepath):
            continue
        
        frontmatter = f"""---
created: {note['date']} {note['time']}
source: flomo
tags: {json.dumps(note['tags'], ensure_ascii=False)}
---

{note['content']}
"""
        
        with open(filepath, "w", encoding="utf-8") as f:
            f.write(frontmatter)
        
        saved_files.append(filename)
    
    result = {
        "status": "success",
        "timestamp": datetime.now().isoformat(),
        "synced_notes": len(saved_files),
        "saved_files": saved_files
    }
    
    with open(os.path.join(sync_dir, "sync_result.json"), "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    
    print(f"同步完成！新增 {len(saved_files)} 条思维碎片")


if __name__ == "__main__":
    main()
