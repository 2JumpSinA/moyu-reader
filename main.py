"""
小说阅读器 - 摸鱼神器（改造版）
双模式：普通模式（带标题栏/工具栏，启动默认）/ 阅读模式（背景完全透明、
仅文字悬浮、悬停显示移出隐形、置顶、不进任务栏）
窗口内快捷键：Shift+Ctrl+Z 切换阅读模式 | Shift+Ctrl+X 退出应用 | Esc 老板键隐身
唤回：Ctrl+Shift+V（全局热键）或再次双击启动器，任何隐身状态均可唤回
记忆：自动记住书目/章节/滚动位置/外观，下次启动自动恢复
"""

import ctypes
import ctypes.wintypes as wt
import json
import os
import queue
import re
import socket
import subprocess
import threading
import time
import tkinter as tk
from tkinter import colorchooser, filedialog, messagebox, simpledialog

import chardet
import requests

# 可选依赖：装了就用，没装自动退回纯 requests，不影响其它功能
try:
    from curl_cffi import requests as cffi_requests      # 可伪装 TLS/JA3 + HTTP/2 指纹
except Exception:
    cffi_requests = None
try:
    import browser_cookie3                                # 读取本机浏览器已保存的 Cookie
except Exception:
    browser_cookie3 = None
import ttkbootstrap as ttk
from ttkbootstrap.constants import (
    PRIMARY, INFO,
    LEFT, RIGHT, BOTH, X, Y, W,
    CENTER, BOTTOM,
)
from bs4 import BeautifulSoup
import base64
import hashlib
import html as html_lib
import io
from urllib.parse import urljoin, urlparse, urlencode, unquote



# ═══════════════════════════════════════════════════════
#                     网页抓取器
# ═══════════════════════════════════════════════════════
class CaptchaCancelled(Exception):
    """用户关闭了验证码框，放弃本次抓取"""


