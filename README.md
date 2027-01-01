# Codex SessionHub

**尚在开发中 · Under active development**　|　Windows x64　|　1.26.0 Preview 1　|　[MIT License](LICENSE)

[简体中文](#简体中文) · [English](#english) · [预览版下载 / Releases](https://github.com/LyraADHLS/Codex-SessionHub/releases) · [更新说明 / Release notes](docs/releases/v1.26.0-preview.1.md)

**一个悬浮球，跟进多个 Codex 会话。** 一眼看清哪些任务已完成、哪些对话有新提问，方便时再回复。

**One floating orb for your Codex sessions.** See which tasks finished and which sessions have a question. Reply when it suits you.

<p align="center">
  <a href="docs/floating-compact.png"><img src="docs/floating-compact.png" alt="悬浮球和完成角标 / Orb with a completion badge" width="11%"></a>
  &nbsp;&nbsp;
  <a href="docs/question-zh.png"><img src="docs/question-zh.png" alt="开启摘要后的提问卡片 / A question with message previews enabled" width="60%"></a>
</p>

支持简体中文和英文。右键悬浮球即可切换。截图使用模拟数据。本项目由社区独立开发，与 OpenAI 无隶属关系。

The interface supports English and Simplified Chinese. Right-click the orb to switch languages. Screenshots use sample data. This is an independent project unaffiliated with OpenAI.

[对话列表 / Session list](docs/floating.png) · [快速回复 / Quick reply](docs/orb-links.png) · [通知设置 / Notifications](docs/notifications.png) · [中文设置](docs/orb-settings.png) · [English settings](docs/orb-settings-en.png)

## 简体中文

全屏打游戏时，悬浮球默认只亮灯。回到桌面，如果还有待回应的请求或没看过的完成结果，你会看到[一张汇总卡](docs/recap-zh.png)。点汇总卡就能找到对应的会话。

### 快速开始

1. 在 Windows 上安装 Microsoft Store 版 Codex，用 ChatGPT 账号登录并创建一个本机会话。仅安装 Codex CLI 无法运行本工具。
2. 在 [Releases](https://github.com/LyraADHLS/Codex-SessionHub/releases) 找到标记为 **Pre-release** 的 Windows x64 ZIP，解压后运行 `CodexSessionHub.exe`。预览版未签名。若尚无安装包，可[从源码运行](#从源码运行)。
3. 点悬浮球 → **打开看板** → **管理对话**，勾选要跟进的会话，最多 30 个。关掉看板后，悬浮球会继续工作。
4. 点对话名称先看最新一条回复，点 **提问与进度** 展开最近一轮。按 `Ctrl + V` 粘贴截图，`Enter` 发送，`Shift + Enter` 换行。中文选词时按回车不会发送。点蓝色链接可打开网页或本地文件。只打开你信任的链接。

**看额度**　点开悬浮球，在会话列表下方查看当前账号的剩余百分比和本地重置时间。Codex 返回两个额度周期时会并排显示。列表展开时约每两分钟向本机 Codex 查询一次，收起后停止刷新。查看额度不调用模型。

**读长回复**　点右上角的斜向双箭头放大，按 Esc 恢复。右键悬浮球可换字体、调整字号（14–20）。长文可一键跳到开头或末尾。在本次运行中收起再打开同一条回复，会回到上次读到的段落。

点 **×** 会收回悬浮球。右键悬浮球 → **完全退出** → **确认退出** 才会结束程序。退出会清空草稿和本次计数，保留设置及 Codex 对话。

### 切换语言

右键悬浮球，直接选择 **跟随系统**、**简体中文** 或 **English**。也可以打开看板 → **平台设置** → **界面语言**。选中即保存，无需重启。即使尚未登录 Codex 或关闭了提醒，也能从悬浮球切换。

默认跟随 Windows 显示语言。中文系统显示简体中文，其他系统显示英文。手动选择会保存在本机，同一 Windows 用户切换 Codex 账号时仍沿用。切换语言会保留会话原文、草稿、图片、提醒和计数。

### 看懂提醒

| 信号 | 含义和操作 |
| --- | --- |
| 绿点 | 有任务正在执行。默认关闭实时进度提醒，可在右键设置中开启。 |
| 蓝色数字 | 本次启动后成功完成、仍待查看的主任务数。每轮只加一次，进度和子任务不加数。 |
| 琥珀色 | 有提问或授权请求。桌面卡片会保留到你回应、请求结束或手动收起。点 × 后仍有琥珀点，展开列表点琥珀色标签可回原会话。 |
| 玫红色 | 任务失败或中断。普通桌面无声提示约 3 秒，不计入完成数。 |

例如完成了 3 项，你在 Codex 看过 1 项，又在悬浮球里打开了另 1 项的结果。同步后，角标剩 **1**，看板「本次完成」仍是 **3**。只关掉弹窗不会扣数。SessionHub 不改写 Codex 的已读状态，也不补算启动前的消息。

- **想知道在问什么**，右键悬浮球，开启「显示消息摘要」。有公开问题时，[卡片](docs/question-zh.png)会显示问题开头。授权请求只显示类型。
- **想知道等了多久**，点开[对话列表](docs/elapsed-zh.png)。执行中的会话显示运行时长，有提问或授权请求时显示等待时长。

- **想在全屏时看到重要回复**，右键悬浮球，分别开启「蓝色链接提醒」和「持续模式阶段回复」。两项默认关闭。前者提醒你查看网页或文件，后者只提醒持续模式下单独发出的答复。「正在检查文件」这类普通进度由另一个开关控制。
- **同一条回复只弹一张卡片**，全屏时也不抢焦点，声音跟随「播放提示音」。只有主任务成功结束才加数。链接要点开才会访问。
- **只想亮灯**，把「只亮灯」设为「始终」，所有弹窗和汇总都会关闭。独占全屏游戏可能遮住悬浮球。
- **只想收到完成提醒**，在看板「通知」中将对应对话设为「仅任务完成」。提问和授权仍在 Codex 中处理。
- **设置快捷键**时，在看板按 `Alt + K`，选中对话并绑定按键。详见[使用手册](docs/GUIDE.md)和[版本记录](docs/RELEASE.md)。

### 从源码运行

使用 Python 3.11 或更高版本，运行时只需标准库。在仓库根目录打开 PowerShell。自检会核对本机登录和窗口资源，不向会话发消息。

```powershell
python -X utf8 -B app.py --check
if ($LASTEXITCODE -eq 0) { python -X utf8 -B app.py }
```

### 数据与限制

- 监控只读本机记录，不调用模型。手动发送会交给 Codex 队列，执行时可能消耗额度。「已入队」只表示请求被接收。任务空闲或结果不明时，先检查原会话。程序不会自动续发、重试或批准请求。
- 看板按需监听 `127.0.0.1` 的随机端口，启动地址含访问凭据。请勿分享地址或转发端口。账号和工作区配置保存在 `%LOCALAPPDATA%\CodexSessionHub\profiles`，同一 Windows 用户可读取。
- 提醒依赖本机记录、已读标记和实验性接口。Codex 更新可能导致延迟或漏报，普通文本中的问句不会触发提问卡片。重要状态以原会话为准。

### 跨设备协作提案

**尚未实现，欢迎接手。** 首个原型可以只用模拟数据，在另一台设备展示会话别名、状态和完成数。默认不传正文、截图、路径、真实会话 ID 或凭据。

1. 从 [事件解析](notices.py) 和 [计数测试](tests/test_notices.py) 开始。导入旧记录后计数为 0。收到十条进度和一个子任务的完成事件后仍为 0。同一主任务的成功事件重复上报两次也只计 1。
2. 接入真实数据前先评审配对、共享范围、可撤销授权和端到端加密。断线显示离线，重连不重复计数，撤销或换账号后清空远端视图。
3. 远程回复另行设计。由主机复核会话和上下文，目标变化时拒绝提交。不要直接暴露看板或 `Engine.snapshot()`。

欢迎提交模拟复现、兼容性修复和文档改进。见[贡献指南](CONTRIBUTING.md)和[安全反馈](SECURITY.md)。

### 许可证

Codex SessionHub 采用 [MIT 许可证](LICENSE)。Windows 压缩包内的 `LICENSE` 包含完整条款。随附的第三方组件各自适用其原有许可，详见 `THIRD-PARTY-NOTICES.txt`。

---

## English

By default, the orb glows silently in full screen. Back on the desktop, you get [one recap](docs/recap-en.png) if a request still needs a response or a finished task is still unseen. Click the recap to find the relevant sessions.

### Quick start

1. Install the Microsoft Store version of Codex on Windows. Sign in with a ChatGPT account and start a local session. SessionHub needs the desktop app package. The Codex CLI alone is insufficient.
2. On [Releases](https://github.com/LyraADHLS/Codex-SessionHub/releases), look for a Windows x64 ZIP marked **Pre-release**. Extract it and run `CodexSessionHub.exe`. This preview is unsigned. If the package is unavailable, [run from source](#run-from-source).
3. Click the orb → **Dashboard** → **Manage sessions**. Select up to 30 sessions. Closing the dashboard leaves the orb running.
4. Click a session for the latest reply. Select **Prompt & progress** to expand the turn. Paste a screenshot with `Ctrl + V`, send with `Enter`, or add a line break with `Shift + Enter`. While an IME is composing text, Enter does not send the draft. Blue links open web pages or local files. Only open links you trust.

**Check quota**　Open the orb to see the remaining percentage and local reset time below the session list. When Codex reports two limits, they appear side by side. SessionHub checks with the local Codex app about every two minutes while the list is open. Checking quota does not run a model.

**Reading longer replies**　Use the diagonal arrows to enlarge the panel and press Esc to restore it. Right-click the orb to change the font or text size (14–20). Jump to the top or end of a long reply. Reopening the same reply during this run restores your reading position.

**×** folds the panel back into the orb. To quit, right-click the orb → **Quit SessionHub** → **Quit**. Quitting clears unsent drafts and counters for this run. Your preferences and Codex conversations stay on disk.

### Switch languages

Right-click the orb and select **System**, **简体中文** or **English**. On the dashboard, choose **Settings → Language**. Changes are saved immediately. You can switch from the orb even when signed out of Codex or when alerts are off.

**System** uses Simplified Chinese for a Chinese Windows display language and English otherwise. Your selection stays on this computer for your Windows user across Codex accounts. Session titles, messages, drafts, images, alerts and counters stay intact.

### Reading the orb

| Signal | What it means |
| --- | --- |
| Green dot | A task is running. Progress alerts are off by default. Right-click the orb to enable them. |
| Blue number | Successful main tasks from this run that you haven't viewed in Codex or the orb. Each counts once. Progress updates and subtasks don't count. |
| Amber | A question or permission request is open. The desktop card stays until you respond, the request ends, or you dismiss it. After **×**, an amber dot remains. Click the amber label in the list to return to Codex. |
| Rose | A task failed or was interrupted. A silent card appears for about three seconds on the desktop. The counter stays unchanged. |

If three tasks finish, read one in Codex and open another result in the orb. After sync, the badge shows **1** and the dashboard still shows **3** completions. Dismissing a card leaves the count unchanged. SessionHub never writes read receipts to Codex or counts messages from before launch.

- **Preview a question.** Right-click the orb and enable **Message previews**. The [card](docs/question-en.png) shows the start of the question when available. Permission requests show only their type.
- **Check elapsed time.** Open the [session list](docs/elapsed-en.png) to see how long each task has run or how long a question or permission request has been waiting.

- **Choose which replies can interrupt full screen.** Right-click the orb to enable **Link alerts** for web and file links or **Persistent stage replies** for standalone answers in Persistent mode. Both start off. Routine updates such as “Checking files” have their own **Progress alerts** switch.
- **One card per reply.** The card leaves focus on your game and follows **Play sound**. Only a successful main task adds to the badge. Links open only when you click them.
- **Keep it quiet.** Set **Light only** to **Always** to silence all popups and skip recaps. Exclusive full-screen games may hide the orb.
- For **completion alerts only**, choose the completion-only option for that session under **Notifications**. You handle questions and approvals in Codex.
- To set a **session shortcut**, press `Alt + K` on the dashboard. See the [illustrated guide](docs/GUIDE.md) and [version history](docs/RELEASE.md) in Chinese.

### Run from source

Use Python 3.11 or later. The application only needs the standard library. Open PowerShell in the repository root. The check verifies the local sign-in and UI resources without sending a message.

```powershell
python -X utf8 -B app.py --check
if ($LASTEXITCODE -eq 0) { python -X utf8 -B app.py }
```

### Data and limitations

- Monitoring reads local records without calling a model. A manual reply goes to the Codex queue and may use your quota when executed. **Queued** confirms receipt only. Check the original session if it's idle or the result is unclear. SessionHub never sends follow-ups, retries a submission, or grants approval on its own.
- The dashboard starts on demand on a random `127.0.0.1` port. Its URL contains an access token. Keep the URL private and avoid port forwarding. Account and workspace preferences live in `%LOCALAPPDATA%\CodexSessionHub\profiles` and are readable by the same Windows user.
- Alerts depend on local records, read receipts, and experimental interfaces. Codex updates can delay or break detection. Ordinary questions in prose don't trigger a card. Check the original session for important decisions.

### Cross-device proposal

**Not implemented. Contributions welcome.** Start with a read-only mock showing aliases, status, and completion counts. Omit messages, screenshots, paths, real session IDs, and credentials by default.

1. Start with [event parsing](notices.py) and [counter tests](tests/test_notices.py). Old events, ten progress updates, and one subtask should leave the count at zero. Two copies of one successful main task event should count once.
2. Review pairing, sharing scope, revocation, and end-to-end encryption before using live data. Show disconnections, deduplicate on reconnect, and clear the remote view after revocation or account changes.
3. Treat remote replies as a separate feature. The host must recheck the session and context, and reject changed targets. Keep the dashboard and `Engine.snapshot()` private.

For reproducible examples, fixes, or documentation, see [Contributing](CONTRIBUTING.md). Report sensitive problems privately using [Security](SECURITY.md). Both guides are in Chinese.

### License

Codex SessionHub is available under the [MIT License](LICENSE). The Windows ZIP includes the full text in `LICENSE`. Bundled third-party components retain their own licenses, listed in `THIRD-PARTY-NOTICES.txt`.
