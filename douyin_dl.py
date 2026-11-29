#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""抖音视频下载器 —— 双击运行的命令行小工具。

为什么需要它：
    抖音网页接口 /aweme/v1/web/aweme/detail/ 必须带页面 JS 现场算出的 a_bogus 签名，
    yt-dlp 算不出来，所以会报 "Fresh cookies (not necessarily logged in) are needed"
    （底层是 HTTP 403）。

本脚本的做法：
    启动一个无头 Chrome/Edge，让页面自己去请求那个接口，
    通过 DevTools 协议（CDP）把接口返回的 JSON 原样取回来，
    从 JSON 里挑出最高画质的直链，再交给 yt-dlp 下载。

依赖：Python 3.7+、Chrome 或 Edge（抖音取直链用）、yt-dlp.exe。只用标准库，无需 pip。
    整合包里 yt-dlp / ffmpeg / node 放在 bin\，配置文件是同目录的 config.ini。
"""

import base64
import json
import os
import platform
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
import traceback
import urllib.parse
import urllib.request
from pathlib import Path

# ---------------------------------------------------------------- 配置

BASE_DIR = Path(__file__).resolve().parent      # 脚本所在目录（整合包根目录）
BIN_DIR = BASE_DIR / "bin"                      # 随包携带的 yt-dlp / ffmpeg / node
RUNTIME_DIR = BASE_DIR / "runtime"              # 随包携带的 Python（官方 embeddable）

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/157.0.0.0 Safari/537.36")

CHROME_PATHS = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
]

# 进度模板：只取数据、ASCII 标记，由本脚本解码后自己排版成中文
# （yt-dlp 直写控制台时中文编码由 Windows 控制台代码页决定，交给子进程打印容易乱码）
PROGRESS_TMPL = ("DL|%(progress._percent_str)s|%(progress._speed_str)s|"
                 "%(progress._eta_str)s|%(progress._elapsed_str)s")

# 站点与下载策略（默认值；可用同目录 config.ini 覆盖，注释请单独成行）
PLAYLIST_OUT = r"%(playlist_title|合集)s\%(playlist_index)02d - %(title)s.%(ext)s"

SITE_RULES = (
    ("youtube", ("youtube.com", "youtu.be", "youtube-nocookie.com")),
    ("bilibili", ("bilibili.com", "b23.tv")),
    ("douyin", ("douyin.com", "iesdouyin.com")),
)
SITE_NAMES = {"youtube": "YouTube", "bilibili": "B站", "douyin": "抖音",
              "generic": "其他站点"}

DETAIL_TIMEOUT = 50.0      # 等页面请求详情接口的最长秒数
SHUTDOWN_GRACE = 5.0

# ---------------------------------------------------------------- 路径 / 配置


def _load_config():
    """读同目录 config.ini；读不到或写坏了都用内置默认，绝不因此启动失败。"""
    path = BASE_DIR / "config.ini"
    data = {}
    if not path.is_file():
        return data
    try:
        import configparser
        parser = configparser.ConfigParser()
        parser.read(path, encoding="utf-8-sig")
        for section in parser.sections():
            for key, value in parser.items(section):
                data[f"{section}.{key}"] = value.strip()
    except Exception:
        return {}
    return data


CFG = _load_config()


def cfg(key, default=""):
    return CFG.get(key) or default


def _expand(value):
    return Path(os.path.expandvars(os.path.expanduser(str(value))))


def _first_file(*candidates):
    for candidate in candidates:
        if candidate:
            path = _expand(candidate)
            if path.is_file():
                return path
    return None


# 下载目录：永远在“脚本所在目录\download”，不写死、也不看系统“下载”文件夹。
# 整个文件夹搬到哪里，download 就跟到哪里；双击 bat 时脚本与 bat 同目录。
DL_DIR = BASE_DIR / "download"


def _int_cfg(key, default):
    try:
        value = int(str(cfg(key, "")).strip())
    except (TypeError, ValueError):
        return default
    return value if value > 0 else default


MAX_HEIGHT = _int_cfg("capture.height", 720)


def ytdlp_path():
    """查找顺序：config → 包内 bin → 环境变量 → PATH → 本机旧位置。"""
    found = _first_file(cfg("paths.ytdlp"), BIN_DIR / "yt-dlp.exe",
                        os.environ.get("YTDLP"),
                        r"C:\Users\jsszb\yt-dlp\yt-dlp.exe")
    if found:
        return str(found)
    which = shutil.which("yt-dlp")
    if which:
        return which
    raise RuntimeError(
        "找不到 yt-dlp。请把 yt-dlp.exe 放进脚本目录的 bin\\ 文件夹，"
        "或在 config.ini 的 [paths] 里用 ytdlp 指定完整路径。")


def ffmpeg_dir():
    """返回含 ffmpeg.exe 的目录；找不到返回 None。"""
    raw = cfg("paths.ffmpeg")
    if raw:
        path = _expand(raw)
        if path.is_file():
            return path.parent
        if path.is_dir():
            return path
    if (BIN_DIR / "ffmpeg.exe").is_file():
        return BIN_DIR
    which = shutil.which("ffmpeg")
    return Path(which).parent if which else None


def js_runtime():
    """返回 (node.exe, 传给 --js-runtimes 的目录)；找不到返回 None。"""
    candidates = []
    raw = cfg("paths.node")
    if raw:
        path = _expand(raw)
        candidates.append(path / "node.exe" if path.is_dir() else path)
    candidates.append(BIN_DIR / "node.exe")
    which = shutil.which("node")
    if which:
        candidates.append(Path(which))
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            exe = Path(candidate)
            return exe, exe.parent
    return None


BROWSER_ORDER = ("firefox", "chrome", "edge")


def _browser_installed(name):
    """只做"有没有装过/有没有 profile"的判断，不碰数据库。"""
    appdata = os.environ.get("APPDATA") or ""
    local = os.environ.get("LOCALAPPDATA") or ""
    if name == "firefox":
        if not appdata:
            return False
        base = Path(appdata) / "Mozilla" / "Firefox"
        try:
            if (base / "profiles.ini").is_file():
                return True
            profiles = base / "Profiles"
            return profiles.is_dir() and any(profiles.iterdir())
        except OSError:
            return False
    sub = {"chrome": r"Google\Chrome\User Data",
           "edge": r"Microsoft\Edge\User Data"}.get(name)
    if not (local and sub):
        return False
    return (Path(local) / sub).is_dir()


def cookies_browser():
    """config 指定；auto 时固定按 Firefox → Chrome → Edge 取第一个装了的。

    Firefox 的 cookie 存在 NSS 库，yt-dlp 能直接解密；Chrome / Edge 127+
    默认开启 App-Bound Encryption，普通用户态解不开（会报 DPAPI 错误），
    所以只要装了 Firefox 就永远优先用它，不会退而求其次去碰 Chrome。
    """
    wanted = cfg("cookies.browser", "auto").strip().lower()
    if wanted in ("", "none", "no", "off", "0", "false"):
        return None
    if wanted != "auto":
        return wanted
    for name in BROWSER_ORDER:
        if _browser_installed(name):
            return name
    return None


_PROXY_CACHE = {}


def _tcp_ok(url, timeout=0.7):
    """快速判断代理端口是否开着，免得每条都卡 20 秒超时。"""
    if url in _PROXY_CACHE:
        return _PROXY_CACHE[url]
    alive = False
    try:
        parts = urllib.parse.urlsplit(url if "://" in url else "http://" + url)
        port = parts.port or (443 if parts.scheme == "https" else 80)
        with socket.create_connection((parts.hostname or "127.0.0.1", port), timeout):
            alive = True
    except Exception:
        alive = False
    _PROXY_CACHE[url] = alive
    return alive


def proxy_for(site):
    """按站点取代理；没配置且本机 7890 可用时自动使用；连不通就不传。"""
    key = {"youtube": "network.proxy_youtube",
           "bilibili": "network.proxy_bilibili"}.get(site, "network.proxy_generic")
    url = cfg(key)
    if not url and site == "youtube" and _tcp_ok("http://127.0.0.1:7890"):
        url = "http://127.0.0.1:7890"
    if not url:
        return None
    if not _tcp_ok(url):
        warn(f"{SITE_NAMES.get(site, site)} 的代理 {url} 连不上，这次不走代理")
        return None
    return url


def common_args():
    """每次调用 yt-dlp 都带上：忽略目标机配置、指定 ffmpeg 与 JS 运行时。"""
    args = ["--ignore-config"]
    ff_dir = ffmpeg_dir()
    if ff_dir:
        args += ["--ffmpeg-location", str(ff_dir)]
    runtime = js_runtime()
    if runtime:
        args += ["--js-runtimes", "node:" + str(runtime[1])]
    return args


# ---------------------------------------------------------------- 终端


def setup_console():
    """UTF-8 + ANSI 颜色（失败则静默忽略）。"""
    try:
        import ctypes
        kernel32 = ctypes.windll.kernel32
        kernel32.SetConsoleOutputCP(65001)
        kernel32.SetConsoleCP(65001)
        handle = kernel32.GetStdHandle(-11)
        mode = ctypes.c_uint32()
        if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            kernel32.SetConsoleMode(handle, mode.value | 0x0004)   # 开 ANSI 转义
    except Exception:
        pass
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
        except Exception:
            pass
    try:
        sys.stdin.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


def has_ansi():
    return sys.stdout.isatty()


def c(text, code):
    return f"\033[{code}m{text}\033[0m" if has_ansi() else text


def info(text):
    print(c("· ", "36") + text)


def ok(text):
    print(c("✔ ", "32") + text)


def warn(text):
    print(c("! ", "33") + text)


def err(text):
    print(c("✘ ", "31") + text)


# ---------------------------------------------------------------- 最小 WebSocket 客户端


class WSTimeout(Exception):
    pass


class WebSocketClient:
    """只实现 CDP 需要的部分：握手、发送文本帧、接收文本帧（含分片/控制帧）。"""

    def __init__(self, url, timeout=5.0):
        parts = urllib.parse.urlsplit(url)
        host = parts.hostname
        port = parts.port or (443 if parts.scheme == "wss" else 80)
        path = parts.path or "/"
        if parts.query:
            path += "?" + parts.query

        self.sock = socket.create_connection((host, port), timeout=timeout)
        self.sock.settimeout(timeout)
        self.buf = b""

        key = base64.b64encode(os.urandom(16)).decode("ascii")
        request = (f"GET {path} HTTP/1.1\r\n"
                   f"Host: {host}:{port}\r\n"
                   "Upgrade: websocket\r\n"
                   "Connection: Upgrade\r\n"
                   f"Sec-WebSocket-Key: {key}\r\n"
                   "Sec-WebSocket-Version: 13\r\n\r\n")
        self.sock.sendall(request.encode("ascii"))

        head = b""
        while b"\r\n\r\n" not in head:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise RuntimeError("WebSocket 握手失败：连接被关闭")
            head += chunk
        header, _, rest = head.partition(b"\r\n\r\n")
        first_line = header.split(b"\r\n", 1)[0].decode("latin-1")
        fields = first_line.split()
        if len(fields) < 2 or fields[1] != "101":
            raise RuntimeError(f"WebSocket 握手失败：{first_line}")
        self.buf = rest

    # -- 底层读取 --------------------------------------------------
    def _read(self, n):
        while len(self.buf) < n:
            try:
                chunk = self.sock.recv(65536)
            except socket.timeout:
                raise WSTimeout()
            except OSError as exc:
                raise ConnectionError(f"WebSocket 读取失败：{exc}")
            if not chunk:
                raise ConnectionError("WebSocket 连接已断开")
            self.buf += chunk
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def _read_frame(self):
        b1, b2 = self._read(2)
        fin = bool(b1 & 0x80)
        opcode = b1 & 0x0F
        masked = bool(b2 & 0x80)
        length = b2 & 0x7F
        if length == 126:
            length = struct.unpack("!H", self._read(2))[0]
        elif length == 127:
            length = struct.unpack("!Q", self._read(8))[0]
        mask = self._read(4) if masked else b""
        payload = self._read(length) if length else b""
        if mask and payload:
            payload = bytes(byte ^ mask[i % 4] for i, byte in enumerate(payload))
        return fin, opcode, payload

    def _send_frame(self, payload, opcode=0x1):
        mask = os.urandom(4)
        length = len(payload)
        head = bytes([0x80 | opcode])
        if length < 126:
            head += bytes([0x80 | length])
        elif length < 65536:
            head += bytes([0x80 | 126]) + struct.pack("!H", length)
        else:
            head += bytes([0x80 | 127]) + struct.pack("!Q", length)
        masked = bytes(byte ^ mask[i % 4] for i, byte in enumerate(payload))
        self.sock.sendall(head + mask + masked)

    # -- 对外接口 --------------------------------------------------
    def send_json(self, obj):
        self._send_frame(json.dumps(obj, ensure_ascii=False).encode("utf-8"))

    def recv_json(self):
        parts = []
        while True:
            fin, opcode, payload = self._read_frame()
            if opcode == 0x8:
                raise ConnectionError("WebSocket 被对端关闭")
            if opcode == 0x9:
                self._send_frame(payload, 0xA)
                continue
            if opcode == 0xA:
                continue
            if opcode in (0x0, 0x1, 0x2):
                parts.append(payload)
                if fin:
                    raw = b"".join(parts)
                    try:
                        return json.loads(raw.decode("utf-8"))
                    except Exception:
                        return {}

    def close(self):
        try:
            self.sock.close()
        except Exception:
            pass


# ---------------------------------------------------------------- CDP 驱动


class CDP:
    def __init__(self, ws):
        self.ws = ws
        self.seq = 0
        self.hits = set()
        self.detail = None
        self.page_url = None
        self.tick = None          # 等待期间的“心跳”回调（打印圆点）

    def _send(self, method, params=None):
        self.seq += 1
        self.ws.send_json({"id": self.seq, "method": method, "params": params or {}})
        return self.seq

    def _next(self, deadline):
        while True:
            if deadline and time.time() > deadline:
                raise TimeoutError("等待抖音接口响应超时")
            try:
                return self.ws.recv_json()
            except WSTimeout:
                if self.tick:
                    self.tick()
                continue

    def call(self, method, params=None, deadline=None):
        mid = self._send(method, params)
        while True:
            msg = self._next(deadline)
            if msg.get("id") == mid:
                if "error" in msg:
                    raise RuntimeError(f"{method} 失败：{msg['error']}")
                return msg.get("result") or {}
            self._dispatch(msg, deadline)

    def _dispatch(self, msg, deadline):
        method = msg.get("method")
        params = msg.get("params") or {}
        if method == "Page.frameNavigated":
            frame = params.get("frame") or {}
            if not frame.get("parentId"):
                self.page_url = frame.get("url")
        elif method == "Network.responseReceived":
            url = ((params.get("response") or {}).get("url") or "")
            if "/aweme/detail/" in url:
                self.hits.add(params.get("requestId"))
        elif method == "Network.loadingFinished":
            rid = params.get("requestId")
            if rid not in self.hits:
                return
            self.hits.discard(rid)
            try:
                body = self.call("Network.getResponseBody", {"requestId": rid}, deadline)
            except Exception:
                return                     # 资源已被回收，下一次命中再取
            text = body.get("body") or ""
            if not text:
                return
            try:
                data = json.loads(text)
            except Exception:
                return
            if data.get("aweme_detail") or data.get("aweme_details"):
                self.detail = data


def find_browser():
    for path in CHROME_PATHS:
        if path and os.path.isfile(path):
            return path
    for name in ("chrome", "msedge"):
        found = shutil.which(name)
        if found:
            return found
    raise RuntimeError("找不到 Chrome / Edge，请先安装其一")


def pick_free_port():
    sock = socket.socket()
    try:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]
    finally:
        sock.close()


def wait_page_target(port, timeout):
    end = time.time() + timeout
    url = f"http://127.0.0.1:{port}/json/list"
    while time.time() < end:
        try:
            with urllib.request.urlopen(url, timeout=2) as resp:
                targets = json.loads(resp.read().decode("utf-8"))
            pages = [t for t in targets if t.get("type") == "page" and t.get("webSocketDebuggerUrl")]
            if pages:
                return pages[0]
        except Exception:
            pass
        time.sleep(0.4)
    raise RuntimeError("浏览器的调试端口没有就绪（可能被安全软件拦了）")


def kill_tree(proc):
    try:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass
    try:
        proc.wait(timeout=SHUTDOWN_GRACE)
    except Exception:
        pass


def remove_tree(path, attempts=5):
    for _ in range(attempts):
        shutil.rmtree(path, ignore_errors=True)
        if not os.path.exists(path):
            return
        time.sleep(0.5)


def fetch_detail(link, timeout=DETAIL_TIMEOUT):
    """打开无头浏览器，抓取 detail 接口的 JSON。"""
    browser = find_browser()
    port = pick_free_port()
    profile = Path(tempfile.mkdtemp(prefix="douyin-cdp-"))
    args = [
        browser,
        "--headless=new",
        f"--remote-debugging-port={port}",
        f"--user-data-dir={profile}",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-gpu",
        "--mute-audio",
        "--disable-features=Translate",
        "--window-size=1280,900",
        "about:blank",
    ]
    creation = 0x08000000 if os.name == "nt" else 0    # CREATE_NO_WINDOW
    proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            creationflags=creation)
    ws = None
    try:
        started = time.time()
        target = wait_page_target(port, 25)
        ws = WebSocketClient(target["webSocketDebuggerUrl"], timeout=1.0)
        cdp = CDP(ws)
        deadline = time.time() + timeout
        cdp.call("Network.enable", {
            "maxTotalBufferSize": 400 * 1024 * 1024,
            "maxResourceBufferSize": 200 * 1024 * 1024,
        }, deadline)
        cdp.call("Page.enable", {}, deadline)
        boot_done = time.time()
        cdp.call("Page.navigate", {"url": link}, deadline)

        beaten = [boot_done]

        def heartbeat():
            now = time.time()
            if now - beaten[0] >= 1.5:
                beaten[0] = now
                sys.stdout.write(".")
                sys.stdout.flush()

        cdp.tick = heartbeat
        while cdp.detail is None:
            cdp._dispatch(cdp._next(deadline), deadline)
        cdp.tick = None
        sys.stdout.write("\n")
        sys.stdout.flush()
        setattr(fetch_detail, "last_timing",
                (boot_done - started, time.time() - boot_done))
        return cdp.detail
    finally:
        if ws:
            ws.close()
        kill_tree(proc)
        remove_tree(profile)


# ---------------------------------------------------------------- 解析


def pick_best(detail):
    """按 分辨率 → 优先 H.264 → 码率 排序挑一档。"""
    video = detail.get("video") or {}
    candidates = []
    for item in video.get("bit_rate") or []:
        play = item.get("play_addr") or {}
        urls = play.get("url_list") or []
        if not urls:
            continue
        candidates.append({
            "url": urls[0],
            "width": play.get("width") or 0,
            "height": play.get("height") or 0,
            "bitrate": item.get("bit_rate") or 0,
            "h265": bool(item.get("is_h265")),
            "size": play.get("data_size") or 0,
        })

    if not candidates:
        play = video.get("play_addr") or {}
        urls = play.get("url_list") or []
        if not urls:
            raise RuntimeError("这条作品没有可用的视频地址（可能是图文/已删除）")
        candidates.append({
            "url": urls[0],
            "width": play.get("width") or 0,
            "height": play.get("height") or 0,
            "bitrate": 0,
            "h265": False,
            "size": play.get("data_size") or 0,
        })

    candidates.sort(key=lambda c: (c["height"], 0 if c["h265"] else 1, c["bitrate"]),
                    reverse=True)
    return candidates[0]


ILLEGAL = '<>:"/\\|?*'


def sanitize(name, limit=90):
    cleaned = "".join(" " if (ch in ILLEGAL or ord(ch) < 32) else ch for ch in name)
    cleaned = re.sub(r"\s+", " ", cleaned).strip().strip(".")
    cleaned = cleaned.replace("%", "％")        # 避免被当成 yt-dlp 的模板占位符
    cleaned = cleaned[:limit].strip().strip(".")
    if re.fullmatch(r"(?i)con|prn|aux|nul|com\d|lpt\d", cleaned):
        cleaned = "_" + cleaned
    return cleaned


# ---------------------------------------------------------------- 下载


_DEST = [None]          # yt-dlp 自报的落盘路径
_STAGE = [""]           # 当前正在下的流：视频 / 音频
_FMT_ORDER = [None]     # “Downloading 1 format(s): 137+251” 里的格式 id 顺序
_COOKIE_ERR = [False]   # 输出里是否出现 cookie 读取失败


def site_of(link):
    """按域名判断站点；认不出的一律当其他站点交给 yt-dlp。"""
    try:
        host = (urllib.parse.urlsplit(link).hostname or "").lower()
    except ValueError:
        return "generic"
    for site, keys in SITE_RULES:
        if any(host == key or host.endswith("." + key) for key in keys):
            return site
    return "generic"


def site_args(site, with_cookies=True):
    """非抖音站点共用的 yt-dlp 参数：720P 上限、H.264 优先、内嵌字幕、多线程。"""
    args = [
        "--merge-output-format", "mp4",
        "--windows-filenames",
        "--trim-filenames", "120",
        "--embed-metadata",
        "-N", "4",
        "-f", f"bv*[height<={MAX_HEIGHT}][vcodec^=avc1]+ba/b[height<={MAX_HEIGHT}]/b",
    ]
    browser = cookies_browser()
    if with_cookies and browser:
        args += ["--cookies-from-browser", browser]
    proxy = proxy_for(site)
    if proxy:
        args += ["--proxy", proxy]
    if site in ("bilibili", "youtube"):
        args += ["--embed-subs", "--sub-langs", "zh-Hans,zh-CN,zh,en",
                 "--convert-subs", "srt"]
    return args


def _decode_out(seg):
    """yt-dlp 子进程的字节流可能是 UTF-8 也可能是 GBK，先试 UTF-8 再退 GBK。"""
    for enc in ("utf-8", "gbk"):
        try:
            return seg.decode(enc)
        except UnicodeDecodeError:
            continue
    return seg.decode("utf-8", "replace")


def _stream_label(path):
    """从 “xxx.f137.mp4” 里认出这是视频流还是音频流。"""
    match = re.search(r"\.f([0-9A-Za-z_-]+)\.([A-Za-z0-9]+)$", Path(path).name)
    if not match:
        return ""
    fmt_id, ext = match.group(1), match.group(2).lower()
    order = _FMT_ORDER[0] or []
    if len(order) >= 2:
        if fmt_id == order[0]:
            return "视频"
        if fmt_id == order[1]:
            return "音频"
    return "音频" if ext in {"m4a", "mp3", "opus", "ogg", "oga", "aac", "flac", "wav"} else "视频"


def _progress_line(payload):
    parts = [p.strip() for p in (payload.split("|") + ["", "", "", ""])[:4]]
    pct, speed, eta, elapsed = parts
    tag = f"{_STAGE[0]} " if _STAGE[0] else ""
    return (f"  ⏬ {tag}{pct or 'N/A':>6}  速度 {speed or 'N/A':<12}"
            f"  剩余 {eta or 'N/A':<9}  用时 {elapsed or 'N/A'}")


def _spawn(cmd, env):
    """跑一次 yt-dlp，边读边转发；进度行自己重排成中文单行。"""
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            bufsize=0, env=env)
    drawing = False

    def emit(seg):
        nonlocal drawing
        text = _decode_out(seg).replace("\x1b[K", "").rstrip()
        if not text:
            return
        if text.startswith("DL|"):
            sys.stdout.write("\r" + _progress_line(text[3:]) + "     ")
            sys.stdout.flush()
            drawing = True
            return
        if drawing:
            sys.stdout.write("\n")
            drawing = False
        sys.stdout.write(text + "\n")
        sys.stdout.flush()
        match = re.match(r"\[info\] .*: Downloading \d+ format\(s\): (.+)$", text)
        if match:
            _FMT_ORDER[0] = [x.strip() for x in re.split(r"[+\-]", match.group(1)) if x.strip()]
        match = re.match(r'\[(?:Merger|Metadata|EmbedSubtitle)\][^"]*"(.+)"$', text)
        if match:
            _DEST[0] = match.group(1)
            _STAGE[0] = ""
            return
        match = re.match(r"\[download\] Destination: (.+)$", text)
        if match:
            _DEST[0] = match.group(1).strip()
            _STAGE[0] = _stream_label(_DEST[0])
        else:
            match = re.match(r"\[download\] (.+) has already been downloaded", text)
            if match:
                _DEST[0] = match.group(1).strip()
                _STAGE[0] = _stream_label(_DEST[0])
            elif "Merging formats into" in text:
                _STAGE[0] = ""
            elif re.match(r"\[download\] Downloading item \d+ of \d+", text):
                _STAGE[0] = ""
                sys.stdout.write("-" * 66 + "\n")
                sys.stdout.flush()
            elif any(key in text for key in ("cookie database", "cookies database",
                                             "Failed to decrypt", "Could not copy",
                                             "Failed to find", "no cookies database",
                                             "Unsupported browser")):
                _COOKIE_ERR[0] = True

    buf = b""
    try:
        while True:
            chunk = proc.stdout.read(4096)
            if not chunk:
                break
            buf += chunk
            while True:
                cuts = [i for i in (buf.find(b"\r"), buf.find(b"\n")) if i >= 0]
                if not cuts:
                    break
                cut = min(cuts)
                seg, buf = buf[:cut], buf[cut + 1:]
                emit(seg)
        if buf:
            emit(buf)
    finally:
        try:
            proc.stdout.close()
        except Exception:
            pass
    code = proc.wait()
    if drawing:
        sys.stdout.write("\n")
        sys.stdout.flush()
    return code


def run_ytdlp(url, base=None, douyin=False, site=None, playlist=False, items=None):
    """按站点拼参数调 yt-dlp；cookie 读不出来时自动去掉 cookie 重试一次。"""
    DL_DIR.mkdir(parents=True, exist_ok=True)

    def build(with_cookies):
        cmd = [
            ytdlp_path(),
            *common_args(),
            "--retries", "3",
            "--fragment-retries", "3",
            "--socket-timeout", "20",
            "--newline",
            "--progress-delta", "0.3",
            "--progress-template", PROGRESS_TMPL,
            "-P", str(DL_DIR),
        ]
        if playlist:
            cmd += ["--yes-playlist", "--ignore-errors", "-o", PLAYLIST_OUT]
            if items:
                cmd += ["--playlist-items", items]
        else:
            cmd += ["--no-playlist"]
            if base:
                cmd += ["-o", base + ".%(ext)s"]
        if douyin:
            cmd += ["--add-header", "Referer:https://www.douyin.com/",
                    "--add-header", f"User-Agent:{UA}"]
        else:
            cmd += site_args(site, with_cookies)
        cmd.append(url)
        return cmd

    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"

    _COOKIE_ERR[0] = False
    code = _spawn(build(True), env)
    if code != 0 and _COOKIE_ERR[0] and not douyin:
        warn(f"读不到 {cookies_browser() or '浏览器'} 里的 cookie，去掉 cookie 再重试一次"
             "（清晰度/权限可能受限）")
        _COOKIE_ERR[0] = False
        code = _spawn(build(False), env)
    return code


def report_file(path_text, started=None):
    if not path_text:
        return
    target = Path(path_text)
    if target.exists():
        ok(f"完成：{target.name}（{human_size(target.stat().st_size)}）")
        info(f"位置：{target}")
    else:
        warn(f"yt-dlp 报告落盘位置：{path_text}")
    if started:
        info(f"总耗时：{time.time() - started:.1f} 秒")


def human_size(num):
    if not num:
        return "未知"
    for unit in ("B", "KB", "MB", "GB"):
        if num < 1024 or unit == "GB":
            return f"{num:.2f} {unit}" if unit != "B" else f"{num} B"
        num /= 1024.0
    return f"{num:.2f} GB"


def handle(link, playlist=False, items=None):
    link = link.strip().strip("'\"")
    if not re.match(r"https?://", link, re.I):
        raise ValueError("这看起来不是一个网址，请粘贴完整的链接")

    site = site_of(link)
    if site != "douyin":
        warn(f"识别为{SITE_NAMES[site]}链接，交给 yt-dlp 下载"
             f"（{'合集模式' if playlist else '单条模式'}，清晰度上限 {MAX_HEIGHT}P）")
        reading = time.time()
        code = run_ytdlp(link, site=site, playlist=playlist, items=items)
        print()
        if code != 0:
            if playlist:
                warn(f"合集里有条目失败（yt-dlp 退出码 {code}），已下好的文件保留")
            else:
                if site == "youtube" and not proxy_for("youtube"):
                    warn("YouTube 直连一般打不开：请在 config.ini 的 [network] 里把"
                         " proxy_youtube 填成你的代理地址（例如 http://127.0.0.1:7890）")
                raise RuntimeError(f"yt-dlp 退出码 {code}")
        report_file(_DEST[0], reading)
        return

    if playlist:
        warn("抖音不走合集模式，这一条按单条下载")

    started = time.time()
    info("① 启动无头浏览器，等页面自己去请求详情接口（约 5~15 秒）…")
    sys.stdout.write("  等待中 ")
    sys.stdout.flush()
    detail = fetch_detail(link)
    timing = getattr(fetch_detail, "last_timing", None)
    if timing:
        info(f"   浏览器启动 {timing[0]:.1f}s，详情到手 {timing[1]:.1f}s")
    item = detail.get("aweme_detail")
    if not item:
        items = detail.get("aweme_details") or []
        item = items[0] if items else {}
    if not item:
        raise RuntimeError("接口返回里没有作品数据")

    aweme_id = str(item.get("aweme_id") or "")
    author = ((item.get("author") or {}).get("nickname") or "抖音").strip()
    desc = (item.get("desc") or "").strip()
    duration = ((item.get("video") or {}).get("duration") or 0) / 1000.0

    if item.get("images"):
        raise RuntimeError("这条是图文作品，没有视频文件")

    best = pick_best(item)
    ok(f"② 拿到作品：{author}")
    if desc:
        info(f"   标题：{desc[:60]}{'…' if len(desc) > 60 else ''}")
    info(f"   时长：{duration:.1f} 秒    画质：{best['width']}x{best['height']} "
         f"({'H.265' if best['h265'] else 'H.264'}，约 {human_size(best['size'])})")

    base = sanitize(f"{author} - {desc}") if desc else sanitize(f"{author} - {aweme_id}")
    info(f"③ 保存为：{base}.mp4")
    info("④ yt-dlp 开始下载（进度：百分比 / 速度 / 剩余 / 用时）")
    print()

    code = run_ytdlp(best["url"], base, douyin=True)
    print()
    if code != 0:
        raise RuntimeError(f"yt-dlp 退出码 {code}，直链可能已过期，重试一次通常就好")

    files = sorted(DL_DIR.glob(base + ".*"),
                   key=lambda p: p.stat().st_mtime, reverse=True)
    files = [p for p in files if p.suffix.lower() not in (".part", ".ytdl")]
    if not files:
        warn("yt-dlp 报告成功，但没在下载目录里找到文件")
        return
    report_file(str(files[0]), started)


# ---------------------------------------------------------------- 入口


def banner(playlist=False, items=None):
    print()
    print("  支持：抖音 / B站 / YouTube / 其他 yt-dlp 认识的站点")
    print()
    print(c("=" * 66, "36"))
    print(c("  视频下载器 · 抖音 / B站 / YouTube / 其他站点", "1;36"))
    print(c("=" * 66, "36"))
    print(f"  下载目录：{DL_DIR}")
    try:
        version = subprocess.run([ytdlp_path(), "--version"], capture_output=True,
                                 text=True, timeout=20).stdout.strip()
        print(f"  yt-dlp ：{version}")
    except Exception:
        print("  yt-dlp ：未找到（见 config.ini 的 paths.ytdlp）")
    ff_dir = ffmpeg_dir()
    print(f"  ffmpeg ：{ff_dir if ff_dir else '未找到（无法合并音视频 / 内嵌字幕）'}")
    runtime = js_runtime()
    print(f"  node   ：{runtime[0] if runtime else '未找到（YouTube 会下不了）'}")
    browser = cookies_browser()
    if browser:
        tip = "（优先）" if browser == "firefox" else ""
        print(f"  cookie  ：--cookies-from-browser {browser}{tip}")
        if browser != "firefox":
            warn(f"没检测到 Firefox，改用 {browser} 读 cookie；"
                 "Chrome / Edge 127+ 通常解不开，需要登录态的站点建议装 Firefox")
    else:
        print("  cookie  ：不使用（没找到 Firefox / Chrome / Edge，或 config 设了 none）")
    proxy = proxy_for("youtube")
    print(f"  代理    ：YouTube {'走 ' + proxy if proxy else '直连'}，B站 / 抖音直连")
    print(f"  画质上限：{MAX_HEIGHT}P（H.264 优先，自动合并成 mp4）")
    mode = "合集 / 播放列表 / 多P" if playlist else "单条"
    if items:
        mode += f"（只下第 {items} 个）"
    print(f"  当前模式：{mode}")
    print(f"  Python  ：{platform.python_version()}（{Path(sys.executable).name}）")
    print(c("=" * 66, "36"))
    print("  说明：抖音直链要页面 JS 签名，脚本用无头浏览器代签；")
    print("        B站 / YouTube / 其他站点直接交给 yt-dlp。")
    print()


def pause_exit():
    try:
        input(c("\n按回车键关闭窗口…", "90"))
    except Exception:
        pass


def parse_argv(argv):
    """--playlist 合集模式，--items 1-5 只下其中几条，--height 1080 改画质上限。"""
    playlist, items, height, links = False, None, None, []
    idx = 0
    while idx < len(argv):
        arg = argv[idx]
        if arg in ("--playlist", "-p"):
            playlist = True
        elif arg in ("--items",) and idx + 1 < len(argv):
            items = argv[idx + 1]
            idx += 1
        elif arg.startswith("--items="):
            items = arg.split("=", 1)[1]
        elif arg in ("--height", "-q") and idx + 1 < len(argv):
            height = argv[idx + 1]
            idx += 1
        elif arg.startswith("--height="):
            height = arg.split("=", 1)[1]
        elif arg in ("-h", "--help", "/?"):
            print("用法：douyin_dl.py [--playlist] [--items 1-5] [--height 1080] [链接...]")
            print("配置：同目录 config.ini（代理 / cookie 浏览器 / 画质上限）；视频存到本目录 download\\")
            raise SystemExit(0)
        else:
            links.append(arg)
        idx += 1
    return playlist, items, height, links


def main(argv):
    global MAX_HEIGHT
    setup_console()
    try:
        DL_DIR.mkdir(parents=True, exist_ok=True)
    except Exception as exc:
        warn(f"建不了下载目录 {DL_DIR}：{exc}")
    playlist, items, height, links = parse_argv(argv)
    if height:
        try:
            wanted = int(height)
            if wanted <= 0:
                raise ValueError
            MAX_HEIGHT = wanted
        except ValueError:
            err(f"画质上限 {height!r} 不是正整数，仍用默认 {MAX_HEIGHT}P")
    banner(playlist, items)

    if links:
        for link in links:
            try:
                handle(link, playlist, items)
            except KeyboardInterrupt:
                print("\n已中断")
                return 130
            except Exception:
                print()
                err("出错了：")
                traceback.print_exc()
        return 0

    prompt = ("粘贴合集 / 播放列表 / 多P链接（直接回车退出）> " if playlist
              else "粘贴 抖音 / B站 / YouTube / 其他站点链接（直接回车退出）> ")
    while True:
        try:
            link = input(c("\n" + prompt, "1;32")).strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if not link:
            break
        try:
            handle(link, playlist, items)
        except KeyboardInterrupt:
            print("\n已中断")
            break
        except Exception:
            print()
            err("出错了（不影响继续使用）：")
            traceback.print_exc()

    pause_exit()
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except Exception:
        traceback.print_exc()
        pause_exit()
        sys.exit(1)
