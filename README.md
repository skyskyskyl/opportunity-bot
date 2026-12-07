# OpportunityBot — 本地每日机会日报

零外部账号、零第三方依赖（仅需 Python 3 标准库），开箱即用。

---

## 3 步开始使用

1. **双击启动**
   - **Mac**：双击 `点我启动.command`（首次如提示安全性，右键选择「打开」）。
   - **Windows**：先解压下载的压缩包，再双击 `Start_Windows.bat`（或 `点我启动.bat`）；如弹出 Windows Defender 蓝色提示窗，点击「更多信息」->「仍要运行」。
2. **填专业和关键词（无需手动找网址）**
   - 首次打开按 3 步引导选专业、填关键词、设每日自动检查时间（默认 `08:00`）。
   - 无需手动添加任何网址或订阅源，系统会根据你的专业和关键词自动全网搜索科研项目、实习岗位与活跃教授；如有特别想盯紧的页面，也可在「设置与盯紧网址」补充。
3. **看日报与收桌面通知**
   - 在主页点击「立即搜索并生成今日日报」，或保持窗口运行等待每天定时自动生成。
   - 每次生成新日报会自动弹出系统桌面通知，主页左侧按日期归档历史日报，点开即可阅读。
   - 用完点击右上角「安全关闭」即可退出。

---

## 常用命令行（可选）

```bash
python3 tracker.py serve --port 8765 --open   # 启动本地网页
python3 tracker.py run                         # 抓取 + 生成日报 + 弹桌面通知
python3 tracker.py run --no-notify             # 仅抓取并生成日报，不弹通知
python3 tracker.py notify-test                 # 发送一条测试系统通知
python3 tracker.py check                       # 仅检查网址更新
python3 tracker.py digest                      # 仅生成今日日报
python3 tracker.py add --name "示例" --url "https://example.edu" --watch
python3 tracker.py migrate ../summer2027-daily/checked.json
```

运行全部单元测试：

```bash
python3 -m unittest discover -s tests -v
```

---

## 开源协议

本项目基于 [MIT License](LICENSE) 开源。