class CaptchaDialog:
    """验证码输入框。

    on_done(code)：code 为输入内容；"" = 换一张；None = 取消 / 关闭窗口。
    只负责显示图片和收集输入，所有网络请求都留在抓取线程里。
    """

    def __init__(self, master, image_bytes, message, on_done, on_close=None):
        self._on_done = on_done
        self._on_close = on_close
        self._finished = False
        self._photo = None

        win = self.win = tk.Toplevel(master)
        win.title("需要验证码")
        win.configure(bg="#FFFFFF")
        win.resizable(False, False)
        win.attributes("-topmost", True)
        # 阅读模式下主窗 alpha 很低且带色键，弹窗可能继承后几乎看不见或整窗被抠空：强制复位
        try:
            win.attributes("-alpha", 1.0)
        except tk.TclError:
            pass
        try:
            win.attributes("-transparentcolor", "")
        except tk.TclError:
            try:
                win.attributes("-transparentcolor", "#010203")
            except tk.TclError:
                pass

        tk.Label(win, text=message, bg="#FFFFFF", fg="#333333",
                 font=("Microsoft YaHei", 10)).pack(padx=20, pady=(16, 10))

        row = tk.Frame(win, bg="#FFFFFF")
        row.pack(padx=20, pady=(0, 14))
        self._img_label = tk.Label(row, bg="#F3F3F3", bd=1, relief="solid",
                                   padx=6, pady=6, fg="#999999",
                                   font=("Microsoft YaHei", 9))
        self._img_label.pack(side=LEFT)
        self._entry = tk.Entry(row, width=7, font=("Consolas", 18), justify="center",
                               bd=1, relief="solid")
        self._entry.pack(side=LEFT, padx=(14, 0), ipady=5)
        self.set_image(image_bytes)

        btns = tk.Frame(win, bg="#FFFFFF")
        btns.pack(pady=(0, 16))
        tk.Button(btns, text="确定", command=self._ok, width=8, cursor="hand2",
                  bg="#3B82F6", fg="#FFFFFF", activebackground="#2563EB",
                  activeforeground="#FFFFFF", bd=0, pady=4,
                  font=("Microsoft YaHei", 9)).pack(side=LEFT, padx=4)
        tk.Button(btns, text="换一张", command=self._refresh, width=8, cursor="hand2",
                  bg="#EEEEEE", fg="#333333", activebackground="#E0E0E0", bd=0,
                  pady=4, font=("Microsoft YaHei", 9)).pack(side=LEFT, padx=4)
        tk.Button(btns, text="取消", command=self._cancel, width=8, cursor="hand2",
                  bg="#EEEEEE", fg="#333333", activebackground="#E0E0E0", bd=0,
                  pady=4, font=("Microsoft YaHei", 9)).pack(side=LEFT, padx=4)

        win.bind("<Return>", lambda _e: self._ok())
        win.bind("<Escape>", lambda _e: self._cancel())
        win.protocol("WM_DELETE_WINDOW", self._cancel)

        # 居中屏幕（阅读模式下主窗可能很小或已隐身，不能相对主窗定位）
        win.update_idletasks()
        x = (win.winfo_screenwidth() - win.winfo_width()) // 2
        y = int(win.winfo_screenheight() * 0.35)
        win.geometry(f"+{max(x, 0)}+{max(y, 0)}")
        win.lift()
        try:
            win.grab_set()          # 局部抓取：回车 / Esc 稳定落到本窗口
            win.focus_force()
            self._entry.focus_set()
        except tk.TclError:
            pass

    def _load_photo(self, data):
        """验证码图片 → PhotoImage，并放大到约 240px 宽（原图常常只有 100px 左右，太小看不清）"""
        if not data:
            return None
        try:
            from PIL import Image, ImageTk
            im = Image.open(io.BytesIO(data))
            im.load()
            w, h = im.size
            scale = max(1, min(8, 240 // max(w, 1)))
            if scale > 1:
                im = im.resize((w * scale, h * scale), Image.NEAREST)
            return ImageTk.PhotoImage(im, master=self.win)
        except Exception:
            pass
        # 没有 PIL 时 Tk 原生只认 PNG / GIF
        try:
            return tk.PhotoImage(data=base64.b64encode(data), master=self.win)
        except tk.TclError:
            return None

    def set_image(self, data):
        self._photo = self._load_photo(data)
        if self._photo is not None:
            self._img_label.configure(image=self._photo, text="")
        else:
            self._img_label.configure(image="", text="图片加载失败\n请点「换一张」",
                                      width=18, height=3)

    def _ok(self):
        # 验证码里不会有空白：误敲的空格全部去掉，别让它白白导致验证失败
        code = "".join(self._entry.get().split())
        if code:
            self._finish(code)

    def _refresh(self):
        self._finish("")

    def _cancel(self):
        self._finish(None)

    def _finish(self, code):
        if self._finished:
            return
        self._finished = True
        try:
            self.win.grab_release()
            self.win.destroy()
        except tk.TclError:
            pass
        if self._on_close:
            self._on_close()
        self._on_done(code)


class _HtmlResponse:
    """把从脚本里取出的正文包装成 Response 的样子，走和普通页面一样的解析"""

    def __init__(self, html_text, url):
        self.content = html_text.encode("utf-8")
        self.encoding = "utf-8"
        self.apparent_encoding = "utf-8"
        self.url = url
        self.status_code = 200
        self.ok = True

    def raise_for_status(self):
        pass


class CookiePasteDialog:
    """粘贴浏览器 Cookie 的小窗。

    比读浏览器 Cookie 库可靠：不受浏览器的加密保护限制，也不需要管理员权限。
    """

    def __init__(self, master, host, on_done):
        self.host = host
        self._on_done = on_done
        self._finished = False

        win = self.win = tk.Toplevel(master)
        win.title("粘贴浏览器 Cookie")
        win.configure(bg="#FFFFFF")
        win.attributes("-topmost", True)
        try:
            win.attributes("-alpha", 1.0)
        except tk.TclError:
            pass
        try:
            win.attributes("-transparentcolor", "")
        except tk.TclError:
            pass

        tk.Label(
            win, bg="#FFFFFF", fg="#333333", justify="left", anchor="w",
            font=("Microsoft YaHei", 9),
            text=("把浏览器里这个网站的 Cookie 粘贴到下面（站点：%s）\n"
                  "取法：在能正常阅读的浏览器里按 F12 → Network（网络）→ 刷新页面\n"
                  "→ 点第一条请求 → 复制 Request Headers 里的 Cookie 那一整行。" % host),
        ).pack(padx=16, pady=(12, 8), fill="x")

        self.text = tk.Text(win, width=64, height=6, font=("Consolas", 9),
                            wrap="char", bd=1, relief="solid")
        self.text.pack(padx=16, fill="both", expand=True)

        btns = tk.Frame(win, bg="#FFFFFF")
        btns.pack(pady=12)
        tk.Button(btns, text="确定", command=self._ok, width=8, cursor="hand2",
                  bg="#3B82F6", fg="#FFFFFF", activebackground="#2563EB",
                  activeforeground="#FFFFFF", bd=0, pady=4,
                  font=("Microsoft YaHei", 9)).pack(side="left", padx=4)
        tk.Button(btns, text="取消", command=self._cancel, width=8, cursor="hand2",
                  bg="#EEEEEE", fg="#333333", activebackground="#E0E0E0", bd=0,
                  pady=4, font=("Microsoft YaHei", 9)).pack(side="left", padx=4)

        win.bind("<Escape>", lambda _e: self._cancel())
        win.protocol("WM_DELETE_WINDOW", self._cancel)
        win.update_idletasks()
        x = (win.winfo_screenwidth() - win.winfo_width()) // 2
        y = int(win.winfo_screenheight() * 0.3)
        win.geometry(f"+{max(x, 0)}+{max(y, 0)}")
        win.lift()
        try:
            win.focus_force()
            self.text.focus_set()
        except tk.TclError:
            pass

    def _ok(self):
        self._finish(self.text.get("1.0", "end"))

    def _cancel(self):
        self._finish(None)

    def _finish(self, value):
        if self._finished:
            return
        self._finished = True
        try:
            self.win.destroy()
        except tk.TclError:
            pass
        self._on_done(value)


class _PruneMixin:
    """每个响应后自动修剪重复的会话 Cookie。

    修剪必须覆盖每一个响应（页面 / 验证码图 / 脚本 / 握手 / reload），
    漏掉任何一个，旧会话 ID 就会累积，服务器取到失效的那个就会新建会话。
    """

    def request(self, method, url, **kwargs):
        resp = super().request(method, url, **kwargs)
        try:
            WebFetcher._prune_session_cookies(self, resp)
        except Exception:
            pass
        return resp


if cffi_requests is not None:
    class _Session(_PruneMixin, cffi_requests.Session):
        """用 curl_cffi 的会话：TLS/JA3 与 HTTP/2 指纹和真实 Chrome 一致。

        很多站点的 WAF 只看这个就能分辨「不是浏览器」，然后每次给一个新会话，
        导致验证码和校验状态永远存不住。
        """

        def __init__(self, **kwargs):
            kwargs.setdefault("impersonate", "chrome")
            super().__init__(**kwargs)
else:
    class _Session(_PruneMixin, requests.Session):
        """没装 curl_cffi 时的退路：普通 requests 会话"""


class _HttpLogSession(_Session):
    """诊断专用：设了环境变量 MOYU_DEBUG_HTTP=<文件> 才会创建。

    把每个请求 / 响应追加写成一行 JSON，用来事后分析验证码流程哪里不对。
    平时不创建、不写任何文件（无痕要求）。记录里不含 Cookie 的值。
    """

    def __init__(self, log_path):
        super().__init__()
        self._log_path = log_path

    def request(self, method, url, **kwargs):
        resp = super().request(method, url, **kwargs)      # 父类已修剪会话 Cookie
        try:
            self._log(method, url, resp)
        except Exception:
            pass
        return resp

    def _log(self, method, url, resp):
        sent = dict(getattr(getattr(resp, "request", None), "headers", {}) or {})
        cookie_names = sorted(
            part.split("=", 1)[0].strip()
            for part in sent.pop("Cookie", "").split(";") if "=" in part
        )
        rec = {
            "t": time.strftime("%H:%M:%S"),
            "method": method,
            "url": url,
            "status": getattr(resp, "status_code", None),
            "bytes": len(resp.content),
            "kind": ("captcha" if WebFetcher._find_captcha_form(resp, url) else
                     "loading" if WebFetcher._is_loading(resp) else
                     "content" if len(WebFetcher._peek_content(resp)) >= 200 else "other"),
            "set_cookie": WebFetcher._set_cookie_list(resp),
            "sent": sent,
            "cookie_names": cookie_names,
            "conn": (resp.headers.get("Connection", "")
                     if getattr(resp, "headers", None) is not None else ""),
            "content_type": (resp.headers.get("Content-Type", "")
                             if getattr(resp, "headers", None) is not None else ""),
            "body": WebFetcher._decode(resp)[:200000],   # 上限放大：章节页 HTML 可能很长
        }
        with open(self._log_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")


class WebFetcher:
    """抓取网页小说内容"""

    HEADERS = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/120.0.0.0 Safari/537.36"
        ),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,"
                  "image/avif,image/webp,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9",
        "Upgrade-Insecure-Requests": "1",
        "sec-ch-ua": '"Not:A-Brand";v="8", "Chromium";v="120"',
        "sec-ch-ua-mobile": "?0",
        "sec-ch-ua-platform": '"Windows"',
    }
    # 按请求类型补的头。有的站点会区别对待「不像浏览器」的请求，
    # 所以地址栏打开 / 表单提交 / 取图片三种情形各自带各自的头。
    _NAV = {           # 地址栏打开页面
        "Sec-Fetch-Dest": "document", "Sec-Fetch-Mode": "navigate",
        "Sec-Fetch-Site": "none", "Sec-Fetch-User": "?1",
    }
    _SUBMIT = {        # 用户点按钮提交表单
        "Sec-Fetch-Dest": "document", "Sec-Fetch-Mode": "navigate",
        "Sec-Fetch-Site": "same-origin", "Sec-Fetch-User": "?1",
        "Cache-Control": "max-age=0",
    }
    _IMG = {           # 页面里加载验证码图片
        "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
        "Sec-Fetch-Dest": "image", "Sec-Fetch-Mode": "no-cors",
        "Sec-Fetch-Site": "same-origin",
    }

    # 「内容正在载入，请刷新几次」这类过渡页
    _LOADING_HINT = re.compile(
        r"正在载入|正在加载|加载中|载入中|内容加载|请稍候|请稍后"
        r"|请刷新|刷新几次|重新加载|loading",
        re.IGNORECASE,
    )
    LOADING_RETRIES = 4            # 过渡页最多重试几次
    LOADING_WAIT_SEC = 1.2         # 每次重试前等多久（像人点刷新）
    LOADING_GIVEUP = "站点一直返回「内容正在载入」过渡页，请稍后重试"
    _RELOAD = {        # 等同浏览器 location.reload(true)
        "Sec-Fetch-Dest": "document", "Sec-Fetch-Mode": "navigate",
        "Sec-Fetch-Site": "same-origin", "Sec-Fetch-User": "?1",
        "Cache-Control": "max-age=0",
    }
    _SCRIPT = {        # 页面里加载脚本
        "Accept": "*/*", "Sec-Fetch-Dest": "script", "Sec-Fetch-Mode": "no-cors",
        "Sec-Fetch-Site": "same-origin",
    }
    # 明显是通用库 / 统计脚本的，不会是载入正文的那一个
    _LIB_JS = re.compile(
        r"jquery|bootstrap|layui|layer\.js|vue|react|angular|common|global|base\.js"
        r"|util|head\.js|analytics|gtag|hm\.baidu|cnzz|baidu|push\.js|advert|/ads?\b"
        r"|count|share|clipboard|swiper|slider|/nav|menu|foot|polyfill|rem\.js",
        re.IGNORECASE,
    )
    # Ajax 握手：脚本里的 var c2="..."，以及 "/前缀/" + temp + "/后缀/" 的地址模板
    _C2 = re.compile(r"""var\s+c2\s*=\s*["']([^"']*)["']""")
    _GATE_TEMPLATE = re.compile(r"""(["'])([^"']*)\1\s*\+\s*temp\s*\+\s*(["'])([^"']*)\3""")
    _JS_STR = re.compile(r"""(["'])((?:\\.|(?!\1)[^\\\n])*)\1""", re.S)
    _CJK = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\u3040-\u30ff]")

    # 验证码图片的线索（src / id / name / alt 任一命中）
    _CAPTCHA_HINT = re.compile(
        r"getcode|captcha|verify|vcode|checkcode|seccode|imgcode|yanzheng"
        r"|validate|vaildate|verification|/code\.(?:asp|php|jsp|aspx)",
        re.IGNORECASE,
    )
    # 验证码输入框的线索
    _CODE_FIELD = re.compile(r"yzm|code|captcha|verify|vail|check|yanzheng|valid",
                             re.IGNORECASE)
    # 明确不是验证码的输入框
    _NOT_CODE = re.compile(
        r"user|pass|pwd|acct|email|mail|phone|mobile|tel|search|keyword"
        r"|^q$|^wd$|url|name$",
        re.IGNORECASE,
    )
    _MAX_CAPTCHA_TRIES = 8

    _session = None

    @classmethod
    def session(cls):
        """全进程共用一个会话。

        验证通过后网站靠 Cookie 认人（如实测的 ASPSESSIONID + 验证码 Cookie），
        用裸 requests.get 每次都是新的匿名身份：永远过不了验证码，
        即使过了，抓下一章时也会丢。
        """
        if cls._session is None:
            log_path = os.environ.get("MOYU_DEBUG_HTTP")
            cls._session = _HttpLogSession(log_path) if log_path else _Session()
            cls._session.headers.update(cls.HEADERS)
            if cffi_requests is None:
                # 有的站点背后是多台服务器、靠连接粘滞来保持会话：
                # 限制成一条连接，避免握手和随后的 reload 落到不同后端
                adapter = requests.adapters.HTTPAdapter(pool_connections=1, pool_maxsize=1,
                                                        max_retries=0)
                cls._session.mount("https://", adapter)
                cls._session.mount("http://", adapter)
        return cls._session

    @classmethod
    def fetch(cls, url: str, ask_captcha=None) -> dict:
        """抓取章节。ask_captcha(image_bytes, message) -> 验证码 / "" 换一张 / None 取消"""
        # 有书源规则就优先按规则取：很多站点用规则能直接绕开验证码与过渡页
        rule = BookRules.match(url)
        if rule is not None:
            try:
                return BookRules.fetch(url, rule, ask_captcha)
            except Exception:
                pass                     # 规则失效绝不连累抓取，退回普通流程

        sess = cls.session()
        resp = sess.get(url, timeout=15, headers=cls._NAV)
        resp.raise_for_status()
        cls._prune_session_cookies(sess, resp)

        if ask_captcha is not None:
            try:
                resp = cls._get_readable(sess, url, resp, ask_captcha)
            except Exception:
                flare = cls._flare_page(url)
                if flare is None:
                    raise
                resp = flare

        # 仍然是过渡页 → 最后一次尝试交给 FlareSolverr（真浏览器在别的进程里跑）
        if cls._is_loading(resp):
            flare = cls._flare_page(url)
            if flare is not None:
                resp = flare

        return cls._parse(resp, url)

    _flare_url_setting = ""

    @classmethod
    def flare_url(cls):
        """FlareSolverr 服务地址：优先环境变量，其次设置里配的"""
        return (os.environ.get("MOYU_FLARESOLVERR") or cls._flare_url_setting or "").strip()

    @classmethod
    def _flare_page(cls, url):
        """通过 FlareSolverr 取页面，返回伪响应；没配服务或失败返回 None。

        FlareSolverr 是独立进程（Docker / 单文件），内部用真浏览器处理挑战，
        把 HTML 和 Cookie 交给调用方——阅读器自己不背浏览器内核。
        """
        base = cls.flare_url()
        if not base:
            return None
        try:
            r = requests.post(base.rstrip("/") + "/v1",
                              json={"cmd": "request.get", "url": url,
                                    "maxTimeout": 90000},
                              timeout=120)
            data = r.json()
        except Exception:
            return None
        if str(data.get("status", "")).lower() != "ok":
            return None
        sol = data.get("solution") or {}
        html = sol.get("response") or ""
        if len(html) < 100:
            return None
        # 把拿到的 Cookie 灌进会话，后续章节就不用再走浏览器了
        try:
            sess = cls.session()
            host = urlparse(url).netloc
            for c in sol.get("cookies") or []:
                if c.get("name"):
                    sess.cookies.set(c["name"], c.get("value") or "",
                                     domain=c.get("domain") or host,
                                     path=c.get("path") or "/")
        except Exception:
            pass
        return _HtmlResponse(html, url)

    @classmethod
    def _parse(cls, resp, url):
        soup = BeautifulSoup(cls._decode(resp), "lxml")
        title = cls._extract_title(soup)
        content = cls._extract_content(soup)
        next_url = cls._find_next_link(soup)
        if next_url:
            next_url = urljoin(url, next_url)
        return {"title": title, "content": content, "next_url": next_url}

    @classmethod
    def _get_readable(cls, sess, url, resp, ask_captcha):
        """拿到可读的正文页；中途该验证就验证，该握手就握手，该刷新就刷新"""
        retries = 0
        while True:
            if len(cls._peek_content(resp)) >= 200:
                return resp
            if cls._find_captcha_form(resp, url):
                resp = cls._pass_captcha(sess, url, ask_captcha, page=resp)
                continue                  # 重新判定：有正文 / 过渡页 / 其它
            if not cls._is_loading(resp):
                return resp
            # 这种过渡页的正文不在 HTML 里，而是由页面里的一个脚本载入：
            # 先跟着它取，取不到再按站点说的刷新
            src = cls._find_loader_script(resp, url)
            if src:
                # 每次都允许握手：刷新后的过渡页带的是新的 c2，
                # 浏览器 reload 后也是拿新 c2 重新算一遍。次数由 LOADING_RETRIES 兜底。
                followed = cls._follow_loader_script(sess, url, src, resp)
                if followed is not None:
                    return followed
            if retries >= cls.LOADING_RETRIES:
                raise RuntimeError(cls.LOADING_GIVEUP)
            retries += 1
            time.sleep(cls.LOADING_WAIT_SEC)       # 像人点一次「刷新」
            resp = sess.get(url, timeout=15, headers=cls._NAV)
            resp.raise_for_status()
            cls._prune_session_cookies(sess, resp)

    @classmethod
    def _is_loading(cls, resp) -> bool:
        """是不是「内容正在载入，请刷新几次」这类过渡页（只对没有正文的页面判定）"""
        if len(cls._peek_content(resp)) >= 200:
            return False
        text = BeautifulSoup(cls._decode(resp), "lxml").get_text(" ", strip=True)
        return len(text) < 400 and bool(cls._LOADING_HINT.search(text))

    @classmethod
    def _find_loader_script(cls, resp, base_url):
        """过渡页里负责载入正文的脚本地址；不像就返回 None"""
        if len(cls._peek_content(resp)) >= 200:
            return None
        soup = BeautifulSoup(cls._decode(resp), "lxml")
        text = soup.get_text(" ", strip=True)
        if len(text) > 400 or not cls._LOADING_HINT.search(text):
            return None
        host = urlparse(base_url).netloc
        for tag in soup.find_all("script", src=True):
            src = urljoin(base_url, tag["src"].strip())
            parts = urlparse(src)
            if parts.netloc == host and not cls._LIB_JS.search(parts.path):
                return src
        return None

    @classmethod
    def _follow_loader_script(cls, sess, page_url, src, page_resp=None, allow_gate=True):
        """跟着载入正文的脚本取正文。两种形态都支持：

        - 脚本里直接写着正文 → 抠字符串（_extract_from_loader_js）
        - 脚本是个 Ajax 握手 → 走完握手，再重新请求页面（_pass_ajax_gate）
        都取不到返回 None（脚本原文会留在诊断日志里）。
        """
        js_resp = sess.get(src, headers={**cls._SCRIPT, "Referer": page_url}, timeout=15)
        js_resp.raise_for_status()
        js = cls._decode(js_resp)

        html_text = cls._extract_from_loader_js(js)
        if html_text is not None:
            return _HtmlResponse(html_text, page_url)

        if allow_gate and page_resp is not None and cls._pass_ajax_gate(sess, page_url, page_resp, js):
            # 立刻按浏览器 reload 的方式重取，中间不插入等待：
            # 服务器把「已校验」记在会话里，拖久了会话/连接可能已经换到别的后端
            resp = sess.get(page_url, timeout=15,
                            headers={**cls._RELOAD, "Referer": page_url})
            resp.raise_for_status()
            cls._prune_session_cookies(sess, resp)
            # 只有真拿到正文才算成功：拿回来还是过渡页要交回上层继续重试，
            # 不能把它当正文返回（否则界面会显示「内容正在载入」当成一章内容）
            if len(cls._peek_content(resp)) >= 200 or not cls._is_loading(resp):
                return resp
        return None

    @staticmethod
    def _set_cookie_list(resp):
        """取响应的 Set-Cookie 列表，兼容 requests / curl_cffi 两种后端"""
        for getter in (
            lambda: resp.raw.headers.getlist("Set-Cookie"),
            lambda: resp.headers.get_list("set-cookie"),
            lambda: resp.headers.getlist("Set-Cookie"),
        ):
            try:
                got = getter()
            except Exception:
                continue
            if got:
                return got
        return []

    # ── Cookie 解析与应用（粘贴浏览器 Cookie 用）──
    @staticmethod
    def parse_cookie_header(text: str):
        """把浏览器里复制的 Cookie 解析成 [(name, value)]。

        支持三种常见形态：`a=1; b=2`、带 `Cookie:` 前缀的一行、
        以及从开发者工具整段复制的请求头（自动挑出 Cookie 那一行）。
        """
        if not text:
            return []
        text = text.strip()
        m = re.search(r"(?im)^[\s]*cookie\s*:\s*(.+)$", text)
        if m:
            text = m.group(1)
        text = text.strip().strip('"').strip("'")
        if text.lower().startswith("cookie:"):
            text = text.split(":", 1)[1]
        pairs = []
        for part in text.split(";"):
            part = part.strip()
            if not part or "=" not in part:
                continue
            name, value = part.split("=", 1)
            name, value = name.strip(), value.strip()
            if name:
                pairs.append((name, value))
        return pairs

    @classmethod
    def apply_cookies(cls, pairs, host: str) -> int:
        """把 (name, value) 列表写进会话，返回写入条数"""
        sess = cls.session()
        n = 0
        for name, value in pairs:
            try:
                sess.cookies.set(name, value, domain=host, path="/")
                n += 1
            except Exception:
                pass
        return n

    # ── 从本机浏览器导入 Cookie ──
    @staticmethod
    def import_browser_cookies(host: str):
        """把本机浏览器里该域名已保存的 Cookie 导入会话。

        适合「浏览器里已经通过验证」的情形：不搬浏览器内核，只读它的 Cookie 库。
        返回 (数量, 浏览器名)；读不到则抛异常。
        """
        if browser_cookie3 is None:
            raise RuntimeError("未安装 browser_cookie3")
        if not host:
            raise RuntimeError("还没有网址，无法确定要导入哪个站点的 Cookie")
        sess = WebFetcher.session()
        tried = []
        # Cookie 可能按 www.xxx.com / .xxx.com / xxx.com 三种写法存，挨个试
        base = host[4:] if host.startswith("www.") else host
        domains = [host, "." + base, base]
        for label, attr in (("Chrome", "chrome"), ("Edge", "edge"), ("Firefox", "firefox"),
                            ("Brave", "brave"), ("Opera", "opera")):
            fn = getattr(browser_cookie3, attr, None)
            if fn is None:
                continue
            items = []
            err_text = ""
            for dom in domains:
                try:
                    items = list(fn(domain_name=dom))
                except Exception as err:
                    err_text = str(err)[:60]
                    items = []
                    continue
                if items:
                    break
            if not items:
                tried.append("%s：%s" % (label, err_text or "没有该站的 Cookie"))
                continue
            n = 0
            for c in items:
                try:
                    sess.cookies.set(c.name, c.value,
                                     domain=c.domain or host,
                                     path=c.path or "/")
                    n += 1
                except Exception:
                    pass
            if n:
                return n, label
            tried.append("%s 导入失败" % label)
        raise RuntimeError("；".join(tried[:3]) or "没有找到可用的浏览器 Cookie")

    @staticmethod
    def _prune_session_cookies(sess, resp):
        """只保留最新下发的 ASPSESSIONID*，删掉其余同名族的旧 Cookie。

        这类站点背后常有多台后端，每个后端用自己的会话实例名（ASPSESSIONIDXXXXXXXX）。
        请求里同时带多个旧会话 ID 时，服务器可能取到已失效的那个而新建会话，
        于是每次请求都是新会话，验证码校验和握手标记都存不住。
        """
        set_cookie = []
        for getter in (
            lambda: resp.raw.headers.getlist("Set-Cookie"),          # urllib3
            lambda: resp.headers.get_list("set-cookie"),             # curl_cffi
            lambda: resp.headers.getlist("Set-Cookie"),              # urllib3 HTTPHeaderDict
        ):
            try:
                got = getter()
            except Exception:
                continue
            if got:
                set_cookie = got
                break
        if not set_cookie:
            return
        newest = None
        for c in set_cookie:
            name = c.split("=", 1)[0].strip()
            if name.upper().startswith("ASPSESSIONID") and "=" in c:
                newest = name
        if not newest:
            return
        try:
            store = sess.cookies
            # curl_cffi 的 Cookies 迭代出的是名字，真正的 Cookie 对象在 .jar 里
            holder = getattr(store, "jar", store)
            for c in list(holder):
                name = getattr(c, "name", c)
                if not str(name).upper().startswith("ASPSESSIONID") or name == newest:
                    continue
                try:
                    store.delete(name, domain=c.domain, path=c.path)     # curl_cffi
                except Exception:
                    try:
                        store.clear(c.domain, c.path, name)              # requests
                    except Exception:
                        pass
        except Exception:
            pass

    @classmethod
    def _pass_ajax_gate(cls, sess, page_url, page_resp, js):
        """走完 Ajax 握手：算 MD5 → 请求握手地址 → 响应以 ok 开头就算通过。

        这类站点的过渡页正文既不在 HTML 也不在脚本里，而是要求先访问一个由
        md5(c2) 拼出来的地址，服务器记下「这次会话已完成校验」，再重新请求页面才给正文。
        脚本里的写法（实见）：
            Ajax.open("GET", ajax(c2), false);   // ajax() 返回 "/前缀/" + md5 + "/后缀/"
            响应 split(",")[0] == "ok" → location.reload(true)
        """
        try:
            page_html = cls._decode(page_resp)
        except Exception:
            page_html = ""
        m = cls._C2.search(page_html) or cls._C2.search(js)
        t = cls._GATE_TEMPLATE.search(js)
        if not m or not t:
            return False
        c2 = m.group(1)
        try:
            # c2 是十六进制 ASCII，charCodeAt 与 latin-1 字节一致
            digest = hashlib.md5(c2.encode("latin-1", "ignore")).hexdigest()
        except Exception:
            return False
        target = urljoin(page_url, t.group(2) + digest + t.group(4))
        try:
            r = sess.get(target, headers={**cls._SCRIPT, "Referer": page_url}, timeout=15)
        except requests.RequestException:
            return False
        if r.status_code != 200:
            return False
        text = cls._decode(r).strip().lstrip("\ufeff")
        return text[:2].lower() == "ok"

    @classmethod
    def _extract_from_loader_js(cls, js):
        """从载入正文的脚本里把正文 HTML 抠出来。

        不执行脚本：只认字符串字面量和常见转义（反斜杠转义、%uXXXX、%XX、HTML 实体）。
        认不出来返回 None，不猜。
        """
        parts = [cls._js_unescape(m.group(2)) for m in cls._JS_STR.finditer(js)]
        parts = [p for p in parts if len(p) >= 80]
        if not parts:
            return None
        text = "\n".join(parts)
        text = cls._percent_decode(text)
        text = html_lib.unescape(text)
        visible = BeautifulSoup(text, "lxml").get_text(" ", strip=True)
        if len(visible) < 200 or cls._cjk_count(visible) < len(visible) * 0.3:
            return None
        return text

    @staticmethod
    def _percent_decode(text):
        """解码 %uXXXX（JS unescape 的格式）和 %XX。

        Python 的 urllib.parse.unquote 不认 %uXXXX（实测解完原样不变），所以自己解；
        解出非法码点时原样保留。
        """
        def repl(m):
            code = m.group(1) or m.group(2)
            try:
                return chr(int(code, 16))
            except (ValueError, OverflowError):
                return m.group(0)

        return re.sub(r"%u([0-9A-Fa-f]{4})|%([0-9A-Fa-f]{2})", repl, text)

    @staticmethod
    def _js_unescape(literal):
        """还原 JS 字符串字面量里的转义（\\n \\r \\t \\xNN \\uNNNN \\u{NNNN} 等）"""
        simple = {"n": "\n", "r": "\r", "t": "\t", "b": "\b", "f": "\f", "v": "\v", "0": "\0"}

        def repl(m):
            e = m.group(1)          # 反斜杠后面的那一段
            c = e[0]
            if c == "x":
                try:
                    return chr(int(e[1:], 16))
                except ValueError:
                    return e
            if c == "u":
                try:
                    return chr(int(e[1:].strip("{}"), 16))
                except ValueError:
                    return e
            return simple.get(c, c)

        return re.sub(r"\\(x[0-9a-fA-F]{2}|u\{?[0-9a-fA-F]{1,6}\}?|[\s\S])", repl, literal)

        def repl(m):
            e = m.group(1)
            c = e[1]
            try:
                if c == "x":
                    return chr(int(e[2:], 16))
                if c == "u":
                    return chr(int(e[2:].strip("{}"), 16))
            except ValueError:
                return e
            return simple.get(c, c)

        return re.sub(r"\\(x[0-9a-fA-F]{2}|u\{?[0-9a-fA-F]{1,6}\}?|\r\n|[\s\S])", repl, literal)

    @staticmethod
    def _cjk_count(text):
        return len(WebFetcher._CJK.findall(text))

    # ── 验证码相关 ──
    @staticmethod
    def _charset_of(resp):
        """推断响应编码，兼容 requests 与 curl_cffi（后者没有 apparent_encoding）"""
        # 1) HTTP 头里的 charset。gb2312/gbk 一律按超集 gb18030 解，免得生僻字报错
        try:
            ctype = resp.headers.get("Content-Type", "") or ""
        except Exception:
            ctype = ""
        m = re.search(r"charset\s*=\s*[\"']?([\w\-]+)", ctype, re.I)
        if m:
            name = m.group(1).strip().lower()
            return "gb18030" if name in ("gb2312", "gbk", "gb_2312-80") else name
        # 2) 正文开头的 meta charset
        raw = getattr(resp, "content", b"") or b""
        m = re.search(rb"charset\s*=\s*[\"']?([\w\-]+)", raw[:2048], re.I)
        if m:
            name = m.group(1).decode("ascii", "ignore").lower()
            if name:
                return "gb18030" if name in ("gb2312", "gbk") else name
        # 3) 库自己的推断（只有 requests 有 apparent_encoding）
        for attr in ("apparent_encoding", "encoding"):
            try:
                value = getattr(resp, attr, None)
            except Exception:
                value = None
            if value:
                return value
        return None

    @staticmethod
    def decode_bytes(raw: bytes) -> str:
        """解码一段网页字节：按 meta charset → utf-8 → gb18030 依次尝试"""
        names = []
        m = re.search(rb"charset\s*=\s*[\"']?([\w\-]+)", (raw or b"")[:2048], re.I)
        if m:
            n = m.group(1).decode("ascii", "ignore").lower()
            if n:
                names.append("gb18030" if n in ("gb2312", "gbk") else n)
        names += ["utf-8", "gb18030"]
        for name in names:
            try:
                return raw.decode(name)
            except (UnicodeDecodeError, LookupError):
                continue
        return raw.decode("utf-8", "replace")

    @classmethod
    def _decode(cls, resp) -> str:
        raw = getattr(resp, "content", b"") or b""
        for name in (cls._charset_of(resp), "utf-8", "gb18030"):
            if not name:
                continue
            try:
                return raw.decode(name)
            except (UnicodeDecodeError, LookupError, TypeError):
                continue
        try:
            guess = (chardet.detect(raw) or {}).get("encoding")
            if guess:
                return raw.decode(guess, "replace")
        except Exception:
            pass
        return raw.decode("utf-8", "replace")

    @classmethod
    def _peek_content(cls, resp) -> str:
        """只读预估正文长度（_extract_content 会裁剪 soup，所以每次新解析）"""
        return cls._extract_content(BeautifulSoup(cls._decode(resp), "lxml"))

    @classmethod
    def _pass_captcha(cls, sess, url: str, ask_captcha, page=None):
        """走完验证码流程，返回已通过验证的响应。

        每一轮都照浏览器的做法来：取页面 → 取图 → 提交；
        答错或点「换一张」就重新取页面（有的网站每次加载会换令牌）。
        page：调用方已经取到的验证码页，省一次重复请求。
        """
        message = "该网站需要输入验证码才能阅读"
        for _ in range(cls._MAX_CAPTCHA_TRIES):
            if page is None:
                page = sess.get(url, timeout=15)
                page.raise_for_status()
            form = cls._find_captcha_form(page, url)
            if form is None:
                return page            # 已不再是验证码页

            img_url = form["img_url"]
            try:
                img = sess.get(img_url, headers={**cls._IMG, "Referer": url}, timeout=15)
                cls._prune_session_cookies(sess, img)
                data = img.content if img.ok else b""
            except requests.RequestException:
                data = b""

            code = ask_captcha(data, message)
            if code is None:
                raise CaptchaCancelled("已取消验证码")
            if not code:                # 换一张
                page = None
                continue

            page = cls._submit(sess, url, form, code)
            page.raise_for_status()
            cls._prune_session_cookies(sess, page)
            if len(cls._peek_content(page)) >= 200:
                return page
            if cls._find_captcha_form(page, url) is None:
                return page            # 验证码页已经没有了：有正文、过渡页或别的，交给 _get_readable 判定
            page = None
            message = "验证码不对，已换了一张，请重新输入"
        raise RuntimeError("验证码连续错误，请重新抓取")

    @classmethod
    def _submit(cls, sess, url: str, form, code: str):
        fields = list(form["fields"]) + [(form["code_name"], code)]
        try:
            body = urlencode(fields, encoding=form["charset"])
        except (LookupError, UnicodeEncodeError):
            body = urlencode(fields, encoding="utf-8")
        parts = urlparse(url)
        headers = dict(cls._SUBMIT)
        headers.update({"Referer": url, "Origin": f"{parts.scheme}://{parts.netloc}"})
        if form["method"] == "post":
            headers["Content-Type"] = "application/x-www-form-urlencoded"
            return sess.post(form["action"], data=body, headers=headers, timeout=15)
        joiner = "&" if "?" in form["action"] else "?"
        return sess.get(form["action"] + joiner + body, headers=headers, timeout=15)

    @classmethod
    def _find_captcha_form(cls, resp, base_url: str):
        """在页面里找「带图片验证码的表单」，找不到返回 None"""
        soup = BeautifulSoup(cls._decode(resp), "lxml")
        for form in soup.find_all("form"):
            img = None
            for im in form.find_all("img"):
                blob = " ".join(str(im.get(k) or "") for k in
                                ("src", "id", "name", "alt", "title", "class", "onclick"))
                if im.get("src") and cls._CAPTCHA_HINT.search(blob):
                    img = im
                    break
            if img is None:
                continue

            inputs = form.find_all("input")
            # 带密码框的是登录 / 注册表单，不是阅读验证，不去碰它
            if form.find("input", attrs={"type": re.compile("password", re.I)}):
                continue

            def text_inputs():
                for inp in inputs:
                    if (inp.get("type") or "text").lower() in ("text", "number", "tel"):
                        yield inp

            def label_of(inp):
                return inp.get("name") or inp.get("id") or ""

            # 优先级：名字像验证码 → maxlength 很短 → 其余不像账号/搜索框的
            code_input = next((i for i in text_inputs()
                               if cls._CODE_FIELD.search(label_of(i))), None)
            if code_input is None:
                code_input = next((i for i in text_inputs()
                                   if str(i.get("maxlength") or "").isdigit()
                                   and int(i["maxlength"]) <= 6), None)
            if code_input is None:
                code_input = next((i for i in text_inputs()
                                   if not cls._NOT_CODE.search(label_of(i))), None)
            code_name = code_input.get("name") if code_input is not None else None
            if not code_name:
                continue

            # 照浏览器提交时的样子收集其它字段（隐藏令牌、提交按钮等）
            fields = []
            for inp in inputs:
                name = inp.get("name")
                if not name or inp is code_input:
                    continue
                itype = (inp.get("type") or "text").lower()
                value = inp.get("value") or ""
                if itype in ("hidden", "submit", "image", "button"):
                    fields.append((name, value))
                elif itype in ("checkbox", "radio"):
                    if inp.has_attr("checked"):
                        fields.append((name, value))
                elif itype == "password":
                    continue
                elif value:
                    fields.append((name, value))
            for sel in form.find_all("select"):
                if sel.get("name"):
                    opt = sel.find("option", value=True) or sel.find("option")
                    if opt is not None:
                        fields.append((sel["name"], opt.get("value") or opt.get_text(strip=True)))
            for ta in form.find_all("textarea"):
                if ta.get("name"):
                    fields.append((ta["name"], ta.get_text()))

            charset = (form.get("accept-charset") or "").split(",")[0].strip() \
                or cls._charset_of(resp) or "utf-8"
            try:
                "验证".encode(charset)
            except (LookupError, UnicodeEncodeError):
                charset = "utf-8"

            return {
                "action": urljoin(base_url, (form.get("action") or "").strip()),
                "method": (form.get("method") or "get").strip().lower(),
                "fields": fields,
                "code_name": code_name,
                "img_url": urljoin(base_url, img["src"].strip()),
                "charset": charset,
            }
        return None

    @staticmethod
    def _extract_title(soup: BeautifulSoup) -> str:
        for tag in ("h1", "h2", "h3"):
            el = soup.find(tag)
            if el:
                return el.get_text(strip=True)
        t = soup.find("title")
        return t.get_text(strip=True) if t else "未知标题"

    @classmethod
    def _strip_link_lines(cls, el):
        """清掉导航：整块几乎全是链接的（导航条/面包屑），以及整行只是一个链接的。"""
        punct = set("|｜·»«>-—–/\\:：,，.。、~～ \t\r\n")
        # 先整块清：文字不长、且链接文字占八成以上的块，基本就是导航
        for tag in list(el.find_all(["div", "p", "ul", "ol", "dl", "td", "span", "section", "li"])):
            if tag.parent is None:
                continue
            txt = tag.get_text(strip=True)
            if not txt or len(txt) > 200:
                continue
            link_len = sum(len(a.get_text(strip=True)) for a in tag.find_all("a"))
            if link_len and link_len / len(txt) >= 0.8:
                tag.decompose()
        # 再按行清：链接文字几乎等于父元素全部文字（剩下的只有分隔符）
        for a in list(el.find_all("a")):
            if a.parent is None:
                continue
            text = a.get_text(strip=True)
            if not text:
                continue
            rest = a.parent.get_text(strip=True).replace(text, "", 1).strip()
            if len(rest) <= 2 or all(ch in punct for ch in rest):
                a.decompose()

    @classmethod
    def _block_score(cls, el):
        """给一个块元素打分：中文越多越好，链接占比越高越差，段落越多越好"""
        txt = el.get_text("\n", strip=True)
        n = len(txt)
        if n < 80 or n > 200000:
            return -1.0, ""
        cjk = len(cls._CJK.findall(txt))
        link_len = sum(len(a.get_text(strip=True)) for a in el.find_all("a"))
        link_ratio = min(link_len / max(n, 1), 1.0)
        paras = sum(1 for line in txt.split("\n") if len(line) >= 15)
        return cjk * (1.0 - link_ratio) + paras * 10, txt

    @classmethod
    def _extract_content(cls, soup):
        for tag in soup(["script", "style", "nav", "header", "footer", "aside", "form"]):
            tag.decompose()
        cls._strip_link_lines(soup)

        ids = [
            "content", "chaptercontent", "booktxt", "book_text",
            "htmlContent", "chapter-content", "articlecontent",
            "TextContent", "text_content", "nr_title", "nr1",
        ]
        classes = [
            "content", "chapter_content", "book_text", "readcontent",
            "read-content", "article-content", "novelcontent",
            "txtnav", "contentbox", "RBGBookDetailcontent",
        ]

        cands = []
        for cid in ids:
            el = soup.find(id=cid)
            # 有的站把 id="content" 挂在 <body> 上，那是整页（含导航），不能当正文
            if el is not None and el.name not in ("body", "html"):
                cands.append(el)
        for name in classes:
            for el in soup.find_all(class_=name):
                if el.name not in ("body", "html"):
                    cands.append(el)
        cands.extend(soup.find_all(["div", "article", "section", "main", "td"])[:400])

        scored = []
        seen = set()
        for el in cands:
            key = id(el)
            if key in seen:
                continue
            seen.add(key)
            score, txt = cls._block_score(el)
            if score > 0:
                scored.append((score, len(txt), txt, el))

        best = ""
        if scored:
            top_score = max(s[0] for s in scored)
            top_len = max(s[1] for s in scored)
            pool = [s for s in scored if s[1] >= top_len * 0.9 and s[0] >= top_score * 0.9]
            if not pool:
                pool = [max(scored, key=lambda s: s[0])]
            pool.sort(key=lambda s: s[1])
            chosen = pool[0]

            # 再往更深层收敛：外层容器常把面包屑/导航一起框进来。
            # 只要内层元素保留了大半正文，就换用它（重复几轮直到不能再深）
            for _ in range(6):
                cur_score, cur_len, cur_txt, cur_el = chosen
                deeper = None
                for cand in scored:
                    if cand is chosen:
                        continue
                    el = cand[3]
                    if el is cur_el:
                        continue
                    try:
                        inside = (el is not cur_el and cur_el in el.parents)
                    except Exception:
                        inside = False
                    if inside and cand[1] >= cur_len * 0.8:
                        if deeper is None or cand[1] < deeper[1]:
                            deeper = cand
                if deeper is None:
                    break
                chosen = deeper
            best = chosen[2]

        if len(best) < 200:
            p_text = "\n".join(
                p.get_text(strip=True)
                for p in soup.find_all("p")
                if len(p.get_text(strip=True)) > 10
            )
            if len(p_text) > len(best):
                best = p_text

        if len(best) < 100:
            body = soup.find("body")
            if body is not None:
                best = body.get_text("\n", strip=True)

        best = "\n".join(line.strip() for line in best.split("\n") if line.strip())
        return best or "未能提取到正文内容，请检查 URL 是否正确。"

    # 这些是阅读界面的按钮/提示，不是正文（分页拼接后尤其会重复出现）
    _UI_LINE = re.compile(
        r"^(上一页|下一页|上一章|下一章|加入书签|推荐本书|加入书架|我的书架|章节列表|目录"
        r"|返回书页|返回目录|←|→|<|>|\d{1,3}|\|)$"
    )
    # 纯数字+标点的行（站点水印 / 反爬标记，如「41251953。。」）
    _JUNK_LINE = re.compile(r"^[\d\s。，、,.·\-—_]+$")
    _UI_HINT = re.compile(
        r"本章未完|请点击下一页|点击下一页继续|请记住本站|手机用户请浏览|最新网址"
        r"|章节错误|求月票|求收藏|加入书签|推荐本书|随时随地都可以畅阅|期待精彩继续"
        r"|下次我更新您才方便继续阅读|方便继续阅读|您也可以用手机版|手机版[:：]"
    )

    @classmethod
    def clean_text(cls, text: str) -> str:
        """清掉正文里的界面残留（翻页条、书签/书架按钮、连载提示等）"""
        out = []
        for line in str(text or "").split("\n"):
            line = line.strip()
            if not line:
                continue
            if cls._UI_LINE.match(line) or cls._JUNK_LINE.match(line):
                continue
            if cls._UI_HINT.search(line):
                continue
            out.append(line)
        return "\n".join(out)

    @staticmethod
    def _find_next_link(soup: BeautifulSoup) -> str | None:
        patterns = [
            re.compile(r"下一[页章节篇]"),
            re.compile(r"next\s*(page|chapter)", re.IGNORECASE),
        ]
        for a in soup.find_all("a", href=True):
            text = a.get_text(strip=True)
            for pat in patterns:
                if pat.search(text):
                    return a["href"]
        for a in soup.find_all("a", href=True, id=re.compile(r"next", re.IGNORECASE)):
            return a["href"]
        return None


