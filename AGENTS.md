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
- **任何实例化 `ReaderApp` 的测试脚本，必须先把 `APPDATA` 指到临时目录**
  （`os.environ["APPDATA"] = tempfile.mkdtemp()`，且要在构造 `ReaderApp` 之前）。
  否则测试实例的定时保存和 `_force_exit()` 会把测试状态写进真实 `settings.json`，冲掉用户的阅读进度。

## 单实例

- 用命名互斥量 + 命名事件实现：再次启动不会开新窗口，而是把已运行实例唤到前台后自行退出。
- 因此不会有第二个进程抢 `Ctrl+Shift+V` 全局唤回热键。
- 用户可能把 exe 改成任意名字运行（实例：`kou1rest2.exe`，与发布的 exe 哈希一致）。
  找运行中的实例不要按进程名，用本地的 `_close_running_reader.py`（未入库）：按窗口标题「会议记录」+ 窗口类
  `TkTopLevel` 枚举（隐身时也枚举得到），发 `WM_CLOSE` 让它保存进度后退出。
  「启动源码调试.bat」→ `_dev_launch.py`（同样是本地脚本）会先调它关掉旧实例，再跑源码版。
  测试源码版之前必须先关掉旧实例，否则新实例会判「已有实例」直接退出，看起来像新版没生效。
  注意 `.venv\Scripts\python.exe` 只是启动器，真正的解释器是它的子进程，PID 对不上。
- **bat 文件必须保持纯 ASCII + CRLF**，中文提示一律放进 Python（`_dev_launch.py`）。
  cmd 按控制台代码页解析批处理：UTF-8 中文 + `chcp 65001` 在某些环境下会断错行，
  把半截提示当命令执行（实测踩过）。改完 bat 要用 `cmd /c` 真跑一遍
  （设 `MOYU_DEV_DRYRUN=1` 可只演练不启动阅读器）。
- 「窗口消失」不等于「进程退出」：单实例互斥量到进程退出才释放。
  关闭旧实例后必须等进程真正退出、互斥量释放，再启动新实例，否则新实例会判「已有实例」自行退出。

## 网页抓取与验证码

- `WebFetcher.session()` 是全进程共用的 `requests.Session`。有的网站验证通过后靠 Cookie 认人，
  裸 `requests.get` 每次都是匿名身份：永远过不了验证，即使过了抓下一章也会丢。
- 正文不足 200 字、且页面里有「带图片的验证码表单」时走验证码流程：
  `_find_captcha_form` → `_pass_captcha`（取图 → 用户输入 → 按浏览器格式提交）。
  正文够长就不弹框，避免被侧栏的登录验证码误伤；带密码框的表单一律跳过。
- 验证码必须由用户手动输入，不做自动识别或绕过。
- 所有网络请求都在抓取线程里，`CaptchaDialog` 只负责显示图片和收集输入；
  线程间用 `ReaderApp._ask_captcha` 衔接（`root.after` 切主线程 + `Event` 阻塞等用户作答）。
- 在非 mainloop 的测试里从子线程调 `root.after` 会抛 `RuntimeError: main thread is not in main loop`：
  弹窗类测试必须跑在真实 `mainloop()` 里，用 `after` 驱动步骤。
- 浏览器导出的 HAR 常是脱敏版（Cookie 头被抹掉），不能据此断定网站不依赖 Cookie，
  要实测响应的 `Set-Cookie`。
- 「内容正在载入，请刷新几次」这类过渡页：`_is_loading`（只对没有正文的页面判定）→ `_get_readable`
  自动刷新，最多 `LOADING_RETRIES` 次、每次间隔 `LOADING_WAIT_SEC`；验证码提交后遇到过渡页则把表单
  原样重新提交（浏览器里点「刷新」就是 `location.reload`），被拒就改用普通请求兜底；仍不行抛 `LOADING_GIVEUP`。
- 请求头按类型区分（`HEADERS` + `_NAV` / `_SUBMIT` / `_IMG`），尽量与浏览器一致。
  实测现象：同一次验证，浏览器 POST 直接拿到正文，阅读器拿到过渡页，**原因未确认**。
- 诊断：设 `MOYU_DEBUG_HTTP=<文件>` 后会话换成 `_HttpLogSession`，每个请求 / 响应追加写成一行 JSON
  （不含 Cookie 的值）。本地的「诊断验证码.bat」就是设好这个变量再跑 `_dev_launch.py`；平时不创建、不写文件。
