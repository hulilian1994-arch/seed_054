# Flomo 思维碎片自动同步脚本

每天从 flomo 网页版通过网络请求拦截（抓包）的方式获取新增的思维碎片，并将它们格式化为 Markdown 文件，保存到本地目录中。脚本会自动比对上次同步的时间点，确保只同步新增的内容。

## 环境要求
- Python 3.8+
- 安装依赖库和 Playwright 浏览器

## 安装与初始化
1. 安装 Python 依赖：
   ```bash
   pip install -r requirements.txt
   ```
2. 安装 Playwright 内置浏览器：
   ```bash
   playwright install chromium
   ```

## 运行脚本

### 1. 首次运行（需要登录）
由于需要抓包获取你的 flomo 账号数据，首次运行脚本时必须**在有图形界面的电脑上**运行（Windows/macOS/带桌面环境的 Linux）。
运行命令：
```bash
python sync_flomo.py
```
- 脚本会自动弹出一个 Chromium 浏览器窗口，并打开 flomo 登录页。
- 请在弹出的浏览器中手动完成登录（微信扫码或账号密码）。
- 登录成功后，脚本会自动抓取思维碎片数据，并将你的登录状态保存在同目录下的 `flomo_state.json` 文件中。
- 以后再运行脚本时，只要该文件有效，就不需要再次扫码登录。

### 2. 每天自动同步
如果需要在无图形界面的服务器上每天定时运行，可以设置环境变量 `HEADLESS=true` 以无头模式运行：
```bash
HEADLESS=true python sync_flomo.py
```
*(注意：在服务器上运行前，请先在本地电脑上执行一遍首次运行的流程，然后将生成的 `flomo_state.json` 文件一并上传到服务器目录中。)*

## 输出说明
- 抓取到的思维碎片会自动保存在 `/workspace/思维碎片/` 目录下（可修改代码中的 `WORKSPACE_DIR` 更改路径）。
- 每个碎片会被保存为一个独立的 Markdown 文件。
- 文件名格式为：`YYYY-MM-DD_HH-MM-SS_slug.md`。
- 上次同步时间会记录在 `last_sync.json` 中。
