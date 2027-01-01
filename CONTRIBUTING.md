# 参与 Codex SessionHub

[项目首页](README.md) · [使用手册](docs/GUIDE.md) · [安全反馈](SECURITY.md)

这个项目服务于同时跟进多个本机 Codex 会话的人。启动时先显示悬浮球，每个成功结束的主任务只计一次，发送时机由用户决定。

## 从哪里开始

想做[跨设备协作](README.md#跨设备协作提案)的贡献者，可以先读 [`tests/test_notices.py`](tests/test_notices.py) 中的 `test_only_the_root_task_can_finish_persistent_work`。它展示了主任务和子任务如何区分。先做一个消费合成事件的只读示例，能够演示重连、去重和清零即可。涉及联网、数据保存或远程操作的改动，建议先写明需要哪些数据、谁能读取以及怎样撤销授权。

| 想修改的部分 | 源码入口 | 先看这些测试 |
| --- | --- | --- |
| 完成计数与进度提醒 | [notices.py](notices.py) 的 `Cursor.parse`、`Inbox.observe` 和 [engine.py](engine.py) 的 `check_signals` | [事件去重](tests/test_notices.py)、[主流程](tests/test_engine.py) |
| 蓝色链接与阶段答复 | [references.py](references.py) 识别可点击链接，[notices.py](notices.py) 区分公开答复、提问和进度 | [提醒分类](tests/test_reply_alerts.py)、[全屏与排队](tests/test_recap.py)、[已读同步](tests/test_receipts.py) |
| 提问、异常与全屏提醒 | [activity.py](activity.py) 识别请求，[displaymode.py](displaymode.py) 判断前台窗口范围 | [提醒去重](tests/test_activity.py)、[全屏识别](tests/test_displaymode.py) |
| 原窗口已读同步 | [receipts.py](receipts.py) 读取本机标记，[notices.py](notices.py) 的 `Inbox.reconcile` 撤回对应提醒 | [已读边界与多会话](tests/test_receipts.py) |
| 悬浮球与对话框 | [switcher.py](switcher.py)、[floatwindow.py](floatwindow.py)、[floatpaint.py](floatpaint.py)、[popups.py](popups.py) | [布局](tests/test_switcher.py)、[窗口](tests/test_floatwindow.py)、[全屏汇总](tests/test_recap.py) |
| 消息排版与链接 | [typography.py](typography.py)、[nativereader.py](nativereader.py)、[references.py](references.py)、[web/reader.js](web/reader.js) | [排版](tests/test_typography.py)、[点击](tests/test_nativereader.py)、[目标校验](tests/test_references.py) |
| 对话归属与读取 | [account.py](account.py)、[threads.py](threads.py)、[history.py](history.py)、[rounds.py](rounds.py) | [身份核验](tests/test_account.py)、[轮次读取](tests/test_threads.py) |
| 本机看板、图片与快捷键 | [app.py](app.py)、[web/](web/)、[pictures.py](pictures.py)、[keymap.py](keymap.py) | [本机服务](tests/test_http.py)、[图片](tests/test_pictures.py)、[快捷键](tests/test_shortcuts.js)、[语言](tests/test_language.js) |
| 回复入队 | [engine.py](engine.py) 的 `quick_send`、`transaction` 和 `deliver` | [模拟队列与账号切换](tests/test_engine.py) |

## 界面翻译 / Interface text

中文界面文案用作源键，英文对照集中在 [web/en.json](web/en.json)。本地窗口通过 [localization.py](localization.py) 读取同一份词表，看板通过 [web/i18n.js](web/i18n.js) 使用它。新增文案时保留具名占位符，仅翻译程序提供的界面标签。不要将对话、草稿、文件名、网址或令牌作为翻译键。设置值和程序内部状态保持稳定。

The Chinese interface labels are source keys. Add their English text to [web/en.json](web/en.json) and keep named placeholders intact. Translate only app-owned labels. Leave message text, user-provided names, links and protocol values untouched. Verify both language choices with sample data, including narrow windows and a draft with an attachment.

## 本地验证

在 Windows 上打开仓库根目录。运行程序只依赖 Python 标准库。前端测试还需要能运行 `node --test` 的 Node.js。1.24.0 本地验证环境为 Windows 11、Python 3.13.5、Node.js 24.21.0、Codex CLI 0.180.0-alpha.5.1。

先跑不依赖真实账号的测试。使用合成消息、临时目录和模拟队列，部分用例会创建隐藏的 Windows 控件或使用本机回环端口。

```powershell
python -X utf8 -B -m unittest discover -s tests
node --test tests/test_board.js tests/test_input.js tests/test_shortcuts.js tests/test_language.js
```

只改提醒逻辑时，可先运行单个测试文件。

```powershell
python -X utf8 -B -m unittest discover -s tests -p test_notices.py
```

需要检查桌面集成时，在安装并登录 Windows 商店版 Codex 的机器上运行以下命令。自检会读取当前登录状态，使用临时配置，不发送消息。

```powershell
python -X utf8 -B app.py --check
```

| 现象 | 先检查 |
| --- | --- |
| 找不到 Codex | 确认已安装 Windows 版 Codex 应用包，并在桌面客户端中登录 |
| 列表里没有对话 | 核对当前账号和工作区，在本机创建普通对话，再到「管理对话」接入 |
| 看板提示连接失效 | 从当前悬浮球重新打开看板，旧地址只对上次启动有效 |
| 已入队但任务没有开始 | 查看 Codex 原会话的排队和运行状态，先确认是否需要手动恢复 |

## 自行构建 Windows EXE

以下步骤仅用于本地构建。Python 虚拟环境和打包工具无需提交到仓库。建议在干净的 PowerShell 环境中构建。请核对 `build/CodexSessionHub/Analysis-00.toc`，确认所用 DLL 和 Python 扩展来自预期的运行环境，避免打包其他软件添加到 `PATH` 的同名文件。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-build.txt
.\.venv\Scripts\python.exe -m PyInstaller --noconfirm --noupx --onefile --windowed --name CodexSessionHub --icon sessionhub.ico --version-file version.txt --add-data "web;web" --add-data "art;art" --add-data "sessionhub.ico;." app.py
```

输出文件为 `dist\CodexSessionHub.exe`。分发 Windows 压缩包时，附上仓库根目录的 [MIT 许可证](LICENSE) 和对应构建的第三方组件声明。详见[发布清单](docs/RELEASE.md)。

## 提交改动

1. 一次解决一个问题。说明复现步骤、预期与实际结果，附上相关的系统及客户端版本。
2. 修改计数、输入、队列或账号逻辑时，请加一条能复现旧行为的测试。不得对真实对话自动发送测试消息。
3. 改界面时可附模拟数据截图。涉及窗口缩放或输入法时，注明测试的缩放比例和按键行为。
4. 说明运行过的测试和未验证的场景。不要附本机配置、真实路径、会话日志、控制台地址或可执行文件。

涉及越权、数据泄露、意外执行或未经授权的发送，请按[安全说明](SECURITY.md)私下反馈。