- `MOYU_DEV_DRYRUN=1`：启动器只验证链路，不关实例、不启动阅读器（零副作用），用来自测 bat。
- 两个未确认的点（等诊断数据）：验证通过后是整个会话放行还是每章都要验证；过渡页为什么出现。

## 过渡页的真实形态（诊断日志确认）

诊断日志（2026-12-08，书仔中文）确认：那个 555 字节的「内容正在载入……请刷新几次即可」**不是**普通的
加载提示，而是一个 **JS 载入器**——正文不在 HTML 里，浏览器靠页面里的
`<script src="/nnxswnn/xxx.js?随机数">` 把正文载入：

```html
<div>内容正在载入……如果超过5秒没显示，请刷新几次即可</div>
<div onClick="location.reload();">刷新</div>
<script>var c2="1dd3fab46de1f80e";</script>
<script type="text/javascript" src="/nnxswnn/2318567360.js?9171259"></script>
```

- 所以「照站点说的刷新几次」对阅读器**没用**（刷新多少次都是同一个空壳）；「请刷新几次」是给浏览器用户看的。
- 处理：`_find_loader_script` 找出这个脚本（跳过 jquery / head.js 等通用库）→ `_follow_loader_script`
  取回并用 `_extract_from_loader_js` 抠出正文（**不执行 JS**，只认字符串字面量 + 常见转义：
  反斜杠转义、`\uXXXX`、`%uXXXX`、`%XX`、HTML 实体）；认不出就退回「刷新」，仍不行抛 `LOADING_GIVEUP`。
- 注意 Python 的 `urllib.parse.unquote` **不认 `%uXXXX`**（实测解完原样不变），要用 `_percent_decode` 自己解。
- 诊断日志还确认：验证码是被接受的（POST 响应清空了验证码 Cookie、下发两个「已验证」Cookie），
  服务器几乎每次请求都下发一个**新名字**的会话 Cookie。

### 载入器的第二种形态：Ajax + MD5 握手（实见，书仔中文）

诊断日志里 `2318567360.js`（6191 字节）里**没有正文**，而是一个 MD5 + Ajax 协议：

```js
Ajax.open("GET", ajax(c2), false);          // ajax() = "/8fa64cf70ef8d455/" + md5(c2) + "2318567360/"
Ajax.send(null);
// 响应 split(",")[0] == "ok" → window.location.reload(true)
```

c2 在过渡页 HTML 里：`<script>var c2="1dd3fab46de1f80e";</script>`。所以完整流程是：
**取过渡页 → 取脚本 → md5(c2) 拼地址请求一次 → 得到 ok → 重新请求页面才给正文**。
这就是「刷新多少次都只有空壳」的原因——少了这次握手。

- 实现：`_pass_ajax_gate`（解析 `_C2` / `_GATE_TEMPLATE`，md5 后用 `_SCRIPT` 头带 Referer 请求）。
- **每次刷新后的过渡页 c2 都是新的**，所以允许每次页面加载都重新握手；
  次数由 `LOADING_RETRIES` 兜底，不会死循环。
- 用旧日志里的 c2 实测握手地址返回 404——c2 与 Cookie 会话绑定，**必须用当次会话的 c2**，
  也就是说这一步只能由「有验证码的真实会话」验证，离线无法构造。

## 书源规则（`BookRules`，A 路线）

站点不写死在代码里：`%APPDATA%\moyu-reader\rules.json` 用声明式规则描述怎么取
标题 / 正文 / 下一章，遇到新站加一条即可（右键「书源规则 → 打开规则文件编辑 / 重新加载规则」）。
思路来自 legado「阅读」的书源，字段是简化版。

规则字段：`name` 规则名；`match` 域名片段列表（`re:` 前缀按正则）；`mode`
（`html` CSS 选择器 / `regex` 正则 / `api` JSON 接口）；`url` 可选地址模板，
支持 `{book}` `{chapter}`；`url_regex` 从输入网址抓这两个值（命名分组）；
`headers` 额外请求头；`charset` 强制编码；`remove` html 模式下要删的选择器；
`title` / `content` / `next` 按模式填 CSS 选择器、`{"regex":..., "group":N}` 或 JSON 路径。

