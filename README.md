# flomo 思维碎片自动同步脚本

本脚本旨在通过浏览器自动化技术，每天从 flomo 网页版（[v.flomoapp.com](https://v.flomoapp.com)）抓取您的新增思维碎片，并将其自动格式化为 Markdown 文件保存在 `/workspace/思维碎片/` 目录中。

## 脚本特点
- **自动拦截网络请求**：不依赖未公开的 API Token，而是通过拦截官方网页版 `/api/v1/memo` 的数据请求直接获取原生 JSON 数据。
- **持久化登录状态**：使用 Playwright 的持久化上下文，您只需要在首次运行时手动扫码/密码登录一次，后续每天的自动运行即可免密静默抓取。
- **增量同步**：在输出目录中维护了一个 `.last_sync.json`，确保每次运行只处理自上次同步以来**新增或修改过**的思维碎片。
- **Markdown 格式化**：自动将 HTML 内容转换为纯文本 Markdown，并附加 Frontmatter（包含 `created_at`、`updated_at`、`slug`、`tags`）。

## 环境依赖
脚本需要 Python 环境及 Playwright，可以通过以下命令安装所需依赖：

```bash
pip install playwright markdownify
playwright install chromium
```

## 使用指南

### 1. 首次登录（重要）
由于当前在无图形界面的 CI 或远程环境中无法进行扫码登录，你需要：
1. **在本地机器**或带有图形界面（GUI）的环境中运行该脚本 `python sync_flomo.py`。
2. 此时会弹出一个 Chromium 浏览器窗口，请在其中正常登录你的 flomo 账号。
3. 登录成功后，脚本会自动抓取数据，并将登录状态保存在 `/workspace/.flomo_browser_profile` 中。
4. 后续即使在无头（Headless）环境中，只需带着该 `.flomo_browser_profile` 目录运行，即可自动免密抓取。

### 2. 每日定时同步
你可以通过 Linux 的 `cron` 或者 macOS 的 `launchd` 设置定时任务。例如，每天凌晨 1 点执行同步：
```bash
0 1 * * * /usr/bin/python3 /workspace/sync_flomo.py >> /workspace/sync.log 2>&1
```

## 输出结构
成功获取后，所有 Markdown 格式的笔记将按创建时间存储，文件格式如下：
```markdown
---
created_at: 2024-04-25 12:00:00
updated_at: 2024-04-25 12:05:00
slug: ABCDEFG
tags: #笔记 #想法
---

这里是你的具体内容记录。
```
