# -*- coding: utf-8 -*-
"""构建时下载文件：用 Python 的 OpenSSL 栈（curl/Schannel 在本机不可用），
可选用本地代理，并忽略证书校验。用法：python fetch.py URL OUT [PROXY]"""
import os
import ssl
import sys
import urllib.request


def main():
    if len(sys.argv) < 3:
        print("usage: fetch.py URL OUT [PROXY]")
        return 2
    url, out = sys.argv[1], sys.argv[2]
    proxy = sys.argv[3] if len(sys.argv) > 3 else ""
    ctx = ssl._create_unverified_context()
    handlers = [urllib.request.HTTPSHandler(context=ctx)]
    if proxy:
        handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    else:
        handlers.append(urllib.request.ProxyHandler({}))
    opener = urllib.request.build_opener(*handlers)
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (build)"})
    done = 0
    try:
        with opener.open(req, timeout=60) as resp:
            total = int(resp.headers.get("Content-Length") or 0)
            with open(out, "wb") as fh:
                while True:
                    chunk = resp.read(1 << 20)
                    if not chunk:
                        break
                    fh.write(chunk)
                    done += len(chunk)
                    if total:
                        sys.stdout.write("\r  %-28s %3d%%" % (os.path.basename(out), done * 100 // total))
                        sys.stdout.flush()
    except Exception as exc:
        print("\n  download failed: %s: %s" % (type(exc).__name__, exc))
        return 1
    print("\n  saved %s (%.1f MB)" % (out, done / 1048576.0))
    return 0


if __name__ == "__main__":
    sys.exit(main())
