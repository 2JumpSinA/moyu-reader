# moyu-reader — 工程约定

摸鱼阅读器：Windows 桌面小说阅读器（Python 3.13 + tkinter/ttkbootstrap）。
核心特性：普通模式 / 阅读模式（色键透明、仅文字悬浮、悬停显隐）、全局热键、本地记忆。

## 快速开始

```bash
# 依赖安装（venv 在仓库内）
python -m venv .venv
.venv/Scripts/python -m pip install -r pyproject.toml   # 或按 pyproject 依赖手动装
# 运行
.venv/Scripts/python main.py
# 或双击 启动摸鱼阅读器.bat
```

## 快捷键

| 键 | 作用 |
|---|---|
| `Shift+Ctrl+Z` | 窗口内切换阅读模式 |
| `Shift+Ctrl+X` | 立即退出（保存进度后退出） |
| `Esc` | 老板键（普通模式隐藏窗口 / 阅读模式全透明） |
| `Ctrl+L` | 打开目录，双击章节跳转（TXT） |
| 右键 / `F2` | 设置菜单（字体、字号、行距、文字颜色、透明度、模式） |
| 滚轮 | 由 Win32 低级鼠标钩子接管：指针在窗口内即滚阅读器（背景窗口收不到），阅读模式滚到章底自动续章 |

## 记忆

- 设置与进度写到 `%APPDATA%\moyu-reader\settings.json`
- 保存时机：翻章/续章、切模式、外观变更、滚动停稳 1.5s、退出（X / Alt+F4 / Shift+W）、20s 周期兜底
- 启动自动恢复上次书目、章节与滚动位置；坏文件静默降级

## 单实例

- 用命名互斥量 + 命名事件实现：再次启动不会开新窗口，而是把已运行实例唤到前台后自行退出。
- 因此不会有第二个进程抢 `Ctrl+Alt+M` 全局热键。

## 约定

- 单文件应用（`main.py`），不引入额外运行时依赖
- 无痕优先：不写日志、不弹错误框、异常静默；排障用 `MOYU_DEBUG=1` 看 stderr
- 全局热键必须"注册与消息泵同线程"，否则 `WM_HOTKEY` 收不到
- 透明窗口的背景点击会穿透，悬停显隐用光标位置轮询而非 `<Enter>/<Leave>`
- 阅读模式有**三种**隐身态，语义不同别混用：
  - 悬停隐身（`_hover_visible=False`）：鼠标移出，alpha 0.02，划回即显形
  - 老板键隐身（`_boss_hidden=True`）：Esc 触发，alpha 0，不响应悬停
  - 闲置隐身（`_idle_hidden=True`）：`_idle_tick` 每秒检查，到期 alpha 0，不响应悬停
  后两者都是深度隐身，只能 Esc / Ctrl+Shift+V 唤回。新增任何「检查是否隐身」的判断，
  必须同时覆盖 `_boss_hidden` 和 `_idle_hidden`，否则闲置隐身会被悬停逻辑误显形。
- 闲置隐身是两级判定：连续滚动累计 ≥ `IDLE_SCROLL_GATE_SEC` 才算「阅读中」，
  之后 `IDLE_HIDE_MINUTES` 分钟没滚动才隐身；从未达门槛则从进入阅读模式起算。

## Agent skills

### Issue tracker

GitHub issues live in `2JumpSinA/moyu-reader`（上游 fork）。See `docs/agents/issue-tracker.md`.

### Domain docs

Single-context layout: `GLOSSARY.md` + `docs/adr/` at repo root. See `docs/agents/domain.md`.