# ═══════════════════════════════════════════════════════
#                    TXT 分章管理
# ═══════════════════════════════════════════════════════
class TxtBook:
    """管理 TXT 文件的加载和分章/分页"""

    def __init__(self, filepath: str, chars_per_page: int = 3000):
        self.filepath = filepath
        self.chars_per_page = chars_per_page
        self.chapters: list[tuple[str, str]] = []
        self.current_index = 0
        self._load()

    def _load(self):
        with open(self.filepath, "rb") as f:
            raw = f.read()
        enc = chardet.detect(raw).get("encoding", "utf-8") or "utf-8"
        text = raw.decode(enc, errors="replace")

        pattern = re.compile(
            r"^[ \t]*(第[零一二三四五六七八九十百千万\d]+[章节回卷集部篇].*)",
            re.MULTILINE,
        )
        splits = list(pattern.finditer(text))

        if len(splits) >= 2:
            for i, m in enumerate(splits):
                title = m.group(1).strip()
                start = m.end()
                end = splits[i + 1].start() if i + 1 < len(splits) else len(text)
                content = text[start:end].strip()
                if content:
                    self.chapters.append((title, content))
        else:
            for i in range(0, len(text), self.chars_per_page):
                page = i // self.chars_per_page + 1
                self.chapters.append((f"第 {page} 页", text[i : i + self.chars_per_page]))

    @property
    def total(self) -> int:
        return len(self.chapters)

    def current(self) -> tuple[str, str]:
        if 0 <= self.current_index < self.total:
            return self.chapters[self.current_index]
        return ("", "")

    def has_next(self) -> bool:
        return self.current_index < self.total - 1

    def has_prev(self) -> bool:
        return self.current_index > 0

    def go_next(self):
        if self.has_next():
            self.current_index += 1

    def go_prev(self):
        if self.has_prev():
            self.current_index -= 1

    def go_to(self, idx: int):
        if 0 <= idx < self.total:
            self.current_index = idx