关键约定：
- `WebFetcher.fetch` **先试规则**，规则抛异常就静默退回普通流程——**坏规则绝不能连累抓取**。
- 规则文件坏了（非法 JSON / 坏条目）一律跳过，不抛异常。
- `api` 模式的正文常常是 HTML 片段，取到后按纯文本处理即可。
- **B 路线兜底**：`WebFetcher._flare_page` 调 FlareSolverr（独立进程里的真浏览器），
  地址由环境变量 `MOYU_FLARESOLVERR` 或设置里的 `flaresolverr` 给（右键可设）。
  触发点是「验证码流程失败」或「仍是过渡页」，拿到 HTML 后把其 Cookie 灌进会话，
  后续章节就能直接请求。

## 浏览器取正文（`BrowserBridge`，等价手机上用 WebView 的思路）

阅读器自己不背浏览器内核，借用系统 Edge/Chrome：
- `open_visible(url)`：开可见窗口，让用户在**真实浏览器**里过验证码 / 等页面出来
- `dump_dom(url)`：`--headless=new --dump-dom` 取「JS 执行之后」的 DOM
- 两者共用 `%APPDATA%\moyu-reader\browser-profile` 专用配置目录，Cookie 会留着，
  所以验证码通常只需过一次；之后续章也能自动走浏览器
- `fetch_chapter(url)`：取一章并自动跟随「下一页」把分页拼起来（最多 8 页）

踩过的坑（务必保留）：
- **headless 默认 UA 含 `HeadlessChrome`**，很多站点直接 `ERR_CONNECTION_RESET`。
  `dump_dom` 必须显式传正常 UA（实测：加 UA 后 yjcard 从 0 字节变成 23KB）。
- `--dump-dom` 输出少于 50 字节视为失败（会带 stderr 末尾说明原因）。
- **提取正文会把「下一页/下一章」当导航删掉**，所以 `fetch_chapter` 里链接和正文
  必须**分开解析**：先用一份 soup 找链接，再用另一份 soup 提取正文。
- 页面仍是验证码页时给明确指引，不要让用户对着「内容太短」猜。
- **会话 Cookie 只在浏览器内存里，不落盘**：所以「关掉浏览器再用同一配置目录 headless 取」
  一定失败（实测踩过）。正确做法是**不关浏览器**，用 CDP 从活会话里读 DOM：
  `_WSClient`（手写的最小 WebSocket）+ `cdp_navigate` / `cdp_dom`。
- **调试端口绝不能扫**：这台机器上就有别的自动化工具占着 9223（另一个项目的 Edge），
  扫端口会连上、甚至劫持它的窗口。用 `--remote-debugging-port=0` 让浏览器自己选，
  再读专用配置目录里的 `DevToolsActivePort` 认领自己的那个。
- **章节间跳转要「点链接」而不是直接跳地址**：`Page.navigate` 打开新章节没有 Referer，
  某些站点会因此重新要求验证码（用户实测：读完一章进下一章又被要验证码）。
  `cdp_click_text("下一章")` 走站内跳转，带 Referer 与站点自己的流程。
- **浏览器已经停在目标页时不要再 navigate**：多余的重新加载同样可能触发验证。
  `fetch_chapter` 先比 `cdp_current_url()`，一致就直接读 DOM（实测 0 秒返回）。
- 遇到验证码要 `cdp_bring_to_front()` 把浏览器提到前台，并给明确提示，
  否则用户不知道要去哪里输。
- 分页拼接后每页的翻页条/书签按钮会重复出现，用 `WebFetcher.clean_text` 统一清掉
  （翻页词、界面提示语、纯数字水印行）。

## 打开本地网页文件（浏览器另存为）

有些站点只在浏览器里给正文（验证码 / 过渡页 / 会话不保持），抓取无解。
「打开 TXT」的对话框现在也接受 `.html/.htm`，且**支持多选**：把浏览器另存的
分页章节一起选中，按文件名里的数字自然序拼接成一篇来读
（`ReaderApp._open_local_pages`）。解码用 `WebFetcher.decode_bytes`
（meta charset → utf-8 → gb18030）。

## 抓取失败不能丢书源

`_on_fetch` 曾在抓取前就 `is_web_mode = True; txt_book = None`，抓取失败后保存下来的 `book` 是空的
（实测 `settings.json` 里 `book: {}`，下次启动无从恢复）。现在改成**抓成功才切**：
`_on_fetch` 不动书源，`_on_fetch_done` 的非追加分支里才切。续章分支只读 `next_url`，不需要改。

测试注意：`_on_fetch_error` 会弹**模态** `messagebox.showerror`，测试窗口 `withdraw()` 后没人点就永远卡住，
要用后台线程 `FindWindowW("#32770", "抓取失败")` + `WM_COMMAND(IDOK)` 关掉它。

## 约定

- 单文件应用（`main.py`），不引入额外运行时依赖；唯一例外是验证码图片解码用的 Pillow
  （`CaptchaDialog._load_photo` 内惰性导入；缺失时窗口仍可用，图片位置提示「换一张」）
- **可选依赖**（装了就用，没装自动退回，不报错）：
  - `curl_cffi`：会话后端，`impersonate="chrome"` 伪装 TLS/JA3 与 HTTP/2 指纹。
    很多 WAF 只看这个就能分辨「不是浏览器」，然后每次给新会话（实测某些站点
    每请求都换一个新 `ASPSESSIONID*`，验证码与握手状态全存不住）。
    `session()` 里按 `cffi_requests is not None` 选择后端，`_Session` 继承它。
  - `browser_cookie3`：右键「从浏览器导入 Cookie（解决验证码）」，读本机浏览器
    已保存的 Cookie（Chrome/Edge/Firefox/Brave/Opera 依次尝试），导入后直接抓取。
    不搬浏览器内核，只用它已经通过验证的会话。
  - 两者都用 `try: import ... except: None` 兜住，缺失时行为与之前一致。
- **编码推断统一走 `_charset_of`**：curl_cffi 的响应**没有 `apparent_encoding`**，
  直接用会抛 `AttributeError` 把整次抓取搞挂（实测踩过）。优先级：
  HTTP 头 charset → 正文 meta charset → 库自带的 apparent_encoding/encoding；
  `gb2312`/`gbk` 一律按超集 `gb18030` 解码，避免生僻字报错。
- 测试夹具里声明的编码必须和字节一致（别让「声明 gb2312、字节是 utf-8」自相矛盾，
  否则解码测试测的是假问题）。
- `_set_cookie_list` / `_prune_session_cookies` 要同时兼容两种后端：
  requests 用 `resp.raw.headers.getlist`，curl_cffi 用 `resp.headers.get_list` 且没有 `.raw`；
  cookie 删除分别是 `jar.clear(domain, path, name)` 与 `cookies.delete(name, domain=, path=)`。
- 跨线程更新界面用 `ReaderApp._ui_call`：从工作线程调 `root.after` 在事件循环没跑时
  **既不执行也不报错**，所以用 `_mainloop_running` 标记判断，没跑就直接执行。
- 无痕优先：不写日志、不弹错误框、异常静默；排障用 `MOYU_DEBUG=1` 看 stderr
- 全局热键必须"注册与消息泵同线程"，否则 `WM_HOTKEY` 收不到
- 透明窗口的背景点击会穿透，悬停显隐用光标位置轮询而非 `<Enter>/<Leave>`
- 阅读模式有**三种**隐身态，语义不同别混用：
  - 悬停隐身（`_hover_visible=False`）：鼠标移出，alpha 0.02，划回即显形
  - 老板键隐身（`_boss_hidden=True`）：Esc 触发，alpha 0，不响应悬停
  - 闲置隐身（`_idle_hidden=True`）：`_idle_tick` 每秒检查，到期 alpha 0，不响应悬停
  后两者都是深度隐身，只能 Esc / Ctrl+Shift+V 唤回。新增任何「检查是否隐身」的判断，
  必须同时覆盖 `_boss_hidden` 和 `_idle_hidden`，否则闲置隐身会被悬停逻辑误显形。
- 闲置隐身的判定：**任何一次滚动都无条件刷新闲置计时起点**（只要还在滚就不会隐身）；
  `IDLE_SCROLL_GATE_SEC` 只用来标记 `_idle_reading`，不参与隐身判定。
  曾把刷新写在「达到滚动门槛」分支里，导致断续阅读（间隔 > 1s 累计清零）永远达不到门槛，
  读得再勤也会在到期后隐身。隐身状态下滚动滚轮会直接唤回。

## Agent skills

### Issue tracker

GitHub issues live in `2JumpSinA/moyu-reader`（上游 fork）。See `docs/agents/issue-tracker.md`.

### Domain docs

Single-context layout: `GLOSSARY.md` + `docs/adr/` at repo root. See `docs/agents/domain.md`.