# ═══════════════════════════════════════════════════════
#                     阅读器主窗口
# ═══════════════════════════════════════════════════════
class BookRules:
    """书源规则引擎。

    思路来自 legado「阅读」的书源：不把站点写死在代码里，用声明式规则描述
    「怎么取标题 / 正文 / 下一章」。遇到新站点只需在 rules.json 里加一条。

    规则字段：
      name      规则名（仅显示）
      match     域名片段列表，命中即用；以 "re:" 开头则按正则匹配
      mode      html（默认，CSS 选择器）/ regex（正则）/ api（JSON 接口）
      url       可选：实际请求地址模板，可用 {book}/{chapter} 占位
      url_regex 可选：从输入网址里抓 book / chapter（命名分组）
      headers   可选：额外请求头
      charset   可选：强制编码
      remove    html 模式：要删掉的 CSS 选择器列表
      title/content/next
                html：CSS 选择器；regex：{"regex": "...", "group": 1}；
                api：JSON 路径（如 data.content），content 可以是 HTML 片段
    """

    DEFAULT = {
        "_help": (
            "书源规则：遇到新站点，复制下面这条改 match / content 即可。"
            "match 是域名片段（也支持 re: 开头的正则）；"
            "mode=html 时 title/content/next 填 CSS 选择器；"
            "mode=api 时填 JSON 路径（如 data.content），url 用 {book}/{chapter} 占位。"
        ),
        "rules": [
            {
                "name": "示例（把 domain 改成目标站的域名）",
                "match": ["example.com"],
                "mode": "html",
                "remove": ["header", "footer", ".nav", ".footer", ".menu"],
                "title": "h1",
                "content": "#content",
                "next": "a.next",
            }
        ],
    }

    @staticmethod
    def path():
        d = os.environ.get("APPDATA") or os.path.expanduser("~")
        return os.path.join(d, "moyu-reader", "rules.json")

    @classmethod
    def ensure_file(cls):
        """规则文件不存在时写一份带示例的模板，返回路径"""
        p = cls.path()
        if not os.path.exists(p):
            try:
                os.makedirs(os.path.dirname(p), exist_ok=True)
                with open(p, "w", encoding="utf-8") as f:
                    json.dump(cls.DEFAULT, f, ensure_ascii=False, indent=2)
            except Exception:
                pass
        return p

    @classmethod
    def load(cls):
        """读规则；坏文件/坏条目一律跳过，绝不让抓取崩掉"""
        try:
            with open(cls.ensure_file(), encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            return []
        rules = data.get("rules") if isinstance(data, dict) else data
        out = []
        for r in rules or []:
            if isinstance(r, dict) and r.get("match"):
                out.append(r)
        return out

    @classmethod
    def match(cls, url):
        """按域名匹配规则；先匹配到的优先，具体域名建议写在前面"""
        try:
            host = urlparse(url).netloc.lower()
        except Exception:
            return None
        if not host:
            return None
        for rule in cls.load():
            for pat in rule.get("match") or []:
                pat = str(pat).strip()
                if not pat:
                    continue
                if pat.lower().startswith("re:"):
                    try:
                        if re.search(pat[3:], host, re.I):
                            return rule
                    except re.error:
                        continue
                elif pat.lower() in host:
                    return rule
        return None

    # ── 取值工具 ──
    @staticmethod
    def _json_path(data, path):
        """按 a.b.0.c 取值；取不到返回 None"""
        if not path:
            return None
        cur = data
        for part in str(path).split("."):
            if part == "":
                continue
            if isinstance(cur, list):
                try:
                    cur = cur[int(part)]
                    continue
                except (ValueError, IndexError):
                    return None
            if not isinstance(cur, dict):
                return None
            cur = cur.get(part)
            if cur is None:
                return None
        return cur

    @staticmethod
    def _apply_regex(text, spec):
        """{"regex": "...", "group": 1} 形式取值"""
        if not isinstance(spec, dict) or not spec.get("regex"):
            return None
        try:
            m = re.search(spec["regex"], text, re.S)
        except re.error:
            return None
        if not m:
            return None
        g = spec.get("group", 1)
        try:
            return m.group(g)
        except Exception:
            return None

    @staticmethod
    def _text_of(soup, selector):
        try:
            el = soup.select_one(selector)
        except Exception:
            return None
        return el.get_text("\n", strip=True) if el is not None else None

    @classmethod
    def _expand(cls, template, url, rule):
        """把 url 模板里的 {book}/{chapter} 用 url_regex 抓到的值填上"""
        out = str(template)
        m = re.search(r"\{(book|chapter)\}", out)
        if not m:
            return out
        values = {}
        pat = rule.get("url_regex")
        if pat:
            try:
                hit = re.search(pat, url)
            except re.error:
                hit = None
            if hit:
                values = {k: v for k, v in hit.groupdict().items() if v}
        if not values:
            # 兜底：从网址里挑出数字段，长的当 book、短的当 chapter
            nums = re.findall(r"\d+", url)
            if len(nums) >= 2:
                values = {"book": nums[0], "chapter": nums[-1]}
        for k, v in values.items():
            out = out.replace("{%s}" % k, v)
        return out

    # ── 主流程 ──
    @classmethod
    def fetch(cls, url, rule, ask_captcha=None):
        """按规则抓一章，返回 {title, content, next_url}；失败抛异常由上层决定兜底"""
        import requests as _rq
        sess = getattr(cls, "_session", None)
        if sess is None:
            sess = cls._session = _rq.Session()
            sess.headers.update({"User-Agent": WebFetcher.HEADERS["User-Agent"]})
        headers = dict(WebFetcher.HEADERS)
        headers.update({str(k): str(v) for k, v in (rule.get("headers") or {}).items()})

        target = cls._expand(rule.get("url") or url, url, rule)
        resp = sess.get(target, headers=headers, timeout=15)
        resp.raise_for_status()
        if rule.get("charset"):
            try:
                text = resp.content.decode(rule["charset"], "replace")
            except (LookupError, AttributeError):
                text = resp.text
        else:
            text = WebFetcher._decode(resp)

        mode = (rule.get("mode") or "html").lower()
        title = content = next_url = None

        if mode == "api":
            data = json.loads(text)
            title = cls._json_path(data, rule.get("title")) or "未知标题"
            content = cls._json_path(data, rule.get("content"))
            nxt = cls._json_path(data, rule.get("next"))
            if nxt:
                next_url = urljoin(target, str(nxt))
        elif mode == "regex":
            title = cls._apply_regex(text, rule.get("title")) or "未知标题"
            content = cls._apply_regex(text, rule.get("content"))
            nxt = cls._apply_regex(text, rule.get("next"))
            if nxt:
                next_url = urljoin(target, nxt.strip())
        else:
            soup = BeautifulSoup(text, "lxml")
            for sel in rule.get("remove") or []:
                try:
                    for el in soup.select(sel):
                        el.decompose()
                except Exception:
                    continue
            spec_title = rule.get("title")
            if isinstance(spec_title, dict):
                title = cls._apply_regex(text, spec_title)
            elif spec_title:
                title = cls._text_of(soup, spec_title)
            spec_content = rule.get("content")
            if isinstance(spec_content, dict):
                content = cls._apply_regex(text, spec_content)
            elif spec_content:
                content = cls._text_of(soup, spec_content)
            spec_next = rule.get("next")
            if isinstance(spec_next, dict):
                nxt = cls._apply_regex(text, spec_next)
                if nxt:
                    next_url = urljoin(target, nxt.strip())
            elif spec_next:
                try:
                    el = soup.select_one(spec_next)
                except Exception:
                    el = None
                if el is not None and el.get("href"):
                    next_url = urljoin(target, el["href"].strip())
            if next_url is None and rule.get("next_text"):
                # 按链接文字找（「下一章」常和「上一章」在同一个选择器下，只能靠文字区分）
                want = str(rule["next_text"])
                for a in soup.find_all("a", href=True):
                    if want in a.get_text(strip=True):
                        next_url = urljoin(target, a["href"].strip())
                        break
            title = title or WebFetcher._extract_title(soup)
            if not content:
                content = WebFetcher._extract_content(soup)

        content = WebFetcher.clean_text(content)
        if len(content) < 30:
            raise RuntimeError("书源规则「%s」没取到正文" % (rule.get("name") or "未命名"))
        return {"title": (title or "未知标题").strip(), "content": content,
                "next_url": next_url, "via_rule": rule.get("name") or "未命名"}


class _WSClient:
    """极简 WebSocket 客户端（只够和浏览器 DevTools 说话）。

    不引入依赖：握手 + 文本帧收发 + ping/pong 就够用。
    """

    def __init__(self, ws_url, timeout=10):
        m = re.match(r"wss?://([^/:]+):(\d+)(/.*)?$", ws_url)
        if not m:
            raise RuntimeError("看不懂的 WebSocket 地址: %s" % ws_url)
        self.host, self.port, path = m.group(1), int(m.group(2)), m.group(3) or "/"
        self.sock = socket.create_connection((self.host, self.port), timeout=timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        handshake = (
            "GET %s HTTP/1.1\r\nHost: %s:%d\r\nUpgrade: websocket\r\n"
            "Connection: Upgrade\r\nSec-WebSocket-Key: %s\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n" % (path, self.host, self.port, key)
        )
        self.sock.sendall(handshake.encode())
        resp = self.sock.recv(4096)
        if b"101" not in resp.split(b"\r\n")[0]:
            raise RuntimeError("WebSocket 握手失败")
        self._buf = b""

    # ── 底层帧 ──
    def _send_frame(self, payload: bytes, opcode=0x1):
        header = bytearray([0x80 | opcode])
        mask = os.urandom(4)
        n = len(payload)
        if n < 126:
            header.append(0x80 | n)
        elif n < 65536:
            header.append(0x80 | 126)
            header += n.to_bytes(2, "big")
        else:
            header.append(0x80 | 127)
            header += n.to_bytes(8, "big")
        header += mask
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.sock.sendall(bytes(header) + masked)

    def _read_exact(self, n):
        while len(self._buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise RuntimeError("WebSocket 连接已断开")
            self._buf += chunk
        out, self._buf = self._buf[:n], self._buf[n:]
        return out

    def _recv_message(self):
        while True:
            b1, b2 = self._read_exact(2)
            opcode = b1 & 0x0F
            masked = b2 & 0x80
            length = b2 & 0x7F
            if length == 126:
                length = int.from_bytes(self._read_exact(2), "big")
            elif length == 127:
                length = int.from_bytes(self._read_exact(8), "big")
            mask = self._read_exact(4) if masked else None
            data = self._read_exact(length)
            if mask:
                data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
            if opcode == 0x8:
                raise RuntimeError("浏览器关闭了调试连接")
            if opcode == 0x9:                 # ping → 回 pong
                self._send_frame(data, opcode=0xA)
                continue
            if opcode in (0x1, 0x2):
                return data

    def call(self, method, params=None, timeout=20):
        self._send_frame(json.dumps({"id": 1, "method": method,
                                     "params": params or {}}).encode("utf-8"))
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                self.sock.settimeout(max(0.2, deadline - time.time()))
                msg = json.loads(self._recv_message().decode("utf-8", "replace"))
            except socket.timeout:
                continue
            if msg.get("id") == 1:
                if "error" in msg:
                    raise RuntimeError("调试接口报错: %s" % msg["error"])
                return msg.get("result")
        raise RuntimeError("调试接口超时")

    def close(self):
        try:
            self._send_frame(b"", opcode=0x8)
        except Exception:
            pass
        try:
            self.sock.close()
        except Exception:
            pass


class BrowserBridge:
    """借用系统浏览器的渲染能力取正文（等价 Android 上搜书大师用 WebView 的思路）。

    阅读器自己不背浏览器内核：
      - 可见窗口：让用户在真实浏览器里过验证码 / 等页面加载
      - headless 模式：--dump-dom 拿「JS 执行之后」的 DOM
    两者共用同一个专用配置目录，Cookie 会一直留着，所以验证码通常只需过一次。
    """

    PROFILE_DIRNAME = "browser-profile"

    # 常见安装位置，按顺序找
    CANDIDATES = (
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        r"D:\Chromium\chrome-win\chrome.exe",
    )

    _visible = None          # 可见窗口的 Popen

    @classmethod
    def profile_dir(cls):
        base = os.environ.get("APPDATA") or os.path.expanduser("~")
        path = os.path.join(base, "moyu-reader", cls.PROFILE_DIRNAME)
        try:
            os.makedirs(path, exist_ok=True)
        except Exception:
            pass
        return path

    @classmethod
    def find_browser(cls):
        """找系统里的 Edge / Chrome，找不到返回 None"""
        import shutil
        for path in cls.CANDIDATES:
            if os.path.exists(path):
                return path
        for name in ("msedge", "chrome", "chrome.exe", "msedge.exe"):
            hit = shutil.which(name)
            if hit:
                return hit
        return None

    _port = None                # 我们自己启动的浏览器调试端口

    @classmethod
    def _port_file(cls):
        """浏览器把实际调试端口写在这个文件里（--remote-debugging-port=0 时由它分配）"""
        return os.path.join(cls.profile_dir(), "DevToolsActivePort")

    @staticmethod
    def _port_busy(port, timeout=0.15):
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=timeout):
                return True
        except OSError:
            return False

    @classmethod
    def _debug_port(cls, force=False):
        """只返回**我们自己启动的**浏览器的调试端口；没有则 None。

        绝不能扫端口找「任何一个 DevTools 端点」：这台机器上可能跑着别的
        自动化工具（实测有另一个项目占着 9223），扫到就会连上、甚至劫持它的窗口。
        正确做法是读自己专用配置目录里的 DevToolsActivePort。
        """
        if cls._port and cls._port_busy(cls._port):
            return cls._port
        try:
            with open(cls._port_file(), encoding="utf-8", errors="ignore") as f:
                first = (f.readline() or "").strip()
        except OSError:
            cls._port = None
            return None
        if not first.isdigit():
            cls._port = None
            return None
        port = int(first)
        if not cls._port_busy(port):
            cls._port = None
            return None
        try:
            r = requests.get("http://127.0.0.1:%d/json/version" % port, timeout=1.2)
            if not r.ok:
                cls._port = None
                return None
        except Exception:
            cls._port = None
            return None
        cls._port = port
        return port

    @classmethod
    def is_running(cls):
        return cls._debug_port() is not None

    @classmethod
    def open_visible(cls, url):
        """用可见浏览器打开（用户在这里输验证码 / 等加载）。

        带 --remote-debugging-port，之后可以从这个**活着的**会话里直接读 DOM。
        这一步是关键：会话 Cookie 只存内存、不落盘，关掉浏览器就没了。
        """
        exe = cls.find_browser()
        if not exe:
            raise RuntimeError("找不到 Edge 或 Chrome")
        if cls.is_running():
            cls.cdp_navigate(url)
            return exe
        cls._port = None
        try:                                # 清掉上一次留下的端口文件
            os.remove(cls._port_file())
        except OSError:
            pass
        cls._visible = subprocess.Popen(
            [exe, "--user-data-dir=" + cls.profile_dir(), "--no-first-run",
             "--no-default-browser-check",
             "--remote-debugging-port=0",       # 由浏览器自己选端口，避免撞上别人的工具
             url],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        for _ in range(80):                 # 等它把端口写进 DevToolsActivePort
            time.sleep(0.25)
            if cls._debug_port() is not None:
                break
        if cls._debug_port() is None:
            raise RuntimeError("浏览器调试端口没能就绪，请重试")
        return exe

    # ── CDP：读活会话的 DOM ──
    @classmethod
    def _page_target(cls):
        """挑一个页面 tab（优先当前活动页）"""
        port = cls._debug_port()
        if port is None:
            return None
        try:
            r = requests.get("http://127.0.0.1:%d/json/list" % port, timeout=3)
            items = [t for t in r.json() if t.get("type") == "page"]
        except Exception:
            return None
        return items[0] if items else None

    @classmethod
    def cdp_eval(cls, expression, timeout=20):
        """在浏览器当前页面里执行 JS，返回结果"""
        target = cls._page_target()
        if target is None:
            raise RuntimeError("没有可用的浏览器页面")
        ws = _WSClient(target["webSocketDebuggerUrl"])
        try:
            res = ws.call("Runtime.evaluate",
                          {"expression": expression, "returnByValue": True}, timeout=timeout)
        finally:
            ws.close()
        return (res or {}).get("result", {}).get("value")

    @classmethod
    def cdp_dom(cls):
        """当前页面的完整 DOM（JS 执行之后）"""
        dom = cls.cdp_eval("document.documentElement.outerHTML")
        if not dom or len(dom) < 50:
            raise RuntimeError("从浏览器读到的页面是空的")
        return dom

    @classmethod
    def cdp_current_url(cls):
        try:
            return cls.cdp_eval("location.href", timeout=8)
        except Exception:
            return None

    @classmethod
    def cdp_click_text(cls, text, timeout=15):
        """在当前页面里点一个文字包含 text 的链接（比直接跳 URL 更像真人操作）。

        直接 Page.navigate 打开新章节时没有 Referer，有些站点会因此重新要求验证；
        点站点自己的「下一章」链接带着 Referer 和站内跳转流程，通常不会被拦。
        """
        js = (
            "(function(){var t=%r;var as=document.getElementsByTagName('a');"
            "for(var i=0;i<as.length;i++){var x=(as[i].innerText||as[i].textContent||'').trim();"
            "if(x.indexOf(t)>=0){as[i].click();return as[i].href||'clicked';}}"
            "return '';})()" % text
        )
        hit = cls.cdp_eval(js, timeout=timeout)
        return hit or None

    @classmethod
    def cdp_wait_content(cls, timeout=25, min_chars=800):
        """等页面出现足够长的正文；返回正文长度，超时返回 0"""
        deadline = time.time() + timeout
        while time.time() < deadline:
            time.sleep(0.8)
            try:
                n = cls.cdp_eval(
                    "(function(){var e=document.getElementById('content')"
                    "||document.querySelector('#htmlContent')"
                    "||document.querySelector('#nr1');"
                    "return e?e.innerText.length:0;})()", timeout=8)
            except Exception:
                continue
            if isinstance(n, int) and n >= min_chars:
                return n
        return 0

    @classmethod
    def cdp_is_captcha(cls):
        """当前页面是不是验证码页"""
        try:
            hit = cls.cdp_eval(
                "(document.querySelector('img[src*=getcode]')"
                "||document.querySelector('input[name=yzm]'))?1:0", timeout=8)
        except Exception:
            return False
        return bool(hit)

    @classmethod
    def cdp_bring_to_front(cls):
        """把浏览器窗口提到最前（需要用户输验证码时用）"""
        target = cls._page_target()
        if target is None:
            return False
        try:
            ws = _WSClient(target["webSocketDebuggerUrl"])
            try:
                ws.call("Page.bringToFront", {}, timeout=6)
            finally:
                ws.close()
            return True
        except Exception:
            return False

    @classmethod
    def cdp_navigate(cls, url, wait=2.0):
        """让浏览器跳到指定地址并等它加载完"""
        target = cls._page_target()
        if target is None:
            raise RuntimeError("没有可用的浏览器页面")
        ws = _WSClient(target["webSocketDebuggerUrl"])
        try:
            ws.call("Page.enable", {})
            ws.call("Page.navigate", {"url": url})
        finally:
            ws.close()
        deadline = time.time() + 25
        while time.time() < deadline:
            time.sleep(0.6)
            try:
                if cls.cdp_eval("document.readyState") == "complete":
                    break
            except Exception:
                continue
        time.sleep(max(0.3, wait))

    @classmethod
    def close_visible(cls):
        """关掉我们自己开的可见窗口（关掉时浏览器会把 Cookie 落盘）"""
        proc = cls._visible
        cls._visible = None
        cls._port = None
        if proc is None:
            return
        try:
            proc.terminate()
            proc.wait(timeout=8)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        time.sleep(0.8)      # 等它把配置目录写完

    @staticmethod
    def find_link(soup, base_url, text):
        """按链接文字找绝对地址；找不到返回 None"""
        for a in soup.find_all("a", href=True):
            if text in a.get_text(strip=True):
                return urljoin(base_url, a["href"].strip())
        return None

    @classmethod
    def fetch_chapter(cls, url, max_pages=8, enter_via=None):
        """取一章正文，自动跟随「下一页」把分页拼起来。

        返回 {title, content, next_url}；页面还是要验证码时抛 RuntimeError 说明原因。
        """
        def scan(dom, page_url):
            """取链接和正文要分开解析：提取正文会把「下一页/下一章」当导航删掉，
            之后再从同一份 soup 里找链接就找不到了。"""
            links_soup = BeautifulSoup(dom, "lxml")
            nexts = (cls.find_link(links_soup, page_url, "下一页"),
                     cls.find_link(links_soup, page_url, "下一章"))
            body_soup = BeautifulSoup(dom, "lxml")
            if WebFetcher._find_captcha_form(
                    type("R", (), {"content": dom.encode("utf-8"), "headers": {}})(), page_url):
                raise RuntimeError(
                    "浏览器里还是验证码页：请在打开的浏览器窗口里输入验证码，"
                    "等正文显示出来后，再点一次「从浏览器取回正文」（不要关那个浏览器）")
            title = WebFetcher._extract_title(body_soup)
            return nexts, title, WebFetcher._extract_content(body_soup)

        # 优先从「已经开着的浏览器」里读：用户可能刚在里面过了验证码，会话就在那儿
        live = cls.is_running()

        def need_captcha():
            cls.cdp_bring_to_front()          # 把浏览器提到最前，方便用户直接输
            raise RuntimeError(
                "这一章又需要验证码了：浏览器已切到前台，请在里面的验证码框输入，"
                "等正文显示出来后，再点一次「从浏览器取回正文」")

        def grab(target_url, via_click=None):
            if not live:
                return cls.dump_dom(target_url)

            # 1) 能点站内链接就点（带 Referer、走站内跳转，最不容易被重新要求验证）
            if via_click:
                hit = cls.cdp_click_text(via_click)
                if hit:
                    time.sleep(0.8)
                    if cls.cdp_is_captcha():
                        need_captcha()
                    cls.cdp_wait_content()
                    return cls.cdp_dom()

            # 2) 浏览器已经就停在这一章：直接读，别再多跳一次（重载同样可能触发验证）
            cur = cls.cdp_current_url()
            if cur and cur.split("#")[0] == target_url.split("#")[0] and not cls.cdp_is_captcha():
                return cls.cdp_dom()

            # 3) 最后才直接跳地址
            cls.cdp_navigate(target_url)
            if cls.cdp_is_captcha():
                need_captcha()
            cls.cdp_wait_content()
            return cls.cdp_dom()

        dom = grab(url, via_click=enter_via)
        (next_page, next_chapter), title, first = scan(dom, url)
        parts = [first]

        # 分页：这一章常被拆成 1-2-3…，逐页取回拼起来
        seen = {url}
        for _ in range(max_pages - 1):
            if not next_page or next_page in seen:
                break
            page_url = next_page
            seen.add(page_url)
            dom = grab(page_url, via_click="下一页")
            (next_page, nxt_chapter), _, body = scan(dom, page_url)
            parts.append(body)
            if next_chapter is None:
                next_chapter = nxt_chapter

        content = WebFetcher.clean_text("\n".join(p for p in parts if p))
        if len(content) < 100:
            raise RuntimeError("浏览器取回的内容太短，可能页面还在加载或需要验证")
        return {"title": title, "content": content, "next_url": next_chapter,
                "via_browser": True}

    @classmethod
    def dump_dom(cls, url, budget_ms=15000, timeout=90):
        """headless 打开并返回 JS 执行后的 DOM"""
        exe = cls.find_browser()
        if not exe:
            raise RuntimeError("找不到 Edge 或 Chrome")
        # 注意：headless 默认 UA 含 HeadlessChrome，很多站点直接重置连接（实测 ERR_CONNECTION_RESET）
        cmd = [exe, "--headless=new", "--disable-gpu", "--no-first-run",
               "--no-default-browser-check", "--hide-scrollbars",
               "--user-data-dir=" + cls.profile_dir(),
               "--user-agent=" + WebFetcher.HEADERS["User-Agent"],
               "--lang=zh-CN",
               "--virtual-time-budget=%d" % int(budget_ms),
               "--dump-dom", url]
        proc = subprocess.run(cmd, capture_output=True, timeout=timeout)
        raw = proc.stdout or b""
        if len(raw) < 50:
            err = (proc.stderr or b"")[-300:].decode("utf-8", "replace")
            raise RuntimeError("浏览器没返回内容%s" % (("：" + err.strip()) if err.strip() else ""))
        for enc in ("utf-8", "gb18030"):
            try:
                return raw.decode(enc)
            except UnicodeDecodeError:
                continue
        return raw.decode("utf-8", "replace")


class ReaderApp:
    # 默认配置
    DEFAULT_FONT_FAMILY = "Microsoft YaHei"
    DEFAULT_FONT_SIZE = 10
    DEFAULT_LINE_SPACING = 2
    # 候选字体（family, 别名集, 菜单标签）：中文优先，运行时只显示已安装的。
    # 别名集兼容中文 Windows 的本地化字体名（families() 返回「微软雅黑」等中文名）
    FONT_CHOICES = [
        ("Microsoft YaHei", ("微软雅黑",), "微软雅黑 · 清晰耐看"),
        ("DengXian", ("等线",), "等线 · 现代轻盈"),
        ("SimHei", ("黑体",), "黑体 · 醒目粗犷"),
        ("SimSun", ("宋体", "NSimSun", "新宋体"), "宋体 · 传统印刷"),
        ("KaiTi", ("楷体", "KaiTi_GB2312", "楷体_GB2312"), "楷体 · 书卷气"),
        ("FangSong", ("仿宋", "FangSong_GB2312", "仿宋_GB2312"), "仿宋 · 轻盈纤细"),
        ("Microsoft JhengHei", ("微軟正黑體", "微软正黑"), "微软正黑 · 繁体"),
        ("Yu Gothic", ("游ゴシック", "YuGothic"), "Yu Gothic · 日文小说"),
        ("Malgun Gothic", ("맑은 고딕",), "Malgun · 韩文小说"),
        ("Segoe UI", (), "Segoe UI"),
        ("Calibri", (), "Calibri"),
        ("Cambria", (), "Cambria · 衬线"),
        ("Georgia", (), "Georgia · 衬线"),
        ("Times New Roman", (), "Times New Roman"),
        ("Bahnschrift", (), "Bahnschrift"),
        ("Consolas", (), "Consolas · 等宽"),
        ("Courier New", (), "Courier New · 等宽"),
        ("Arial", (), "Arial"),
    ]
    FONT_FALLBACK = ["Microsoft YaHei", "SimSun", "SimHei"]

    # 阅读模式文字颜色色板（分组：适用桌面明暗）
    READING_COLOR_GROUPS = [
        ("通用", [
            ("#777777", "中灰（默认）"),
            ("#6B7280", "蓝灰"),
        ]),
        ("深色桌面用", [
            ("#FFD866", "暖黄"),
            ("#F5F5F5", "近白"),
            ("#FFFFFF", "纯白"),
            ("#A5D6FF", "淡蓝"),
        ]),
        ("浅色桌面用", [
            ("#2B2B2B", "炭黑"),
            ("#1E3A8A", "深蓝"),
            ("#14532D", "深绿"),
        ]),
    ]

    # 悬停显隐参数（响应优先：轮询高频、隐藏延迟短）
    HOVER_ALPHA_SHOWN = 1.0     # 悬停时
    HOVER_ALPHA_HIDDEN = 0.02   # 移出时（留 0.02 便于找回）
    HIDE_DELAY_MS = 80          # 移出后延迟隐藏
    MIN_SHOWN_SEC = 0.1         # 最短显形时间，防扫过闪隐
    # 闲置隐身：阅读模式下长时间没有滚动阅读 → 深度隐身（鼠标划过不显形）
    IDLE_HIDE_MINUTES = 2       # 闲置多久隐身（0 = 关闭）
    IDLE_SCROLL_GATE_SEC = 3    # 进入「阅读中」需要的累计连续滚动秒数（0 = 不需要门槛）
    IDLE_SCROLL_GAP_SEC = 1.0   # 两次滚动间隔超过此值视为中断，累计清零
    HOVER_MARGIN = 4            # 迟滞边距（像素，物理）
    HOVER_POLL_MS = 30          # 光标轮询周期（33Hz）
    INPUT_LAYER_ALPHA = 0.01    # 输入层不透明度（再低会失去命中测试）
    MIN_READING_WIDTH = 110     # 阅读模式最小宽（约 8 个汉字）
    MIN_READING_HEIGHT = 26     # 阅读模式最小高（单行条）

    def __init__(self):
        self.root = ttk.Window(
            title="会议记录",
            themename="litera",
            size=(860, 680),
            minsize=(180, 80),
        )
        self.root.place_window_center()

        # ── 状态变量 ──
        self.current_url = ""
        self.next_url: str | None = None
        self.history: list[str] = []
        self.txt_book: TxtBook | None = None
        self.is_web_mode = True
        self._fetching = False
        self._toolbar_visible = True      # 顶栏是否可见
        self._bottom_visible = True       # 翻页栏+状态栏是否可见
        self._height_locked = None        # 锁定的高度（None = 不锁）
        self._mainloop_running = False    # 事件循环是否已在跑（决定跨线程回调怎么送）
        self._browser_mode = False        # 当前内容是「浏览器取回的」，续章也走浏览器
        self._opacity = 100
        self._drag_x = 0
        self._drag_y = 0
        self._dragging = False
        self._resizing = False
        self._resize_w0 = 0
        self._resize_h0 = 0
        self._resize_x0 = 0
        self._resize_y0 = 0
        self._dialog_open = False       # 原生模态对话框打开中
        self._toolbar_was_visible = True

        # ── 阅读模式状态 ──
        self._reading_mode = False        # 是否处于阅读模式（透明悬浮）
        self._boss_hidden = False         # 老板键隐身中（阅读模式下 alpha 0）
        self._layer_shown = False          # 输入层当前是否已显示
        self._force_shown_until = 0.0      # 唤回后的强制显形截止时刻
        # 闲置隐身状态
        self._idle_hidden = False          # 是否因闲置而隐身
        self._idle_reading = False         # 是否已达到滚动门槛（「阅读中」）
        self._idle_scroll_acc = 0.0        # 连续滚动累计秒数
        self._idle_last_wheel = 0.0        # 上次滚动时刻
        self._idle_epoch = 0.0             # 闲置计时起点（进入阅读模式 / 最近一次滚动）
        self._layer_allowed = True         # 菜单/对话框期间禁止显示输入层
        self._menu_rect = None             # 右键菜单屏幕矩形（防误隐）
        self._reading_toast_shown = False # 首次进入阅读模式的教学提示
        self._reading_key = ""            # 当前色键（透明色）
        self._hover_visible = True        # 悬停显隐当前状态
        self._shown_at = 0.0              # 最近一次显形时刻
        self._hover_job = None            # 悬停轮询 after 任务
        self._hide_job = None             # 延迟隐藏 after 任务

        # ── 平滑滚动状态 ──
        self._smooth_job = None           # 滚动动画 after 任务
        self._scroll_pending = 0.0        # 待滚动行数（相对位移，不用绝对坐标）
        self._bottom_consumed = False     # 章底续章防重
        self._auto_loading = False        # 网页自动续章抓取中

        # ── 全局热键/退出状态 ──
        self._exiting = False
        self._exit_req_at = 0.0

        # ── 记忆：进度与设置持久化 ──
        self._appdata = os.environ.get("APPDATA") or os.path.expanduser("~")
        self._settings_dir = os.path.join(self._appdata, "moyu-reader")
        self._settings_path = os.path.join(self._settings_dir, "settings.json")
        self._save_job = None            # 保存节流 after 任务
        self._restore_jobs = []          # 滚动恢复确认任务
        self._pending_scroll = None
        self._restoring = False          # 恢复会话中：抑制保存
        self._pending_restore_scroll = None  # 网页恢复待应用的滚动位置
        self._normal_geometry = None     # 普通模式窗口几何（阅读模式期间保留）

        # ── tkinter 变量 ──
        self.var_font_family = tk.StringVar(value=self.DEFAULT_FONT_FAMILY)
        self.var_font_size = tk.IntVar(value=self.DEFAULT_FONT_SIZE)
        self.var_font_bold = tk.BooleanVar(value=False)   # 正文字体加粗

        # 只把系统实际安装的字体放进菜单（主名或任一别名命中即算安装）
        try:
            from tkinter import font as tkfont
            installed = set(tkfont.families(self.root))
            self.font_menu_items = [
                (fam, label)
                for fam, aliases, label in self.FONT_CHOICES
                if fam in installed or any(a in installed for a in aliases)
            ]
            # 一个都没有时兜底（极端环境）
            if not self.font_menu_items:
                self.font_menu_items = [(f, f) for f in self.FONT_FALLBACK]
            fams = {f for f, _ in self.font_menu_items}
            if self.var_font_family.get() not in fams:
                self.var_font_family.set(self.font_menu_items[0][0])
        except Exception:
            self.font_menu_items = [(f, f) for f in self.FONT_FALLBACK]
        self.var_line_spacing = tk.IntVar(value=self.DEFAULT_LINE_SPACING)
        self.var_topmost = tk.BooleanVar(value=False)
        self.var_text_color = tk.StringVar(value="#777777")
        self.var_scroll_speed = tk.IntVar(value=75)   # 滚轮速度百分比（默认稍慢）
        self.var_idle_minutes = tk.IntVar(value=self.IDLE_HIDE_MINUTES)  # 闲置隐身分钟数（0=关闭）
        self.var_idle_gate = tk.IntVar(value=self.IDLE_SCROLL_GATE_SEC)  # 滚动门槛秒数（0=不需要）
        self.var_status = tk.StringVar(value="就绪 — 右键打开菜单 | 输入网址或打开TXT")
        self.var_url = tk.StringVar()
        self.var_page_info = tk.StringVar()

        self._build_ui()
        self._build_context_menu()
        self._bind_keys()

    # ────────────────────────────────────
    #              界面构建
    # ────────────────────────────────────
    def _build_ui(self):
        # 用原生 tk.Frame 作容器（ttk.Frame 不支持直接改 bg，透明会失效）
        self._default_bg = self.root.cget("bg")

        # ═══ 顶部工具栏（可隐藏） ═══
        self.toolbar = tk.Frame(self.root, bg=self._default_bg, padx=5, pady=3)
        self.toolbar.pack(fill=X)

        # 按钮先靠右 pack：窗口变窄时由输入框收缩，按钮始终可见可选文件
        self.btn_open = ttk.Button(
            self.toolbar, text="打开TXT", bootstyle=INFO, width=8, command=self._on_open_txt,
        )
        self.btn_open.pack(side=RIGHT, padx=(4, 0))

        self.btn_fetch = ttk.Button(
            self.toolbar, text="抓取", bootstyle=PRIMARY, width=6, command=self._on_fetch,
        )
        self.btn_fetch.pack(side=RIGHT, padx=4)

        tk.Label(self.toolbar, text="网址:", bg=self._default_bg,
                 font=("Microsoft YaHei", 10)).pack(side=LEFT, padx=(0, 4))
        self.entry_url = ttk.Entry(self.toolbar, textvariable=self.var_url, width=10)
        self.entry_url.pack(side=LEFT, fill=X, expand=True, padx=(0, 4))
        self.entry_url.bind("<Return>", lambda e: self._on_fetch())

        # ═══ 标题 ═══
        self.lbl_title = tk.Label(
            self.root, text="", font=("Microsoft YaHei", 14, "bold"),
            anchor=CENTER, bg=self._default_bg, fg="#333333", pady=4,
        )
        self.lbl_title.pack(fill=X)

        # ═══ 正文阅读区 ═══
        self.text_frame = tk.Frame(self.root, bg=self._default_bg)
        self.text_frame.pack(fill=BOTH, expand=True, padx=4, pady=2)

        self.scrollbar = ttk.Scrollbar(self.text_frame, bootstyle="round")
        self.scrollbar.pack(side=RIGHT, fill=Y)

        self.text = tk.Text(
            self.text_frame,
            wrap=tk.WORD,
            font=(self.DEFAULT_FONT_FAMILY, self.DEFAULT_FONT_SIZE),
            spacing1=0,
            spacing2=self.DEFAULT_LINE_SPACING,
            spacing3=self.DEFAULT_LINE_SPACING,
            padx=16,
            pady=10,
            relief=tk.FLAT,
            bd=0,
            bg="#FFFFFF",
            fg="#333333",
            selectbackground="#B3D9FF",
            insertwidth=0,
            cursor="arrow",
            yscrollcommand=self.scrollbar.set,
        )
        self.text.pack(side=LEFT, fill=BOTH, expand=True)
        self.scrollbar.config(command=self.text.yview)
        self.text.config(state=tk.DISABLED)
        self._configure_tags()
        self.root.bind("<Configure>", self._on_root_configure, add="+")

        # ═══ 底部翻页栏 ═══
        self.nav_bar = tk.Frame(self.root, bg=self._default_bg, padx=5, pady=2)
        self.nav_bar.pack(fill=X)

        self.btn_prev = ttk.Button(
            self.nav_bar, text="← 上一页", width=10, command=self._on_prev,
        )
        self.btn_prev.pack(side=LEFT)
        self.btn_prev.config(state=tk.DISABLED)

        self.lbl_page_info = tk.Label(
            self.nav_bar, textvariable=self.var_page_info,
            anchor=CENTER, bg=self._default_bg, font=("Microsoft YaHei", 10),
        )
        self.lbl_page_info.pack(side=LEFT, fill=X, expand=True)

        self.btn_next = ttk.Button(
            self.nav_bar, text="下一页 →", width=10, command=self._on_next,
        )
        self.btn_next.pack(side=RIGHT)
        self.btn_next.config(state=tk.DISABLED)

        # ═══ 状态栏 ═══
        self.status_bar = tk.Label(
            self.root, textvariable=self.var_status,
            relief=tk.SUNKEN, anchor=W, padx=6, pady=2,
            font=("Microsoft YaHei", 9), bg=self._default_bg, fg="#777777",
        )
        self.status_bar.pack(fill=X, side=BOTTOM)

    # ────────────────────────────────────
    #           右键菜单（替代设置面板）
    # ────────────────────────────────────
    def _build_context_menu(self):
        self.ctx_menu = tk.Menu(self.root, tearoff=0, font=("Microsoft YaHei", 10))

        # ── 字体子菜单（仅列出已安装字体）──
        font_menu = tk.Menu(self.ctx_menu, tearoff=0, font=("Microsoft YaHei", 10))
        for fam, label in self.font_menu_items:
            font_menu.add_radiobutton(
                label=label, variable=self.var_font_family, value=fam,
                command=self._apply_font,
            )
        font_menu.add_separator()
        font_menu.add_checkbutton(
            label="加粗（大字号更耐读）", variable=self.var_font_bold,
            command=self._apply_font,
        )
        self.ctx_menu.add_cascade(label="字体", menu=font_menu)

        # ── 字号子菜单 ──
        size_menu = tk.Menu(self.ctx_menu, tearoff=0, font=("Microsoft YaHei", 10))
        for s in (4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16):
            size_menu.add_radiobutton(
                label=f"{s} px", variable=self.var_font_size, value=s,
                command=self._apply_font,
            )
        self.ctx_menu.add_cascade(label="字号", menu=size_menu)

        # ── 行距子菜单 ──
        spacing_menu = tk.Menu(self.ctx_menu, tearoff=0, font=("Microsoft YaHei", 10))
        for sp in (0, 1, 2, 3, 4, 6, 8, 10, 14, 18):
            spacing_menu.add_radiobutton(
                label=f"{sp} px", variable=self.var_line_spacing, value=sp,
                command=self._apply_font,
            )
        self.ctx_menu.add_cascade(label="行距", menu=spacing_menu)

        # ── 文字颜色子菜单（阅读模式用） ──
        color_menu = tk.Menu(self.ctx_menu, tearoff=0, font=("Microsoft YaHei", 10))
        for gi, (_group, items) in enumerate(self.READING_COLOR_GROUPS):
            if gi:
                color_menu.add_separator()
            for hexv, name in items:
                color_menu.add_radiobutton(
                    label=name, variable=self.var_text_color, value=hexv,
                    command=self._on_text_color_changed,
                )
        color_menu.add_separator()
        color_menu.add_command(label="自定义…", command=self._pick_text_color)
        self.ctx_menu.add_cascade(label="文字颜色", menu=color_menu)

        self.ctx_menu.add_separator()

        # ── 透明度子菜单（仅普通模式有效） ──
        opacity_menu = tk.Menu(self.ctx_menu, tearoff=0, font=("Microsoft YaHei", 10))
        for pct in (100, 90, 80, 70, 60, 50, 40, 30, 20, 10):
            opacity_menu.add_command(
                label=f"{pct}%",
                command=lambda p=pct: self._set_opacity(p),
            )
        self.ctx_menu.add_cascade(label="窗口透明度", menu=opacity_menu)

        # ── 阅读模式切换（动态文案） ──
        self.ctx_menu.add_command(
            label="⬜ 进入阅读模式",
            accelerator="Shift+Ctrl+Z",
            command=self._toggle_reading_mode,
        )
        self._idx_mode = self.ctx_menu.index("⬜ 进入阅读模式")

        # ── 窗口置顶 ──
        self.ctx_menu.add_checkbutton(
            label="窗口置顶", variable=self.var_topmost,
            command=self._on_topmost_changed,
        )

        self.ctx_menu.add_separator()

        # ── 目录（章节选择） ──
        self.ctx_menu.add_command(
            label="📖 目录（章节选择）",
            accelerator="Ctrl+L",
            command=self._show_toc,
        )

        # ── 打开本地文件（工具栏隐藏/窗口过窄时的保底入口） ──
        self.ctx_menu.add_command(
            label="📂 打开TXT…",
            accelerator="Ctrl+O",
            command=self._on_open_txt,
        )

        # ── 窗口尺寸预设 ──
        size_preset = tk.Menu(self.ctx_menu, tearoff=0, font=("Microsoft YaHei", 10))
        for label, (ww, hh), lock_h in (
            ("隐形条 160×26（锁高·宽度自由）", (160, 26), True),
            ("单行条 240×32（锁高·宽度自由）", (240, 32), True),
            ("极简条 320×80（锁高·宽度自由）", (320, 80), True),
            ("紧凑 420×140", (420, 140), False),
            ("标准 600×200", (600, 200), False),
            ("宽松 800×280", (800, 280), False),
        ):
            size_preset.add_command(
                label=label,
                command=lambda w=ww, h=hh, lk=lock_h: self._set_window_size(w, h, lk),
            )
        size_preset.add_separator()
        size_preset.add_command(
            label="解除高度锁定（可自由缩放）",
            command=lambda: self._unlock_height(),
        )
        self.ctx_menu.add_cascade(label="窗口尺寸", menu=size_preset)

        # ── 章节导航（小窗口下按钮可能被收起，用菜单兜底）──
        self.ctx_menu.add_command(label="上一章", command=self._goto_prev_chapter)
        self.ctx_menu.add_command(label="下一章", command=self._goto_next_chapter)

        # ── 借用浏览器已通过的会话（不搬浏览器内核，只读它的 Cookie）──
        self.ctx_menu.add_separator()
        self.ctx_menu.add_command(
            label="从浏览器导入 Cookie（解决验证码）",
            command=self._on_import_cookies,
        )
        self.ctx_menu.add_command(
            label="粘贴浏览器 Cookie（导入失败时用这个）",
            command=self._on_paste_cookies,
        )

        # ── 书源规则（遇到读不了的站点，加一条规则就能读）──
        rule_menu = tk.Menu(self.ctx_menu, tearoff=0, font=("Microsoft YaHei", 10))
        rule_menu.add_command(label="打开规则文件编辑", command=self._on_open_rules)
        rule_menu.add_command(label="重新加载规则", command=self._on_reload_rules)
        rule_menu.add_separator()
        rule_menu.add_command(label="设置 FlareSolverr 地址（可选兜底）",
                              command=self._on_set_flare)
        self.ctx_menu.add_cascade(label="书源规则", menu=rule_menu)

        # ── 浏览器取正文（等价手机上用 WebView 的思路，但不打包内核）──
        browser_menu = tk.Menu(self.ctx_menu, tearoff=0, font=("Microsoft YaHei", 10))
        browser_menu.add_command(label="在浏览器里打开本章（过验证码用）",
                                 command=self._on_browser_open)
        browser_menu.add_command(label="从浏览器取回正文",
                                 command=self._on_browser_fetch)
        browser_menu.add_command(label="关闭浏览器窗口",
                                 command=lambda: BrowserBridge.close_visible())
        self.ctx_menu.add_cascade(label="浏览器取正文", menu=browser_menu)

        # ── 滚轮速度 ──
        speed_menu = tk.Menu(self.ctx_menu, tearoff=0, font=("Microsoft YaHei", 10))
        for pct, label in (
            (10, "极慢 10%"),
            (20, "很慢 20%"),
            (30, "慢速 30%"),
            (50, "偏慢 50%"),
            (75, "稍慢 75%"),
            (100, "标准 100%"),
            (150, "偏快 150%"),
            (200, "很快 200%"),
        ):
            speed_menu.add_radiobutton(
                label=label, variable=self.var_scroll_speed, value=pct,
                command=self._on_scroll_speed_changed,
            )
        self.ctx_menu.add_cascade(label="滚轮速度", menu=speed_menu)

        # ── 闲置隐身：长时间没滚动阅读 → 深度隐身（鼠标划过不显形）──
        idle_menu = tk.Menu(self.ctx_menu, tearoff=0, font=("Microsoft YaHei", 10))
        idle_min_menu = tk.Menu(idle_menu, tearoff=0, font=("Microsoft YaHei", 10))
        for mins, label in (
            (0, "关闭"),
            (1, "1 分钟"),
            (2, "2 分钟"),
            (5, "5 分钟"),
            (10, "10 分钟"),
        ):
            idle_min_menu.add_radiobutton(
                label=label, variable=self.var_idle_minutes, value=mins,
                command=self._on_idle_setting_changed,
            )
        idle_menu.add_cascade(label="闲置多久隐身", menu=idle_min_menu)
        idle_gate_menu = tk.Menu(idle_menu, tearoff=0, font=("Microsoft YaHei", 10))
        for secs, label in (
            (0, "不需要门槛"),
            (1, "连续滚动 1 秒"),
            (3, "连续滚动 3 秒"),
            (5, "连续滚动 5 秒"),
        ):
            idle_gate_menu.add_radiobutton(
                label=label, variable=self.var_idle_gate, value=secs,
                command=self._on_idle_setting_changed,
            )
        idle_menu.add_cascade(label="怎样算在阅读", menu=idle_gate_menu)
        self.ctx_menu.add_cascade(label="闲置隐身", menu=idle_menu)

        # ── 显示/隐藏工具栏 ──
        self.ctx_menu.add_command(label="显示/隐藏工具栏", command=self._toggle_toolbar)

        # ── 老板键 ──
        self.ctx_menu.add_command(
            label="老板键·立即隐身 (Esc) · 唤回 Ctrl+Shift+V",
            command=self._on_boss_key,
        )

        # ── 退出（两段式确认） ──
        self.ctx_menu.add_command(
            label="退出应用",
            accelerator="Shift+Ctrl+X",
            command=self._safe_exit,
        )

    def _show_context_menu(self, event):
        """弹出右键菜单前，更新阅读模式的标签"""
        self.ctx_menu.entryconfig(
            self._idx_mode,
            label="✅ 返回普通模式" if self._reading_mode else "⬜ 进入阅读模式",
        )
        # 菜单是独立窗口：显示期间撤掉输入层，否则菜单项落在窗口范围内点不到
        self._layer_allowed = False
        self._sync_input_layer(False)
        self.ctx_menu.post(event.x_root, event.y_root)
        # 必须在 post 之后测量：菜单未实现时 reqwidth() 只有 1px，
        # 算出的矩形是错的，会被悬停逻辑立刻清掉，导致菜单外点击关不掉
        self.root.update_idletasks()
        self._remember_menu_rect(event.x_root, event.y_root)
        return "break"     # 阻断向 toplevel 冒泡，避免菜单被 post 两次

    def _show_context_menu_center(self, _event=None):
        """键盘 F2 在窗口中央弹出菜单"""
        self.ctx_menu.entryconfig(
            self._idx_mode,
            label="✅ 返回普通模式" if self._reading_mode else "⬜ 进入阅读模式",
        )
        self._layer_allowed = False
        self._sync_input_layer(False)
        x = self.root.winfo_rootx() + self.root.winfo_width() // 2
        y = self.root.winfo_rooty() + self.root.winfo_height() // 2
        self.ctx_menu.post(x, y)
        self.root.update_idletasks()
        self._remember_menu_rect(x, y)

    # ────────────────────────────────────
    #              快捷键
    # ────────────────────────────────────
    def _bind_keys(self):
        self.root.bind("<Escape>", lambda e: self._on_boss_key())
        self.root.bind("<Control-o>", lambda e: self._on_open_txt())
        self.root.bind("<Control-l>", lambda e: self._show_toc())
        # Shift+Ctrl+Z / Shift+Ctrl+X：必须同时绑到 toplevel 和 Entry 本身。
        # ttk.Entry 的类绑定会 return "break" 吃掉按键，只绑 toplevel 时
        # 焦点在网址框内（启动默认焦点）按组合键完全无响应。
        self.root.bind("<KeyPress>", self._on_key_press)
        self.entry_url.bind("<KeyPress>", self._on_key_press, add="+")
        # 滚轮：text 上平滑滚动；toplevel 绑定兜住标题/工具栏/状态栏等区域，
        # 保证鼠标在本窗口任何位置滚轮都作用于阅读器而非背景窗口
        self.text.bind("<MouseWheel>", self._on_mousewheel)
        self.root.bind("<MouseWheel>", self._on_mousewheel)
        # 方向键绑在 text 上：URL 输入框内的方向键不会误触发翻页/滚动
        self.text.bind("<Left>", lambda e: self._on_prev())
        self.text.bind("<Right>", lambda e: self._on_next())
        self.text.bind("<Up>", lambda e: self.text.yview_scroll(-3, "units"))
        self.text.bind("<Down>", lambda e: self.text.yview_scroll(3, "units"))

        # 右键菜单（鼠标 + 键盘 F2）
        self.root.bind("<Button-3>", self._show_context_menu)
        self.text.bind("<Button-3>", self._show_context_menu)
        self.root.bind("<F2>", self._show_context_menu_center)

    def _on_key_press(self, event):
        """窗口内 Shift+Ctrl+Z 切换阅读模式 / Shift+Ctrl+X 退出应用"""
        if not (event.state & 0x0001):          # 未按 Shift
            return
        if not (event.state & 0x0004):          # 未按 Ctrl
            return
        keysym = event.keysym.lower()
        if keysym == "z":
            self._toggle_reading_mode()
            return "break"
        if keysym == "x":
            self._safe_exit()
            return "break"

    # ────────────────────────────────────
    #         平滑滚动 & 自动续章
    # ────────────────────────────────────
    def _on_mousewheel(self, event):
        # Tk 绑定兜底（钩子未安装或被安全软件拦截时仍可用）
        self._apply_wheel(event.delta)
        return "break"

    def _smooth_scroll_tick(self):
        """16ms ease-out 相对步进（不依赖绝对坐标，布局变化也不会跳）"""
        try:
            first, last = self.text.yview()
        except tk.TclError:
            self._smooth_job = None
            return
        span = max(last - first, 1e-6)
        max_first = max(1.0 - span, 0.0)
        pending = self._scroll_pending

        if abs(pending) < 0.3:
            self._smooth_job = None
            self._scroll_pending = 0.0
            if pending > 0 and first >= max_first - 1e-4:
                self._check_bottom()
            return

        total = max(int(self.text.index("end-1c").split(".")[0]), 1)
        step = pending * 0.25
        if abs(step) < 0.3:
            step = 0.3 if pending > 0 else -0.3

        new_first = min(max(first + step / total, 0.0), max_first)
        moved = new_first - first
        self.text.yview_moveto(new_first)
        self._scroll_pending = pending - moved * total

        # 已顶到边界但仍有剩余位移：结束动画；向下则触发续章
        if abs(moved) < 1e-9 and abs(self._scroll_pending) > 0.3:
            self._smooth_job = None
            self._scroll_pending = 0.0
            if pending > 0:
                self._check_bottom()
            else:
                self._check_top()
            return
        self._smooth_job = self.root.after(16, self._smooth_scroll_tick)

    def _check_top(self):
        """滚动停稳在章顶且仍要向上 → 回到上一章（定位到章末，符合回看习惯）"""
        if not self._reading_mode:
            return
        now = time.time()
        if now - getattr(self, "_top_guard_ts", 0) < 1.2:
            return
        try:
            if self.text.yview()[0] > 0.0005:
                return
        except tk.TclError:
            return
        self._top_guard_ts = now
        self._goto_prev_chapter(bottom=True)

    def _goto_prev_chapter(self, bottom: bool = False):
        """上一章；bottom=True 时定位到章末（滚轮回看用）"""
        if not self.is_web_mode and self.txt_book:
            if not self.txt_book.has_prev():
                self._show_toast("已经是第一章")
                return
            self.txt_book.go_prev()
            self._show_txt_page()
            if bottom:
                # 布局未稳定时 moveto(1.0) 会被 _display 的 moveto(0) 覆盖，多次确认
                for _d in (30, 120, 300):
                    try:
                        self.root.after(_d, lambda: self.text.yview_moveto(1.0))
                    except tk.TclError:
                        pass
            self._schedule_save(400)
        elif self.is_web_mode and self.history:
            url = self.history.pop()
            self.var_url.set(url)
            self._on_fetch()

    def _goto_next_chapter(self):
        """下一章"""
        if not self.is_web_mode and self.txt_book:
            if not self.txt_book.has_next():
                self._show_toast("已经是最后一章")
                return
            self.txt_book.go_next()
            self._show_txt_page()
            self._schedule_save(400)
        elif self.is_web_mode and self.next_url:
            self.history.append(self.current_url)
            self.var_url.set(self.next_url)
            self._on_fetch()

    def _check_bottom(self):
        """滚动停稳在章底且仍要向下 → 自动续章"""
        if self._bottom_consumed or not self._reading_mode:
            return
        if self.text.yview()[1] >= 0.9995:
            self._maybe_continue_reading()

    def _stop_smooth_scroll(self):
        if self._smooth_job:
            self.root.after_cancel(self._smooth_job)
        self._smooth_job = None
        self._scroll_pending = 0.0
        self._bottom_consumed = False

    def _maybe_continue_reading(self):
        """章底触发：TXT 追加下一章；网页后台抓取下一章后追加"""
        if self._bottom_consumed:
            return

        if not self.is_web_mode and self.txt_book:
            if self.txt_book.has_next():
                self._bottom_consumed = True
                self.txt_book.go_next()
                title, content = self.txt_book.current()
                self.lbl_title.config(text=title)
                self.var_page_info.set(
                    f"{self.txt_book.current_index + 1} / {self.txt_book.total}"
                )
                self._append_chapter(title, content)
            else:
                self._show_toast("已是最后一页")
            return

        # ── 网页模式 ──
        if self._auto_loading:
            return
        if not self.next_url:
            self._show_toast("已是最后一章")
            return
        self._bottom_consumed = True
        self._auto_loading = True
        url = self.next_url

        if getattr(self, "_browser_mode", False):
            def _do_browser():
                try:
                    result = BrowserBridge.fetch_chapter(url, enter_via="下一章")
                    self._ui_call(lambda: self._on_fetch_done(url, result, append=True))
                except Exception as err:
                    msg = str(err)
                    self._ui_call(lambda: self._on_fetch_error(msg))
            threading.Thread(target=_do_browser, daemon=True).start()
            return

        def _do():
            try:
                result = WebFetcher.fetch(url, ask_captcha=self._ask_captcha)
                self.root.after(0, lambda: self._on_fetch_done(url, result, append=True))
            except Exception as err:
                msg = str(err)
                self.root.after(0, lambda: self._on_auto_fetch_error(msg))

        threading.Thread(target=_do, daemon=True).start()

    def _append_chapter(self, title: str, content: str):
        """章底无缝追加：保持当前滚动位置，新内容长在视野下方"""
        self.text.config(state=tk.NORMAL)
        self.text.insert(tk.END, "\n\n")
        self._insert_chapter_title(title)
        for line in content.split("\n"):
            line = line.strip()
            if line:
                self.text.insert(tk.END, "　　" + line + "\n")
        self.text.config(state=tk.DISABLED)
        self._bottom_consumed = False
        # 追加改变总行数：清空待滚动量（相对位移模型不受影响）
        self._scroll_pending = 0.0
        self._schedule_save(600)

    def _insert_chapter_title(self, title: str):
        """章节标题：加粗 + 居中 + 上下留白，滚动时一眼看出已进入下一章"""
        if not title:
            return
        self.text.insert(tk.END, f"{title}\n", "chapter")

    def _on_auto_fetch_error(self, msg: str):
        self._auto_loading = False
        self._bottom_consumed = False
        self._show_toast(f"自动续章失败: {msg[:40]}")

    # ────────────────────────────────────
    #      阅读模式（透明悬浮+悬停显隐）
    # ────────────────────────────────────
    def _toggle_reading_mode(self):
        if self._reading_mode:
            self._exit_reading_mode()
        else:
            self._enter_reading_mode()
        self._schedule_save(600)

    def _enter_reading_mode(self):
        anchor = self.text.index("@0,0")
        # 先记录普通模式窗口几何，供记忆与退出时恢复
        try:
            self._normal_geometry = self.root.winfo_geometry()
        except tk.TclError:
            pass
        self._reading_mode = True
        self._boss_hidden = False
        self._dragging = False
        self._toolbar_was_visible = self._toolbar_visible
        self._hover_visible = True
        self._shown_at = time.time()

        self.root.attributes("-toolwindow", True)   # 不进任务栏/Alt+Tab
        self._set_overrideredirect(True)            # 去标题栏
        self.root.minsize(self.MIN_READING_WIDTH, self.MIN_READING_HEIGHT)
        self._apply_compact_padding()
        self.root.attributes("-topmost", True)      # 置顶
        self._apply_reading_colors()                # 色键抠底，仅文字悬浮
        self.root.attributes("-alpha", self.HOVER_ALPHA_SHOWN)

        # 隐藏多余控件，仅剩正文
        self.scrollbar.pack_forget()
        self.toolbar.pack_forget()
        self.lbl_title.pack_forget()
        self.nav_bar.pack_forget()
        self.status_bar.pack_forget()
        self._toolbar_visible = False

        # 阅读字体：与普通模式完全一致（字号/字重不做额外处理）
        self._apply_font()

        # 拖动窗口（按住正文拖）
        self.text.bind("<ButtonPress-1>", self._on_drag_start)
        self.text.bind("<B1-Motion>", self._on_drag_motion)
        self.text.bind("<ButtonRelease-1>", self._on_drag_end)

        self.text.see(anchor)
        # 布局变化（隐藏控件/换字体）后总行数会变，重定位滚动目标，防首滚方向反
        self._reset_scroll_target()
        # 输入层：透明区域也能拖拽/右键
        self._ensure_input_layer()
        self._sync_input_layer(True)
        self._poll_hover()
        # 闲置计时：从进入阅读模式起算（首次给满一个周期）
        self._idle_hidden = False
        self._idle_reset()

        if not self._reading_toast_shown:
            if self._show_toast(
                "已进入阅读模式：悬停显示 / 移开隐身 · Shift+Ctrl+Z 返回普通模式 · Shift+Ctrl+X 退出",
                ms=5000,
            ):
                self._reading_toast_shown = True

    def _exit_reading_mode(self):
        anchor = self.text.index("@0,0")
        self._reading_mode = False
        self._boss_hidden = False
        self._idle_hidden = False
        self._idle_reset()
        self._sync_input_layer(False)

        for job in (self._hover_job, self._hide_job):
            if job:
                self.root.after_cancel(job)
        self._hover_job = None
        self._hide_job = None
        self._stop_smooth_scroll()
        self._dragging = False

        self.text.unbind("<ButtonPress-1>")
        self.text.unbind("<B1-Motion>")
        self.text.unbind("<ButtonRelease-1>")

        self._set_overrideredirect(False)
        self.root.attributes("-toolwindow", False)
        self.root.minsize(180, 80)   # 普通模式也允许拖到很小
        self._apply_compact_padding()
        try:
            self.root.attributes("-transparentcolor", "")
        except tk.TclError:
            # Tk 8.6 不支持空串清除：用一个永不出现在界面的颜色兜底。
            # 绝不能设为窗口背景色（否则普通模式整窗被抠透明且点击穿透）
            try:
                self.root.attributes("-transparentcolor", "#010203")
            except tk.TclError:
                pass
        self.root.attributes("-alpha", self._opacity / 100.0)
        self.root.attributes("-topmost", self.var_topmost.get())

        # 恢复配色
        self.root.configure(bg=self._default_bg)
        self.text.config(bg="#FFFFFF", fg="#333333",
                         selectbackground="#B3D9FF")
        self.text_frame.config(bg=self._default_bg)
        self.lbl_title.config(fg="#333333")
        self.status_bar.config(fg="#777777")
        self._apply_font()
        self._rebuild_layout()
        self._toolbar_visible = self._toolbar_was_visible
        if self._toolbar_visible:
            self.toolbar.pack(fill=X, before=self.lbl_title)
        self.text.see(anchor)
        self._reset_scroll_target()

    def _apply_reading_appearance(self):
        """按当前模式恢复窗口外观（老板键唤回后调用）"""
        if self._reading_mode:
            self.root.attributes("-toolwindow", True)
            self._set_overrideredirect(True)
            self.root.attributes("-topmost", True)
            self.root.attributes("-alpha", self.HOVER_ALPHA_SHOWN)
            self._hover_visible = True
            self._shown_at = time.time()
        else:
            self.root.attributes("-toolwindow", False)
            self._set_overrideredirect(False)
            self.root.attributes("-alpha", self._opacity / 100.0)
            self.root.attributes("-topmost", self.var_topmost.get())

    @staticmethod
    def _calc_key_color(fg: str) -> str:
        """色键 = 文字色任一通道 XOR 0x01：与文字混合后视觉不可分（消抗锯齿色晕），
        又不等于文字色（保证字形实心不透明）"""
        r = int(fg[1:3], 16) ^ 0x01
        return f"#{r:02X}{fg[3:].upper()}"

    def _apply_reading_colors(self):
        fg = self.var_text_color.get()
        key = self._calc_key_color(fg)
        self._reading_key = key
        try:
            self.root.attributes("-transparentcolor", key)
        except tk.TclError:
            pass
        self.root.configure(bg=key)
        self.text.config(bg=key, fg=fg, selectbackground="#3A3A3A")
        self.text_frame.config(bg=key)

    def _on_text_color_changed(self):
        if self._reading_mode:
            anchor = self.text.index("@0,0")
            self._apply_reading_colors()
            self._apply_font()
            self.text.see(anchor)
        else:
            self.var_status.set("文字颜色已保存，进入阅读模式后生效")
        self._schedule_save(500)

    def _pick_text_color(self):
        self._dialog_open = True
        try:
            rgb = colorchooser.askcolor(
                color=self.var_text_color.get(), parent=self.root,
            )
        finally:
            self._dialog_open = False
        hexv = rgb[1] if rgb else None
        if hexv:
            self.var_text_color.set(hexv.upper())
            self._on_text_color_changed()

    # ── 悬停显隐：colorkey 窗口上 Enter/Leave 不可靠，改用光标位置轮询 ──
    def _close_menu(self):
        """关闭右键菜单并恢复输入层"""
        try:
            self.ctx_menu.unpost()
        except tk.TclError:
            pass
        self._menu_rect = None
        self._layer_allowed = True

    def _remember_menu_rect(self, x: int, y: int):
        """记录菜单的屏幕矩形（菜单是原生窗口，取不到实时几何，
        用 post 坐标 + 请求尺寸估算），供悬停判定避免误隐窗口"""
        try:
            ww = max(self.ctx_menu.winfo_reqwidth(), 120)
            hh = max(self.ctx_menu.winfo_reqheight(), 80)
            sw = self.root.winfo_screenwidth()
            sh = self.root.winfo_screenheight()
            x0 = x - ww if x + ww > sw else x
            y0 = y - hh if y + hh > sh else y
            self._menu_rect = (x0, y0, x0 + ww, y0 + hh)
        except tk.TclError:
            self._menu_rect = None

    def _cursor_in_menu(self) -> bool:
        """光标是否落在已弹出的右键菜单矩形内。
        菜单是原生窗口，winfo_ismapped/WindowFromPoint 都不可靠，
        用 post 时的坐标 + 菜单请求尺寸构造的矩形来判断"""
        rect = getattr(self, "_menu_rect", None)
        if not rect:
            return False
        try:
            pt = wt.POINT()
            if not ctypes.windll.user32.GetCursorPos(ctypes.byref(pt)):
                return False
            x0, y0, x1, y1 = rect
            return x0 <= pt.x <= x1 and y0 <= pt.y <= y1
        except Exception:
            return False

    def _poll_hover(self):
        if not self._reading_mode:
            return
        self._hover_job = self.root.after(self.HOVER_POLL_MS, self._poll_hover)
        # 闲置隐身 / 老板键隐身：深度隐身，鼠标划过不显形
        if self.root.state() == "withdrawn" or self._boss_hidden or self._idle_hidden:
            return
        if self.root.grab_current() or self._dragging or self._dialog_open:
            return  # 菜单开着 / 拖动中 / 原生对话框：保持显形

        in_reader = self._cursor_inside_window()
        in_menu = self._cursor_in_menu()
        inside = in_reader or in_menu
        if self._menu_rect and not inside:
            # 光标已离开菜单和窗口：菜单矩形立即失效，
            # 否则菜单关闭后那片区域仍被当作"在菜单上"，导致离开窗口不隐身
            self._menu_rect = None
        if inside:
            if not self._hover_visible:
                if self._hide_job:
                    self.root.after_cancel(self._hide_job)
                    self._hide_job = None
                self._hover_visible = True
                self._shown_at = time.time()
                self.root.attributes("-alpha", self.HOVER_ALPHA_SHOWN)
                self._sync_input_layer(True)
            else:
                # 菜单关闭后把输入层恢复回来（拖动/右键要用）
                self._sync_input_layer(True)
        elif self._hover_visible and time.time() - self._shown_at >= self.MIN_SHOWN_SEC:
            self._layer_allowed = True      # 光标离开所有我方窗口：菜单已关，允许恢复输入层
            # 唤回后 3 秒强制显形期：让用户看到窗口回来了
            if time.time() < self._force_shown_until:
                return
            if not self._hide_job:
                self._hide_job = self.root.after(self.HIDE_DELAY_MS, self._hide_hover)

    def _hide_hover(self):
        self._hide_job = None
        if time.time() < self._force_shown_until:
            return
        if self._reading_mode and not self._cursor_inside_window() \
                and not self._cursor_in_menu() \
                and not self.root.grab_current() and not self._dragging \
                and not self._dialog_open:
            self._hover_visible = False
            self.root.attributes("-alpha", self.HOVER_ALPHA_HIDDEN)
            self._sync_input_layer(False)

    # ────────────────────────────────────
    #   输入层：色键透明窗口的透明区域不接收鼠标，用一层几乎不可见
    #   （alpha 0.01）的窗口覆盖其上，负责拖拽与右键
    # ────────────────────────────────────
    def _ensure_input_layer(self):
        w = getattr(self, "_input_layer", None)
        if w is not None:
            try:
                if w.winfo_exists():
                    return w
            except tk.TclError:
                pass
        w = tk.Toplevel(self.root)
        w.withdraw()
        w.overrideredirect(True)
        w.attributes("-topmost", True)
        w.attributes("-alpha", self.INPUT_LAYER_ALPHA)   # 视觉不可见，但命中测试有效
        try:
            w.attributes("-toolwindow", True)
        except tk.TclError:
            pass
        w.configure(bg="#000000", cursor="arrow")
        w.bind("<ButtonPress-1>", self._layer_drag_start)
        w.bind("<B1-Motion>", self._layer_drag_motion)
        w.bind("<ButtonRelease-1>", self._layer_drag_end)
        w.bind("<Button-3>", self._layer_right_click)
        # 点击/拖拽后键盘焦点会落到输入层（独立 Toplevel，bindtags 不经过主窗），
        # 必须把它用到的按键也绑全，否则 Esc/目录/打开文件在阅读模式下失效
        w.bind("<KeyPress>", self._on_key_press)
        w.bind("<Escape>", lambda e: self._on_boss_key())
        w.bind("<Control-l>", lambda e: self._show_toc())
        w.bind("<Control-o>", lambda e: self._on_open_txt())
        w.bind("<F2>", self._show_context_menu_center)
        self._input_layer = w
        return w

    def _sync_input_layer(self, show: bool):
        w = getattr(self, "_input_layer", None)
        if w is None:
            return
        if show and (self._dialog_open or not self._layer_allowed):
            return   # 目录/菜单打开时不显示输入层，避免盖住它们
        try:
            if show:
                x, y = self.root.winfo_rootx(), self.root.winfo_rooty()
                ww, hh = self.root.winfo_width(), self.root.winfo_height()
                if ww < 10 or hh < 10:
                    return
                w.geometry(f"{ww}x{hh}+{x}+{y}")
                if not self._layer_shown:
                    w.deiconify()
                    self._layer_shown = True
                # deiconify 后分层属性可能被重置：每次显示都复断言，防止变成不透明色块
                w.configure(bg="#000000")
                w.attributes("-alpha", self.INPUT_LAYER_ALPHA)
                w.attributes("-topmost", True)
                w.lift()
            else:
                w.withdraw()
                self._layer_shown = False
        except tk.TclError:
            pass

    def _layer_drag_start(self, event):
        # 右下角 18px 内按下 = 缩放窗口，其余区域 = 移动窗口
        rx, ry = self.root.winfo_rootx(), self.root.winfo_rooty()
        ww, hh = self.root.winfo_width(), self.root.winfo_height()
        if (rx + ww - event.x_root) <= 18 and (ry + hh - event.y_root) <= 18:
            self._resizing = True
            self._resize_w0, self._resize_h0 = ww, hh
            self._resize_x0, self._resize_y0 = event.x_root, event.y_root
            return
        self._dragging = True
        self._drag_x = event.x_root - self.root.winfo_x()
        self._drag_y = event.y_root - self.root.winfo_y()

    def _layer_drag_motion(self, event):
        if self._resizing:
            new_w = max(self.MIN_READING_WIDTH, self._resize_w0 + (event.x_root - self._resize_x0))
            if self._height_locked:
                new_h = self._height_locked      # 锁定高度：拖角只改宽度
            else:
                new_h = max(self.MIN_READING_HEIGHT, self._resize_h0 + (event.y_root - self._resize_y0))
            try:
                self.root.geometry(f"{new_w}x{new_h}")
                self._sync_input_layer(True)
            except tk.TclError:
                pass
            return
        if not self._dragging:
            return
        x = event.x_root - self._drag_x
        y = event.y_root - self._drag_y
        try:
            self.root.geometry(f"+{x}+{y}")
            self._sync_input_layer(True)
        except tk.TclError:
            pass

    def _layer_drag_end(self, _event=None):
        self._dragging = False
        if self._resizing:
            self._resizing = False
            self._schedule_save(400)   # 记住新尺寸

    def _layer_right_click(self, event):
        self._show_context_menu(event)

    def _cursor_inside_window(self) -> bool:
        """光标是否在窗口矩形内（全部用 Win32 物理像素，避免高 DPI 错位）。
        迟滞：进入判定用全矩形，离开判定用内缩矩形，杜绝边缘抖动"""
        try:
            pt = wt.POINT()
            if not ctypes.windll.user32.GetCursorPos(ctypes.byref(pt)):
                return self._hover_visible
            hwnd = ctypes.windll.user32.GetAncestor(self.root.winfo_id(), 2)  # GA_ROOT
            if not hwnd:
                return self._hover_visible
            rect = wt.RECT()
            if not ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                return self._hover_visible
            m = self.HOVER_MARGIN
            if self._hover_visible:
                return (rect.left + m <= pt.x <= rect.right - m
                        and rect.top + m <= pt.y <= rect.bottom - m)
            return rect.left <= pt.x <= rect.right and rect.top <= pt.y <= rect.bottom
        except Exception:
            return self._hover_visible

    # ── Toast 提示（无边框置顶小浮窗，不抢焦点） ──
    def _show_toast(self, text, ms=4000) -> bool:
        try:
            t = tk.Toplevel(self.root)
            t.overrideredirect(True)
            t.attributes("-topmost", True)
            t.attributes("-alpha", 0.95)
            w = min(max(len(text) * 13 + 60, 280), 720)
            h = 46
            sw = self.root.winfo_screenwidth()
            sh = self.root.winfo_screenheight()
            t.geometry(f"{w}x{h}+{(sw - w) // 2}+{sh - h - 90}")
            tk.Label(t, text=text, bg="#222222", fg="#EEEEEE",
                     font=("Microsoft YaHei", 10), padx=14, pady=8).pack()
            # 仅当主窗可见时归还焦点；隐身/隐藏状态下绝不抢系统焦点
            if not self._boss_hidden and self.root.state() != "withdrawn":
                self.root.focus_set()

            def fade(step=0):
                try:
                    alphas = (0.95, 0.6, 0.3)
                    if step < 3:
                        t.attributes("-alpha", alphas[step])
                        t.after(180, lambda: fade(step + 1))
                    else:
                        t.destroy()
                except tk.TclError:
                    pass

            t.after(ms, fade)
            return True
        except tk.TclError:
            return False

    # ────────────────────────────────────
    #            拖动窗口（无标题栏时）
    # ────────────────────────────────────
    def _on_drag_start(self, event):
        self._dragging = True
        self._drag_x = event.x
        self._drag_y = event.y

    def _on_drag_motion(self, event):
        x = self.root.winfo_x() + (event.x - self._drag_x)
        y = self.root.winfo_y() + (event.y - self._drag_y)
        self.root.geometry(f"+{x}+{y}")
        self._sync_input_layer(True)

    def _on_drag_end(self, _event=None):
        self._dragging = False

    def _rebuild_layout(self):
        """将所有控件按正确顺序重新 pack"""
        for w in (self.toolbar, self.lbl_title, self.text_frame,
                  self.nav_bar, self.status_bar):
            w.pack_forget()
        self.status_bar.pack(fill=X, side=BOTTOM)
        self.toolbar.pack(fill=X)
        self.lbl_title.pack(fill=X)
        self.text_frame.pack(fill=BOTH, expand=True, padx=4, pady=2)
        self.nav_bar.pack(fill=X)
        self.scrollbar.pack(side=RIGHT, fill=Y, before=self.text)

    def _set_opacity(self, pct: int):
        if self._reading_mode:
            self._show_toast("阅读模式下显隐由鼠标悬停自动控制")
            return
        self._opacity = pct
        self.root.attributes("-alpha", pct / 100.0)
        self.var_status.set(f"窗口透明度: {pct}%")
        self._schedule_save(500)

    def _on_topmost_changed(self):
        if not self._reading_mode:
            self.root.attributes("-topmost", self.var_topmost.get())
        self._schedule_save(500)

    def _toggle_toolbar(self):
        """显示/隐藏顶部工具栏"""
        if self._reading_mode:
            self._show_toast("阅读模式下工具栏不可用，退出阅读模式后再设置")
            return
        if self._toolbar_visible:
            self.toolbar.pack_forget()
            self._toolbar_visible = False
            self.var_status.set("工具栏已隐藏 — 右键菜单可恢复")
        else:
            # 重新 pack 到最顶部
            self.toolbar.pack(fill=X, before=self.lbl_title)
            self._toolbar_visible = True
            self.var_status.set("工具栏已显示")

    # ────────────────────────────────────
    #          老板键（窗口内 Esc）
    # ────────────────────────────────────
    # ────────────────────────────────────
    #       闲置隐身（长时间未滚动阅读 → 深度隐身）
    # ────────────────────────────────────
    def _idle_reset(self, keep_reading: bool = False):
        """重置闲置计时。keep_reading=True 表示已处于「阅读中」，仅重置闲置起点"""
        self._idle_epoch = time.time()
        if not keep_reading:
            self._idle_reading = False
            self._idle_scroll_acc = 0.0
        self._idle_last_wheel = 0.0

    def _idle_on_wheel(self):
        """每次滚动调用：刷新闲置计时（任何滚动都推迟隐身）

        注意：闲置计时起点必须无条件刷新。曾写成「达到滚动门槛才刷新」，
        导致断续阅读（间隔>1s 使累计清零）永远达不到门槛，计时起点一直停在
        进入阅读模式的时刻，于是读得再勤也会在 2 分钟后隐身。
        门槛现在只用于标记 _idle_reading，不参与隐身判定。
        """
        if not self._reading_mode:
            return
        now = time.time()

        # 隐身状态下滚动 = 明确的阅读意图 → 直接唤回
        if self._idle_hidden:
            self._idle_wake()
            try:
                self.root.attributes("-alpha", self.HOVER_ALPHA_SHOWN)
                self._hover_visible = True
                self._shown_at = now
                self._sync_input_layer(True)
            except tk.TclError:
                pass

        self._idle_epoch = now          # 无条件刷新：只要在滚就不会隐身
        gate = int(self.var_idle_gate.get())
        if gate <= 0:
            self._idle_reading = True
            self._idle_last_wheel = now
            return
        if now - self._idle_last_wheel <= self.IDLE_SCROLL_GAP_SEC:
            self._idle_scroll_acc += now - self._idle_last_wheel
        else:
            self._idle_scroll_acc = 0.0
        self._idle_last_wheel = now
        if self._idle_scroll_acc >= gate:
            self._idle_reading = True

    def _idle_tick(self):
        """每秒检查一次：闲置到期且仍无滚动 → 深度隐身"""
        if not self._exiting:
            try:
                self.root.after(1000, self._idle_tick)
            except tk.TclError:
                pass
        try:
            if not self._reading_mode or self._boss_hidden or self._idle_hidden:
                return
            if self._dialog_open or self._dragging or self.root.grab_current():
                return
            minutes = int(self.var_idle_minutes.get())
            if minutes <= 0:
                return
            if time.time() - self._idle_epoch >= minutes * 60:
                self._idle_hide_now()
        except Exception:
            pass

    def _idle_hide_now(self):
        """闲置隐身：完全透明，悬停不再显形，仅 Esc / Ctrl+Shift+V 可唤回"""
        self._idle_hidden = True
        self._hover_visible = False
        try:
            if self._hide_job:
                self.root.after_cancel(self._hide_job)
                self._hide_job = None
            self.root.attributes("-alpha", 0.0)
            self._sync_input_layer(False)
        except tk.TclError:
            pass

    def _idle_wake(self):
        """从闲置隐身唤回：清状态并重新开始计门槛"""
        self._idle_hidden = False
        self._idle_reset()

    def _on_boss_key(self):
        """老板键：普通模式=整窗隐藏；阅读模式=完全透明（挂起悬停显隐）"""
        if self._hide_job:
            self.root.after_cancel(self._hide_job)
            self._hide_job = None
        if self.root.state() == "withdrawn":
            self.root.deiconify()
            self._boss_hidden = False
            self._apply_reading_appearance()
        elif self._boss_hidden:
            self._boss_hidden = False
            self.root.attributes("-alpha", self.HOVER_ALPHA_SHOWN)
            self._hover_visible = True
            self._shown_at = time.time()
        elif self._idle_hidden:
            self._idle_wake()
            self.root.attributes("-alpha", self.HOVER_ALPHA_SHOWN)
            self._hover_visible = True
            self._shown_at = time.time()
            self._sync_input_layer(True)
        elif self._reading_mode:
            self._boss_hidden = True
            self.root.attributes("-alpha", 0.0)
            self._sync_input_layer(False)
        else:
            self.root.withdraw()

    # ────────────────────────────────────
    #       滚轮接管（Win32 低级鼠标钩子）
    # ────────────────────────────────────
    def _setup_wheel_hook(self):
        """用 WH_MOUSE_LL 钩子接管滚轮：指针落在本窗口矩形内时由阅读器处理并
        吞掉事件，背景窗口（浏览器/IDE）永远收不到——彻底解决"滚两下就滚到
        背景网页"的问题。Tk 自身的 <MouseWheel> 绑定保留作兜底。"""
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        WH_MOUSE_LL = 14
        WM_MOUSEWHEEL = 0x020A
        self._wheel_queue: queue.Queue = queue.Queue()
        self._wheel_rect = None
        self._wheel_hook = None
        self._wheel_active = True    # 主线程维护：钩子线程只读

        class MSLLHOOKSTRUCT(ctypes.Structure):
            _fields_ = [
                ("pt", wt.POINT),
                ("mouseData", wt.DWORD),
                ("flags", wt.DWORD),
                ("time", wt.DWORD),
                ("dwExtraInfo", ctypes.c_void_p),
            ]

        HOOKPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, wt.WPARAM, wt.LPARAM)
        # 必须声明签名：64 位下 lParam 超出 c_int 会抛 OverflowError，
        # 导致钩子回调中途异常、滚轮事件丢失
        user32.CallNextHookEx.argtypes = [ctypes.c_void_p, ctypes.c_int, wt.WPARAM, wt.LPARAM]
        user32.CallNextHookEx.restype = ctypes.c_ssize_t

        def _pass_through(n_code, w_param, l_param):
            return user32.CallNextHookEx(None, n_code, w_param, l_param)

        def _hook(n_code, w_param, l_param):
            try:
                if n_code >= 0 and w_param == WM_MOUSEWHEEL:
                    info = ctypes.cast(l_param, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                    rect = self._wheel_rect
                    # 目录/对话框打开时让行：否则事件会被吞掉作用到背后正文，
                    # 目录自己的 Listbox 反而滚不动
                    if rect and self._wheel_active and not self._dialog_open:
                        x, y = info.pt.x, info.pt.y
                        if rect[0] <= x <= rect[1] and rect[2] <= y <= rect[3]:
                            delta = ctypes.c_short((info.mouseData >> 16) & 0xFFFF).value
                            self._wheel_queue.put(delta)
                            return 1        # 吞掉：背景窗口收不到
                elif n_code >= 0 and w_param in (0x0201, 0x0204, 0x020A, 0x020B):
                    # 左键/右键按下：菜单开着且点在菜单外 → 关闭菜单
                    # （Tk 的 Menu.post() 不设 grab，点窗口外的事件到不了 Tk）
                    if self._menu_rect:
                        info = ctypes.cast(l_param, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                        x, y = info.pt.x, info.pt.y
                        mx0, my0, mx1, my1 = self._menu_rect
                        if not (mx0 <= x <= mx1 and my0 <= y <= my1):
                            self._wheel_queue.put("UNPOST_MENU")
            except Exception:
                pass
            return _pass_through(n_code, w_param, l_param)

        self._wheel_proc = HOOKPROC(_hook)   # 必须保持引用，否则回调被回收

        def listen():
            # 低级钩子的 hMod 必须是 NULL（传 exe 句柄会失败：ERROR_MOD_NOT_FOUND 126）
            user32.SetWindowsHookExW.argtypes = [
                ctypes.c_int, HOOKPROC, ctypes.c_void_p, wt.DWORD
            ]
            user32.SetWindowsHookExW.restype = ctypes.c_void_p
            self._wheel_hook = user32.SetWindowsHookExW(WH_MOUSE_LL, self._wheel_proc, None, 0)
            if not self._wheel_hook:
                return   # 安装失败：Tk 绑定兜底继续可用
            msg = wt.MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))

        threading.Thread(target=listen, daemon=True).start()
        self._poll_wheel()

    def _target_visible(self) -> bool:
        """钩子线程用：窗口是否应接管滚轮"""
        try:
            if self._exiting or self.root.state() == "withdrawn":
                return False
            if self._reading_mode and (self._boss_hidden or self._idle_hidden):
                return False
            return True
        except Exception:
            return False

    def _refresh_wheel_rect(self):
        """主线程刷新窗口屏幕矩形（物理像素），供钩子线程快速判断"""
        try:
            hwnd = ctypes.windll.user32.GetAncestor(self.root.winfo_id(), 2)
            if not hwnd:
                self._wheel_rect = None
                return
            r = wt.RECT()
            if ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(r)):
                self._wheel_rect = (r.left, r.right, r.top, r.bottom)
            else:
                self._wheel_rect = None
        except Exception:
            self._wheel_rect = None

    def _poll_wheel(self):
        """主线程消费滚轮队列（Tk 操作必须在主线程）"""
        self._refresh_wheel_rect()
        # 在主线程计算"是否应接管滚轮"：钩子线程里严禁调用 Tk API
        try:
            self._wheel_active = (
                not self._exiting
                and self.root.state() != "withdrawn"
                and not (self._reading_mode and (self._boss_hidden or self._idle_hidden))
            )
        except tk.TclError:
            self._wheel_active = False
        try:
            while True:
                item = self._wheel_queue.get_nowait()
                if item == "UNPOST_MENU":
                    self._close_menu()
                else:
                    self._apply_wheel(item)
        except queue.Empty:
            pass
        except Exception:
            pass
        if not self._exiting:
            try:
                self.root.after(60, self._poll_wheel)
            except tk.TclError:
                pass

    def _cancel_restore_jobs(self):
        """取消启动恢复的滚动确认任务（用户一旦自己滚动/换书就不能再拽回去）"""
        for job in getattr(self, "_restore_jobs", None) or []:
            try:
                self.root.after_cancel(job)
            except tk.TclError:
                pass
        self._restore_jobs = []
        self._pending_scroll = None

    def _on_idle_setting_changed(self):
        """闲置隐身设置变更：立刻重算计时起点，避免用旧设置误隐身"""
        self._idle_reset(keep_reading=self._idle_reading)
        mins = int(self.var_idle_minutes.get())
        gate = int(self.var_idle_gate.get())
        if mins <= 0:
            self.var_status.set("闲置隐身：已关闭")
        elif gate <= 0:
            self.var_status.set(f"闲置隐身：{mins} 分钟没滚动就隐身")
        else:
            self.var_status.set(
                f"闲置隐身：连续滚动 {gate} 秒后开始计时，{mins} 分钟没滚就隐身"
            )
        self._schedule_save(400)

    def _on_scroll_speed_changed(self):
        self.var_status.set(f"滚轮速度: {self.var_scroll_speed.get()}%")
        self._show_toast(f"滚轮速度已设为 {self.var_scroll_speed.get()}%")
        self._schedule_save(400)

    def _apply_wheel(self, delta: int):
        """把滚轮增量落到正文（平滑滚动 + 章底续章）"""
        if not delta:
            return
        self._idle_on_wheel()
        self._cancel_restore_jobs()
        speed = max(10, min(300, int(self.var_scroll_speed.get()))) / 100.0
        steps = (-delta / 40.0) * speed
        self._scroll_pending += steps
        if self._smooth_job is None:
            self._smooth_job = self.root.after(16, self._smooth_scroll_tick)
        self._schedule_save(1500)

    # ────────────────────────────────────
    #        窗口样式安全封装
    # ────────────────────────────────────
    def _set_overrideredirect(self, on: bool):
        """安全设置无边框：直接走 Tk 原生命令。
        ttkbootstrap 的包装在设置时仍解析返回值，Tk 某些状态下返回空会抛
        TclError: expected boolean value but got "None" """
        try:
            self.root.tk.call("wm", "overrideredirect", self.root._w, 1 if on else 0)
        except tk.TclError:
            pass

    def _cancel_pending(self):
        """退出前取消所有待执行的 after 任务，避免销毁后回调报 invalid command name"""
        for attr in ("_save_job", "_hover_job", "_hide_job", "_smooth_job"):
            job = getattr(self, attr, None)
            if job:
                try:
                    self.root.after_cancel(job)
                except tk.TclError:
                    pass
                setattr(self, attr, None)
        for job in getattr(self, "_restore_jobs", None) or []:
            try:
                self.root.after_cancel(job)
            except tk.TclError:
                pass
        self._restore_jobs = []

    def _safe_exit(self):
        """Shift+Ctrl+X：保存进度后立刻退出（一段式，不弹确认）"""
        if self._exiting:
            return
        self._exiting = True
        self._save_settings_sync()
        self._cancel_pending()
        try:
            self.root.destroy()
        except tk.TclError:
            pass

    # ────────────────────────────────────
    #              字体应用
    # ────────────────────────────────────
    def _apply_font(self, *_args):
        family = self.var_font_family.get()
        size = self.var_font_size.get()
        spacing = self.var_line_spacing.get()
        # 两种模式使用完全相同的字号/字重，避免切换时视觉跳变
        # spacing3 与 spacing2 保持一致：段落边界间距(spacing3+spacing1)与段内折行间距相同，
        # 否则段落交界处会比段内行距更紧，看起来行距不均匀
        weight = "bold" if self.var_font_bold.get() else "normal"
        self.text.config(font=(family, size, weight), spacing2=spacing, spacing3=spacing)
        self._configure_tags()
        self._reset_scroll_target()
        self._schedule_save(800)

    def _configure_tags(self):
        """章节标题样式：比正文大 2px 且加粗居中，滚动时章节边界一眼可辨"""
        family = self.var_font_family.get()
        size = self.var_font_size.get()
        try:
            self.text.tag_configure(
                "chapter",
                font=(family, max(size + 2, 10), "bold"),
                justify="center",
                spacing1=16,
                spacing2=0,
                spacing3=12,
            )
        except tk.TclError:
            pass

    def _on_root_configure(self, event=None):
        """窗口被拖拽缩放时自适应：小尺寸自动收起底部栏、收紧内边距"""
        if event is not None and event.widget is not self.root:
            return
        try:
            h = self.root.winfo_height()
        except tk.TclError:
            return
        if self._reading_mode:
            self._apply_compact_padding(h)
            return
        self._apply_compact_padding(h)
        # 高度不足时收起翻页栏与状态栏，把空间让给正文
        if h <= 60 and self._bottom_visible:
            self.nav_bar.pack_forget()
            self.status_bar.pack_forget()
            self._bottom_visible = False
        elif h > 60 and not self._bottom_visible:
            self.nav_bar.pack(fill=X, after=self.text_frame)
            self.status_bar.pack(fill=X, side=BOTTOM)
            self._bottom_visible = True

    def _apply_compact_padding(self, hh: int = None):
        """窗口高度很小时收紧内边距，否则 20px 的 pady 会把仅有的行挤掉"""
        try:
            h = hh if hh is not None else self.root.winfo_height()
            base_sp = int(self.var_line_spacing.get())
            if h <= 40:
                # 单行条：行距必须压到 0，否则一行都放不下（文字会被裁没）
                self.text.config(padx=6, pady=1, spacing2=0, spacing3=0)
                self.text_frame.pack_configure(padx=1, pady=0)
            elif h <= 60:
                sp = min(base_sp, 2)
                self.text.config(padx=6, pady=1, spacing2=sp, spacing3=sp)
                self.text_frame.pack_configure(padx=1, pady=0)
            elif h <= 120:
                sp = min(base_sp, 4)
                self.text.config(padx=10, pady=4, spacing2=sp, spacing3=sp)
                self.text_frame.pack_configure(padx=2, pady=1)
            else:
                self.text.config(padx=16, pady=10, spacing2=base_sp, spacing3=base_sp)
                self.text_frame.pack_configure(padx=4, pady=2)
        except tk.TclError:
            pass

    def _set_window_size(self, ww: int, hh: int, lock_height: bool = False):
        """设置窗口尺寸。lock_height=True 时只锁定高度，宽度仍可自由拖拽"""
        try:
            if lock_height:
                # 宽度保持用户当前拖出来的值，只改高度
                cur_w = max(self.root.winfo_width(), self.MIN_READING_WIDTH)
                ww = cur_w
                self._height_locked = hh
                # resizable(width=True, height=False)：系统拖边框只能改宽，高度钉死
                self.root.resizable(True, False)
                # 阅读模式无边框，resizable 不生效，用 min/max 夹死高度
                self.root.minsize(self.MIN_READING_WIDTH, hh)
                try:
                    self.root.maxsize(self.root.winfo_screenwidth(), hh)
                except tk.TclError:
                    pass
            else:
                self._height_locked = None
                self.root.resizable(True, True)
                self.root.minsize(
                    self.MIN_READING_WIDTH if self._reading_mode else 180,
                    self.MIN_READING_HEIGHT if self._reading_mode else 80,
                )
                try:
                    self.root.maxsize(self.root.winfo_screenwidth(),
                                      self.root.winfo_screenheight())
                except tk.TclError:
                    pass
            self.root.geometry(f"{ww}x{hh}")
            self.root.update_idletasks()
            self._apply_compact_padding(hh)
            self._sync_input_layer(True)
            self._schedule_save(400)
        except tk.TclError:
            pass

    def _unlock_height(self):
        """解除高度锁定，恢复宽高都可自由缩放"""
        self._height_locked = None
        try:
            self.root.resizable(True, True)
            self.root.minsize(
                self.MIN_READING_WIDTH if self._reading_mode else 180,
                self.MIN_READING_HEIGHT if self._reading_mode else 80,
            )
            self.root.maxsize(self.root.winfo_screenwidth(),
                              self.root.winfo_screenheight())
        except tk.TclError:
            pass
        self.var_status.set("已解除高度锁定，可自由缩放")
        self._schedule_save(400)

    def _reset_scroll_target(self):
        """布局/内容变化后清空待滚动量，避免用旧坐标步进"""
        self._scroll_pending = 0.0

    # ────────────────────────────────────
    #             内容展示
    # ────────────────────────────────────
    def _display(self, title: str, content: str):
        self._cancel_restore_jobs()
        self._stop_smooth_scroll()
        # 标题已作为加粗首行写入正文，标签不再重复显示（否则同屏两份标题）
        self.lbl_title.config(text="")

        self.text.config(state=tk.NORMAL)
        self.text.delete("1.0", tk.END)

        self._insert_chapter_title(title)
        self.text.insert(tk.END, "\n")

        for line in content.split("\n"):
            line = line.strip()
            if line:
                self.text.insert(tk.END, "　　" + line + "\n")

        self.text.config(state=tk.DISABLED)
        self.text.yview_moveto(0)
        self._schedule_save(600)

    # ────────────────────────────────────
    #             网页抓取
    # ────────────────────────────────────
    def _ask_captcha(self, image_bytes, message):
        """抓取线程调用：切到主线程弹验证码框，阻塞到用户作答。

        返回输入的验证码；"" 表示换一张；None 表示取消。
        """
        result = {"code": None}
        done = threading.Event()

        def _finish(code):
            if not done.is_set():
                result["code"] = code
                done.set()

        def _show():
            if self._exiting:
                _finish(None)
                return
            self._dialog_open = True
            self._sync_input_layer(False)
            try:
                CaptchaDialog(self.root, image_bytes, message, on_done=_finish,
                              on_close=lambda: setattr(self, "_dialog_open", False))
            except tk.TclError:
                self._dialog_open = False
                _finish(None)

        try:
            self.root.after(0, _show)
        except (RuntimeError, tk.TclError):
            # 主线程已不在事件循环里（程序正在退出）：按取消处理，别让抓取线程卡死
            return None
        done.wait()
        return result["code"]

    def _ui_call(self, fn):
        """把回调送到主线程。

        注意：从工作线程调 root.after 注册的回调，在事件循环没跑时既不执行、也不报错，
        所以不能只靠 try/except 兜底——必须先判断事件循环是否在跑。
        """
        if not getattr(self, "_mainloop_running", False):
            try:
                fn()
            except Exception:
                pass
            return
        try:
            self.root.after(0, fn)
        except (RuntimeError, tk.TclError):
            try:
                fn()
            except Exception:
                pass

    def _target_url(self):
        """当前要处理的网址（网页模式的当前地址，或网址栏里填的）"""
        url = (self.current_url or self.var_url.get() or "").strip()
        if url and not url.startswith(("http://", "https://")):
            url = "https://" + url
        return url

    def _on_browser_open(self):
        url = self._target_url()
        if not url:
            self._show_toast("先在网址栏填上网址")
            return
        try:
            BrowserBridge.open_visible(url)
        except Exception as e:
            self._show_toast("打不开浏览器：" + str(e)[:50], ms=6000)
            return
        self.var_status.set("已用浏览器打开：过完验证码/等页面出来，再点「从浏览器取回正文」")
        self._show_toast("在浏览器里过验证码，然后回来点「从浏览器取回正文」", ms=6000)

    def _on_browser_fetch(self):
        url = self._target_url()
        if not url:
            self._show_toast("先在网址栏填上网址")
            return
        self.var_status.set("正在用浏览器取正文…")
        self._show_toast("正在取…（首次可能要几秒）", ms=4000)

        def _do():
            try:
                # 注意：绝对不要在这里关浏览器。会话 Cookie 只存在浏览器的内存里，
                # 关掉就没了，服务器会重新认为需要验证码。
                result = BrowserBridge.fetch_chapter(url)
                self._ui_call(lambda: self._on_browser_done(url, result, None))
            except Exception as err:
                msg = str(err)
                self._ui_call(lambda: self._on_browser_done(url, None, msg))

        threading.Thread(target=_do, daemon=True).start()

    def _on_browser_done(self, url, result, err):
        if err:
            self.var_status.set("浏览器取正文失败")
            self._show_toast("取正文失败：" + err[:70], ms=8000)
            return
        self.is_web_mode = True
        self.txt_book = None
        self.history.clear()
        self.current_url = url
        self.var_url.set(url)
        self.next_url = result.get("next_url")
        self._browser_mode = True          # 续章也走浏览器
        self._display(result["title"], result["content"])
        self.var_page_info.set("")
        self.btn_prev.config(state=tk.NORMAL if self.history else tk.DISABLED)
        self.btn_next.config(state=tk.NORMAL if self.next_url else tk.DISABLED)
        self.var_status.set("已用浏览器取回: %s（%d 字）" % (result["title"], len(result["content"])))
        self._schedule_save(600)

    def _on_open_rules(self):
        """打开规则文件（不存在就先写一份带示例的模板）"""
        path = BookRules.ensure_file()
        try:
            os.startfile(path)          # Windows：用默认编辑器打开
        except Exception:
            self._show_toast("规则文件在：" + path, ms=8000)
            return
        self.var_status.set("已打开书源规则文件，改完点「重新加载规则」")

    def _on_reload_rules(self):
        rules = BookRules.load()
        self.var_status.set("已重新加载 %d 条书源规则" % len(rules))
        self._show_toast("书源规则 %d 条（改完无需重启）" % len(rules), ms=4000)

    def _on_set_flare(self):
        cur = WebFetcher.flare_url()
        val = simpledialog.askstring(
            "FlareSolverr 地址（可留空关闭）",
            "填 FlareSolverr 服务地址，例如 http://127.0.0.1:8191\n"
            "它是独立进程，内部用真浏览器处理验证码/挑战，阅读器只是调用它。\n"
            "留空表示不用。",
            initialvalue=cur, parent=self.root,
        )
        if val is None:
            return
        WebFetcher._flare_url_setting = val.strip()
        self.var_status.set("FlareSolverr：" + (WebFetcher._flare_url_setting or "未启用"))
        self._schedule_save(400)

    def _on_import_cookies(self):
        """把本机浏览器里该站已保存的 Cookie 导入会话。

        适用于「浏览器里已经通过验证」的站点：不搬浏览器内核，只读它的 Cookie 库，
        导入后直接点抓取即可，不必再输验证码。
        """
        url = (self.current_url or self.var_url.get() or "").strip()
        if not url:
            self._show_toast("先在网址栏填上网址，再导入 Cookie")
            return
        if not url.startswith(("http://", "https://")):
            url = "https://" + url
        host = urlparse(url).netloc
        if not host:
            self._show_toast("网址解析不出域名")
            return
        self.var_status.set("正在从浏览器读取 Cookie…")

        def _do():
            try:
                n, browser = WebFetcher.import_browser_cookies(host)
                self._ui_call(lambda: self._on_cookies_imported(n, browser, ""))
            except Exception as err:
                msg = str(err)
                self._ui_call(lambda: self._on_cookies_imported(0, "", msg))

        threading.Thread(target=_do, daemon=True).start()

    def _on_paste_cookies(self):
        """弹出粘贴框，把浏览器里复制的 Cookie 写进会话"""
        url = (self.current_url or self.var_url.get() or "").strip()
        if not url:
            self._show_toast("先在网址栏填上网址")
            return
        if not url.startswith(("http://", "https://")):
            url = "https://" + url
        host = urlparse(url).netloc
        if not host:
            self._show_toast("网址解析不出域名")
            return

        self._dialog_open = True
        self._sync_input_layer(False)
        try:
            CookiePasteDialog(self.root, host, on_done=lambda v: self._on_cookies_pasted(v, host))
        except tk.TclError:
            self._dialog_open = False

    def _on_cookies_pasted(self, text, host: str):
        self._dialog_open = False
        if text is None:
            self.var_status.set("已取消粘贴 Cookie")
            return
        pairs = WebFetcher.parse_cookie_header(text)
        if not pairs:
            self._show_toast("没识别到 Cookie，请确认复制的是 Cookie 那一行", ms=5000)
            return
        n = WebFetcher.apply_cookies(pairs, host)
        self.var_status.set("已粘贴 %d 个 Cookie，请重新点「抓取」" % n)
        self._show_toast("已粘贴 %d 个 Cookie，现在点「抓取」" % n, ms=5000)

    def _on_cookies_imported(self, count: int, browser: str, err: str):
        if err:
            self.var_status.set("导入 Cookie 失败")
            self._show_toast("导入失败：" + err[:60], ms=6000)
            return
        self.var_status.set("已从 %s 导入 %d 个 Cookie，请重新点「抓取」" % (browser, count))
        self._show_toast("已从 %s 导入 %d 个 Cookie，现在点「抓取」" % (browser, count), ms=6000)

    def _on_fetch(self):
        url = self.var_url.get().strip()
        if not url:
            self.var_status.set("请输入网址")
            return
        if not url.startswith(("http://", "https://")):
            url = "https://" + url
            self.var_url.set(url)
        if self._fetching or self._auto_loading:
            return

        self._browser_mode = False        # 手动抓取时退出浏览器模式
        # 书源先不动：抓取失败时不能把正在读的书丢掉（否则保存下来的 book 是空的）。
        # 真正切换成网页模式放到 _on_fetch_done 里，抓成功才切。
        self._fetching = True
        self.btn_fetch.config(state=tk.DISABLED)
        self.var_status.set(f"正在抓取: {url} ...")

        def _do():
            try:
                result = WebFetcher.fetch(url, ask_captcha=self._ask_captcha)
                self.root.after(0, lambda: self._on_fetch_done(url, result))
            except Exception as err:
                msg = str(err)
                self.root.after(0, lambda: self._on_fetch_error(msg))

        threading.Thread(target=_do, daemon=True).start()

    def _on_fetch_done(self, url: str, result: dict, append: bool = False):
        self._fetching = False
        self._auto_loading = False
        self.btn_fetch.config(state=tk.NORMAL)

        if append:
            # 自动续章：追加而不重置视图（抓取期间切换了书源则丢弃过期回调）
            if not self.is_web_mode:
                return
            self.history.append(self.current_url)
            self.current_url = url
            self.next_url = result.get("next_url")
            self.var_url.set(url)
            self._append_chapter(result["title"], result["content"])
            self.var_status.set(f"已续章: {result['title']}")
            self._schedule_save(600)
            return

        # 抓成功了才真正切成网页模式（_on_fetch 不再提前清空书源，避免抓取失败丢书）
        self.is_web_mode = True
        self.txt_book = None
        self.history = []

        self.current_url = url
        self.next_url = result.get("next_url")

        self._display(result["title"], result["content"])

        self.btn_prev.config(state=tk.NORMAL if self.history else tk.DISABLED)
        self.btn_next.config(state=tk.NORMAL if self.next_url else tk.DISABLED)
        self.var_page_info.set("")
        if result.get("via_rule"):
            self.var_status.set(f"已按书源规则「{result['via_rule']}」抓取: {result['title']}")
        else:
            self.var_status.set(f"已加载: {result['title']}")

        # 网页恢复：抓取完成后应用上次的滚动位置
        if self._pending_restore_scroll is not None:
            scroll = self._pending_restore_scroll
            self._pending_restore_scroll = None
            self._restore_scroll(scroll)
            self.var_status.set(f"已恢复上次阅读：{result['title']}")
        self._schedule_save(600)

    def _on_fetch_error(self, msg: str):
        self._fetching = False
        self._auto_loading = False
        self.btn_fetch.config(state=tk.NORMAL)
        self.var_status.set(f"抓取失败: {msg}")
        messagebox.showerror("抓取失败", f"无法获取页面内容：\n{msg}")

    # ────────────────────────────────────
    #             TXT 文件
    # ────────────────────────────────────
    def _on_open_txt(self):
        self._dialog_open = True
        try:
            paths = filedialog.askopenfilenames(
                title="打开文档（网页文件可多选，按文件名顺序拼接，适合分页章节）",
                filetypes=[("文本与网页", "*.txt *.html *.htm"),
                           ("文本文件", "*.txt"),
                           ("网页文件", "*.html *.htm"),
                           ("所有文件", "*.*")],
            )
        finally:
            self._dialog_open = False
        paths = list(paths or [])
        if not paths:
            return
        web_paths = [p for p in paths if p.lower().endswith((".html", ".htm"))]
        if web_paths:
            self._open_local_pages(web_paths)
            return
        filepath = paths[0]
        try:
            self.txt_book = TxtBook(filepath)
            self.is_web_mode = False
            self.next_url = None
            self.history.clear()
            self._show_txt_page()
            self.var_status.set(
                f"已加载: {os.path.basename(filepath)} ({self.txt_book.total} 章/页)"
            )
        except Exception as e:
            messagebox.showerror("打开失败", f"无法读取文件：\n{e}")

    def _open_local_pages(self, paths):
        """打开浏览器另存的网页文件（可多个），合并成一篇来读。

        用途：有些站点必须在浏览器里才给正文（验证码 / 过渡页 / 会话不保持），
        那就用浏览器另存为，再交给阅读器——照样能透明悬浮、隐身、调字体。
        """
        try:
            # 按文件名里的数字自然排序，保证分页顺序（如 -2 在 -3 之前）
            paths = sorted(paths, key=lambda p: [
                int(t) if t.isdigit() else t.lower()
                for t in re.split(r"(\d+)", os.path.basename(p))])
            titles, parts = [], []
            for path in paths:
                raw = open(path, "rb").read()
                soup = BeautifulSoup(WebFetcher.decode_bytes(raw), "lxml")
                for tag in soup(["script", "style", "nav", "header", "footer", "aside", "form"]):
                    tag.decompose()
                titles.append(WebFetcher._extract_title(soup))
                parts.append(WebFetcher._extract_content(soup))

            title = next((t for t in titles if t and t != "未知标题"), "本地网页")
            content = WebFetcher.clean_text("\n".join(p for p in parts if p))
            self.txt_book = None
            self.is_web_mode = True
            self.next_url = None
            self.history.clear()
            self.current_url = ""
            self.var_url.set("")
            self._display(title, content)
            self.var_page_info.set("")
            self.var_status.set("已打开 %d 个网页文件: %s（%d 字）" % (
                len(paths), os.path.basename(paths[0]), len(content)))
            self._schedule_save(600)
        except Exception as e:
            messagebox.showerror("打开失败", f"无法读取网页文件：\n{e}")

    def _show_txt_page(self):
        if not self.txt_book:
            return
        title, content = self.txt_book.current()
        self._display(title, content)
        self.btn_prev.config(state=tk.NORMAL if self.txt_book.has_prev() else tk.DISABLED)
        self.btn_next.config(state=tk.NORMAL if self.txt_book.has_next() else tk.DISABLED)
        self.var_page_info.set(f"{self.txt_book.current_index + 1} / {self.txt_book.total}")

    # ────────────────────────────────────
    #              目录 / 章节选择
    # ────────────────────────────────────
    def _show_toc(self):
        """弹出章节目录，双击（或回车）跳转"""
        if self.is_web_mode or not self.txt_book:
            self._show_toast("目录仅对 TXT 文件有效（网页模式无固定章节结构）")
            return

        win = getattr(self, "_toc_win", None)
        if win is not None:
            try:
                if win.winfo_exists():
                    win.lift()
                    win.focus_force()
                    return
            except tk.TclError:
                pass

        self._dialog_open = True
        self._sync_input_layer(False)
        win = tk.Toplevel(self.root)
        self._toc_win = win
        win.title(f"目录 · {self.txt_book.total} 章")
        win.configure(bg="#FFFFFF")
        win.attributes("-topmost", True)
        # 关键：Toplevel 可能继承主窗的 alpha / 色键（阅读模式下主窗 alpha 很低），
        # 那样目录会变成几乎看不见或整窗被抠空——这里强制复位
        try:
            win.attributes("-alpha", 1.0)
        except tk.TclError:
            pass
        try:
            win.attributes("-transparentcolor", "")
        except tk.TclError:
            try:
                win.attributes("-transparentcolor", "#010203")
            except tk.TclError:
                pass
        w, h = 440, 580
        x = self.root.winfo_rootx() + (self.root.winfo_width() - w) // 2
        y = self.root.winfo_rooty() + (self.root.winfo_height() - h) // 2
        win.geometry(f"{w}x{h}+{max(x, 0)}+{max(y, 0)}")

        # 顶部提示条
        head = tk.Label(
            win, text="双击跳转 · Esc 关闭 · 当前章节已高亮",
            bg="#F5F5F5", fg="#666666", anchor=W, padx=10, pady=6,
            font=("Microsoft YaHei", 9),
        )
        head.pack(fill=X)

        body = tk.Frame(win, bg="#FFFFFF")
        body.pack(fill=BOTH, expand=True, padx=6, pady=(4, 8))
        sb = ttk.Scrollbar(body, bootstyle="round")
        sb.pack(side=RIGHT, fill=Y)
        lb = tk.Listbox(
            body, yscrollcommand=sb.set, font=("Microsoft YaHei", 10),
            activestyle="none", selectbackground="#B3D9FF",
            selectforeground="#000000", bd=0, highlightthickness=0,
            exportselection=False, fg="#1F1F1F", bg="#FFFFFF",
            selectborderwidth=0,
        )
        lb.pack(side=LEFT, fill=BOTH, expand=True)
        sb.config(command=lb.yview)

        for i, (title, _content) in enumerate(self.txt_book.chapters):
            lb.insert(tk.END, f"{i + 1:>4}. {title}")

        cur = self.txt_book.current_index
        if 0 <= cur < lb.size():
            lb.selection_clear(0, tk.END)
            lb.selection_set(cur)
            lb.activate(cur)
            lb.see(cur)

        def _close(_event=None):
            self._dialog_open = False
            self._toc_win = None
            try:
                win.destroy()
            except tk.TclError:
                pass

        def _jump(_event=None):
            sel = lb.curselection()
            if not sel:
                return
            idx = int(sel[0])
            _close()
            self._goto_chapter(idx)

        lb.bind("<Double-Button-1>", _jump)
        lb.bind("<Return>", _jump)

        def _lb_wheel(event):
            step = -1 if event.delta > 0 else 1
            lb.yview_scroll(step * 3, "units")
            return "break"

        lb.bind("<MouseWheel>", _lb_wheel)
        win.bind("<MouseWheel>", _lb_wheel)
        win.bind("<Escape>", _close)
        win.protocol("WM_DELETE_WINDOW", _close)
        tk.Label(
            win, text=f"共 {self.txt_book.total} 章 · 当前第 {cur + 1} 章",
            bg="#F5F5F5", fg="#666666", anchor=W, padx=10, pady=4,
            font=("Microsoft YaHei", 9),
        ).pack(fill=X, side=BOTTOM)
        lb.focus_set()
        win.after(50, lambda: lb.see(cur) if 0 <= cur < lb.size() else None)

    def _goto_chapter(self, idx: int):
        """跳转到指定章节（目录选择 / 快捷键共用）"""
        if not self.txt_book:
            return
        self.txt_book.go_to(idx)
        self._show_txt_page()
        self._schedule_save(400)
        if self._reading_mode:
            self.text.see("1.0")
        self.var_status.set(
            f"已跳转：{self.txt_book.current()[0]}"
            f"（{idx + 1}/{self.txt_book.total}）"
        )

    # ────────────────────────────────────
    #               翻页
    # ────────────────────────────────────
    def _on_prev(self):
        if not self.is_web_mode and self.txt_book:
            self.txt_book.go_prev()
            self._show_txt_page()
        elif self.is_web_mode and self.history:
            url = self.history.pop()
            self.var_url.set(url)
            self._on_fetch()

    def _on_next(self):
        if not self.is_web_mode and self.txt_book:
            self.txt_book.go_next()
            self._show_txt_page()
        elif self.is_web_mode and self.next_url:
            self.history.append(self.current_url)
            self.var_url.set(self.next_url)
            self._on_fetch()

    # ────────────────────────────────────
    #        记忆：进度与设置持久化
    # ────────────────────────────────────
    def _collect_settings(self) -> dict:
        """收集当前应持久化的状态"""
        data = {
            "version": 1,
            "appearance": {
                "text_color": self.var_text_color.get(),
                "font_family": self.var_font_family.get(),
                "font_size": int(self.var_font_size.get()),
                "font_bold": bool(self.var_font_bold.get()),
                "line_spacing": int(self.var_line_spacing.get()),
                "opacity": int(self._opacity),
                "topmost": bool(self.var_topmost.get()),
                "scroll_speed": int(self.var_scroll_speed.get()),
                "idle_minutes": int(self.var_idle_minutes.get()),
                "idle_gate": int(self.var_idle_gate.get()),
                "flaresolverr": WebFetcher.flare_url(),
            },
            "scroll": {"yview": 0.0, "line": "1.0"},
            "window": {"geometry": ""},
            "book": {},
        }
        try:
            geo = self.root.winfo_geometry()
            if geo:
                data["window"] = {"geometry": geo}
        except tk.TclError:
            pass
        try:
            first, _last = self.text.yview()
            data["scroll"] = {
                "yview": round(float(first), 6),
                "line": self.text.index("@0,0"),
            }
        except tk.TclError:
            pass

        if not self.is_web_mode and self.txt_book:
            data["book"] = {
                "type": "txt",
                "path": self.txt_book.filepath,
                "chapter": int(self.txt_book.current_index),
            }
        elif self.is_web_mode and self.current_url:
            data["book"] = {"type": "web", "url": self.current_url, "chapter": 0}
        return data

    def _save_settings_sync(self):
        """同步落盘（原子写）；任何异常都吞掉，绝不影响阅读与退出"""
        try:
            data = self._collect_settings()
            os.makedirs(self._settings_dir, exist_ok=True)
            tmp = self._settings_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            os.replace(tmp, self._settings_path)
        except Exception:
            pass

    def _schedule_save(self, delay_ms: int = 1500):
        """节流保存：滚动等高频事件合并成一次写盘"""
        if self._restoring:
            return
        try:
            if self._save_job:
                self.root.after_cancel(self._save_job)
            self._save_job = self.root.after(delay_ms, self._save_now)
        except tk.TclError:
            pass

    def _save_now(self):
        self._save_job = None
        self._save_settings_sync()

    def _autosave_tick(self):
        """周期兜底（20s）：进程被强杀也能留住最近进度"""
        try:
            if not self._exiting and (self.txt_book or self.current_url):
                self._save_settings_sync()
            if not self._exiting:
                self.root.after(20000, self._autosave_tick)
        except tk.TclError:
            pass

    def _load_settings(self) -> dict:
        try:
            with open(self._settings_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}   # 坏文件/缺文件一律静默降级为空

    def _restore_last_session(self):
        """启动时恢复上次的书目、章节与滚动位置"""
        data = self._load_settings()
        if not data:
            return
        self._restoring = True
        try:
            # ── 外观 ──
            app = data.get("appearance") or {}
            try:
                if isinstance(app.get("text_color"), str):
                    self.var_text_color.set(app["text_color"])
                if isinstance(app.get("font_family"), str):
                    self.var_font_family.set(app["font_family"])
                if isinstance(app.get("font_size"), int):
                    self.var_font_size.set(app["font_size"])
                if isinstance(app.get("font_bold"), bool):
                    self.var_font_bold.set(app["font_bold"])
                if isinstance(app.get("line_spacing"), int):
                    self.var_line_spacing.set(app["line_spacing"])
                if isinstance(app.get("scroll_speed"), int):
                    self.var_scroll_speed.set(max(10, min(300, app["scroll_speed"])))
                if isinstance(app.get("idle_minutes"), int):
                    self.var_idle_minutes.set(max(0, min(120, app["idle_minutes"])))
                if isinstance(app.get("idle_gate"), int):
                    self.var_idle_gate.set(max(0, min(30, app["idle_gate"])))
                if isinstance(app.get("flaresolverr"), str):
                    WebFetcher._flare_url_setting = app["flaresolverr"].strip()
                if isinstance(app.get("opacity"), int):
                    self._opacity = max(20, min(100, app["opacity"]))
                    self.root.attributes("-alpha", self._opacity / 100.0)
                if isinstance(app.get("topmost"), bool):
                    self.var_topmost.set(app["topmost"])
                    self.root.attributes("-topmost", app["topmost"])
                self._apply_font()
            except Exception:
                pass

            # ── 窗口尺寸与位置 ──
            win = data.get("window") or {}
            geo = win.get("geometry")
            if isinstance(geo, str) and "x" in geo and "+" in geo:
                try:
                    self.root.geometry(geo)
                    self._normal_geometry = geo
                except tk.TclError:
                    pass

            # ── 书目与位置 ──
            book = data.get("book") or {}
            scroll = data.get("scroll") or {}
            btype = book.get("type")

            if btype == "txt" and book.get("path"):
                path = str(book["path"])
                if os.path.isfile(path):
                    try:
                        self.txt_book = TxtBook(path)
                        self.is_web_mode = False
                        self.next_url = None
                        self.history.clear()
                        idx = book.get("chapter")
                        if isinstance(idx, int):
                            self.txt_book.go_to(idx)
                        self._show_txt_page()
                        self._restore_scroll(scroll)
                        self.var_status.set(
                            f"已恢复上次阅读：{os.path.basename(path)}"
                            f"（第 {self.txt_book.current_index + 1}/{self.txt_book.total} 章）"
                        )
                        return
                    except Exception:
                        pass
            elif btype == "web" and book.get("url"):
                url = str(book["url"])
                self.var_url.set(url)
                self._pending_restore_scroll = scroll
                self.var_status.set("正在恢复上次阅读的网页章节…")
                self._on_fetch()
        finally:
            self._restoring = False

    def _restore_scroll(self, scroll: dict):
        """恢复滚动位置：优先 yview 比例，其次首行索引（字号变化时更稳）。
        Tk 在窗口首次布局时会重置视图，故在布局稳定过程中多次确认"""
        self._pending_scroll = scroll
        self._restore_jobs = []
        for delay in (50, 250, 600, 1200, 1800):
            try:
                self._restore_jobs.append(
                    self.root.after(delay, self._apply_pending_scroll)
                )
            except tk.TclError:
                break

    def _apply_pending_scroll(self):
        scroll = getattr(self, "_pending_scroll", None)
        if not scroll:
            return
        try:
            y = scroll.get("yview")
            if isinstance(y, (int, float)) and float(y) > 0:
                self.text.yview_moveto(float(y))
            else:
                line = scroll.get("line")
                if isinstance(line, str):
                    self.text.see(line)
            self._scroll_pending = 0.0
        except Exception:
            pass

    # ────────────────────────────────────
    #               启动
    # ────────────────────────────────────
    def set_activate_event(self, event_handle):
        """接收单实例激活事件句柄（第二个实例启动时触发）"""
        self._activate_event = event_handle

    def _poll_activation(self):
        """轮询激活事件：第二次启动时把已有窗口唤到前台"""
        ev = getattr(self, "_activate_event", None)
        if ev:
            try:
                if ctypes.windll.kernel32.WaitForSingleObject(ctypes.c_void_p(ev), 0) == 0:
                    self._activate_window()
            except Exception:
                pass
        if not self._exiting:
            try:
                self.root.after(300, self._poll_activation)
            except tk.TclError:
                pass

    # ────────────────────────────────────
    #   全局唤回热键（Ctrl+Shift+V）
    # ────────────────────────────────────
    def _setup_recall_hotkey(self):
        """注册全局热键 Ctrl+Shift+V：任何状态下把窗口唤回前台。
        隐身（Esc/老板键）后窗口收不到键盘事件，必须有全局热键兜底；
        双击启动器（单实例激活）是等效的备用唤回方式"""
        MOD_CONTROL, MOD_SHIFT, MOD_NOREPEAT = 0x2, 0x4, 0x4000
        user32 = ctypes.windll.user32
        self._recall_queue: queue.Queue = queue.Queue()
        # 注册必须在钩子线程内进行（WM_HOTKEY 投递到注册线程的消息队列）
        VK_V = 0x56

        def listen():
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.GetModuleHandleW.restype = wt.HMODULE
            user32.SetWindowsHookExW  # noqa: 仅注释占位，保持属性已加载
            if not user32.RegisterHotKey(None, 0xA114, MOD_CONTROL | MOD_SHIFT | MOD_NOREPEAT, VK_V):
                return   # 被占用：双击启动器仍可唤回
            msg = wt.MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == 0x0312:  # WM_HOTKEY
                    self._recall_queue.put(msg.wParam)

        threading.Thread(target=listen, daemon=True).start()
        self._poll_recall()

    def _poll_recall(self):
        """主线程轮询唤回热键队列"""
        try:
            while True:
                self._recall_queue.get_nowait()
                try:
                    self._activate_window()
                except tk.TclError:
                    pass
        except queue.Empty:
            pass
        finally:
            if not self._exiting:
                try:
                    self.root.after(150, self._poll_recall)
                except tk.TclError:
                    pass

    def _activate_window(self):
        """把窗口从隐藏/最小化/隐身状态恢复到可见并置前。
        唤回后强制显形 3 秒（鼠标不在窗口上也先亮出来），之后交还悬停机制"""
        try:
            if self.root.state() == "withdrawn":
                self.root.deiconify()
            self._boss_hidden = False
            if self._reading_mode:
                if self._idle_hidden:
                    self._idle_wake()
                self.root.attributes("-alpha", self.HOVER_ALPHA_SHOWN)
                self.root.attributes("-topmost", True)
                self._hover_visible = True
                self._shown_at = time.time()
                self._force_shown_until = time.time() + 3.0
                self._sync_input_layer(True)
            self.root.lift()
            self.root.focus_force()
        except tk.TclError:
            pass

    def run(self):
        # 普通模式启动（带标题栏/工具栏），Shift+Ctrl+Z 随时切入阅读模式
        # 隐身（老板键）后 Ctrl+Shift+V 或再次双击启动器即可唤回
        self.root.protocol("WM_DELETE_WINDOW", self._force_exit)
        self._setup_recall_hotkey()
        self._setup_wheel_hook()
        self._poll_activation()
        self.root.after(200, self._restore_last_session)
        self.root.after(1000, self._idle_tick)
        self.root.after(20000, self._autosave_tick)
        self._mainloop_running = True
        self.root.mainloop()

    def _force_exit(self):
        """窗口 X / Alt+F4：保存进度后退出"""
        if self._exiting:
            return
        self._exiting = True
        self._save_settings_sync()
        self._cancel_pending()
        try:
            self.root.destroy()
        except tk.TclError:
            pass


# ═══════════════════════════════════════════════════════
#                   单实例守护
# ═══════════════════════════════════════════════════════
MUTEX_NAME = "Local\\MoyuReader_SingleInstance"
ACTIVATE_EVENT = "Local\\MoyuReader_Activate"
ERROR_ALREADY_EXISTS = 183
EVENT_MODIFY_STATE = 0x0002


def acquire_single_instance():
    """返回 (是否首个实例, 激活事件句柄)。
    非首个实例：向已运行实例发激活信号后应立即退出，避免多开抢热键/重复窗口。"""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    # 关键：必须用 use_last_error=True 的 WinDLL。
    # ctypes.windll 的 GetLastError() 会被 Python 内部调用冲掉、恒返回 0，
    # "互斥量已存在"永远检测不到 → 可以无限多开。
    # 必须声明 argtypes：否则 Python str 按 ANSI 传给宽字符 API，名称编码错误。
    kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wt.BOOL, wt.LPCWSTR]
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    kernel32.CreateEventW.argtypes = [ctypes.c_void_p, wt.BOOL, wt.BOOL, wt.LPCWSTR]
    kernel32.CreateEventW.restype = ctypes.c_void_p
    kernel32.OpenEventW.argtypes = [wt.DWORD, wt.BOOL, wt.LPCWSTR]
    kernel32.OpenEventW.restype = ctypes.c_void_p
    kernel32.SetEvent.argtypes = [ctypes.c_void_p]

    mutex = kernel32.CreateMutexW(None, False, MUTEX_NAME)
    already = ctypes.get_last_error() == ERROR_ALREADY_EXISTS

    if already:
        ev = kernel32.OpenEventW(EVENT_MODIFY_STATE, False, ACTIVATE_EVENT)
        if ev:
            kernel32.SetEvent(ctypes.c_void_p(ev))
            kernel32.CloseHandle(ctypes.c_void_p(ev))
        else:
            # 兜底：按窗口标题找到已有实例并唤到前台
            try:
                u = ctypes.windll.user32
                hwnd = u.FindWindowW(None, "会议记录")
                if hwnd:
                    u.ShowWindow(hwnd, 9)      # SW_RESTORE
                    u.SetForegroundWindow(hwnd)
            except Exception:
                pass
        return False, None

    ev = kernel32.CreateEventW(None, False, False, ACTIVATE_EVENT)
    return True, ev


# ═══════════════════════════════════════════════════════
#                        入口
# ═══════════════════════════════════════════════════════
if __name__ == "__main__":
    try:
        _first, _activate_event = acquire_single_instance()
        if not _first:
            import sys
            sys.exit(0)          # 已有实例：已发出激活信号，直接退出
        _app = ReaderApp()
        _app.set_activate_event(_activate_event)
        _app.run()
    except SystemExit:
        raise
    except BaseException:
        # 静默退出：不弹错误窗、不留日志文件（无痕性要求）
        # 设 MOYU_DEBUG=1 可在 stderr 查看 traceback（排障用）
        if os.environ.get("MOYU_DEBUG"):
            import traceback
            traceback.print_exc()
        import sys
        sys.exit(1)
