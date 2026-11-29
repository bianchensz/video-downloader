# 视频下载器 · 抖音 / B站 / YouTube

一个 Windows 下双击即用的命令行视频下载器。下载目录固定在**程序所在文件夹的 `download\`**，整个文件夹搬到哪里，视频就跟到哪里。

- 抖音：用无头 Chrome + DevTools 协议抓取详情接口，绕开网页端的 `a_bogus` 签名
- B站 / YouTube / 其他站点：交给 [yt-dlp](https://github.com/yt-dlp/yt-dlp)
- 默认 720P、优先 H.264、自动合并 mp4、内嵌字幕、写入元数据
- cookie 永远优先从 Firefox 读（Chrome / Edge 127+ 的 App-Bound Encryption 读不出来）
- YouTube 自动探测本地 `127.0.0.1:7890` 代理
- 支持合集 / 播放列表 / B站多P

## 目录结构

```
douyin_dl.py            主脚本（纯标准库，无需 pip）
双击运行下载器.bat      单条模式
双击下载合集.bat        合集 / 播放列表 / 多P
config.ini              配置：代理、cookie 浏览器、画质
使用说明.txt            面向使用者的中文说明
tools/
  build_package.ps1     一键打便携整合包（内嵌 Python/ffmpeg/node）
  fetch.py              构建期下载（走 Python 的 OpenSSL + 可选代理）
  make_zip.py           打 zip，写入 UTF-8 文件名标记
download/               运行时自动创建，视频落这里（不入库）
```

## 快速开始（源码运行）

环境要求：

| 依赖 | 用途 | 说明 |
|---|---|---|
| Windows 10/11 x64 | — | 未在 macOS / Linux 上验证 |
| Python 3.7+ | 运行脚本 | 只用标准库 |
| yt-dlp.exe | B站 / YouTube / 其他站点 | 放 `bin\` 或 PATH，或在 config.ini 里指定 |
| ffmpeg / ffprobe | 合并音视频、内嵌字幕 | 同上 |
| node | YouTube 解 n 签名 | 放 `bin\` 或 PATH |
| Chrome 或 Edge | 抖音取直链 | 任一即可 |
| Firefox | 读登录 cookie（B站高清等） | 推荐装并在其中登录一次 |

```powershell
python douyin_dl.py                      # 交互式，粘贴链接
python douyin_dl.py --height 1080 <URL>  # 临时改画质
python douyin_dl.py --playlist <URL>     # 合集模式
```

也可以直接双击 `双击运行下载器.bat`。

## 便携整合包

目标机不想装任何东西时，在开发机执行：

```powershell
powershell -ExecutionPolicy Bypass -File tools\build_package.ps1
```

脚本会：下载 Python embeddable 与 ffmpeg essentials，拷入本机 yt-dlp.exe / node.exe，生成 `dist\视频下载器\` 与对应 zip。产物不入库。

## 配置（config.ini）

| 段 | 键 | 说明 |
|---|---|---|
| paths | ytdlp / ffmpeg / node | 留空 = 自动（本目录 `bin\` → PATH）|
| network | proxy_youtube | 留空时先直连；本机 7890 可用则自动走它 |
| network | proxy_bilibili / proxy_generic | 留空 = 直连 |
| cookies | browser | `auto` / `firefox` / `chrome` / `edge` / `none`；auto 永远优先 Firefox |
| capture | height | 画质上限，默认 720 |

**没有下载目录配置项**：下载位置固定为脚本所在目录下的 `download\`。

## 下载位置

- 单条：`<程序目录>\download\<标题>.mp4`（抖音为 `作者 - 作品ID.mp4`）
- 合集：`<程序目录>\download\<合集标题>\01 - <标题>.mp4`

## 命令行参数

```
douyin_dl.py [--playlist] [--items 1-5] [--height 1080] [链接...]
```

- `--playlist` / `-p`：按合集下载（抖音不支持合集，会提示按单条处理）
- `--items`：只下指定条目，如 `1-3,5`
- `--height` / `-q`：本次运行的画质上限

## 常见问题

- **抖音提示“浏览器调试端口没有就绪”**：确认装了 Chrome 或 Edge；杀毒软件可能拦截本地调试端口，把程序目录加入白名单。
- **YouTube 下载失败**：先在浏览器里确认代理能打开 YouTube，再检查 config.ini 的 `proxy_youtube`。
- **B站只有 480P**：高清需要大会员登录 cookie；在 Firefox 里登录 B站后重试。
- **提示读不到 cookie**：Chrome / Edge 127+ 默认开启 App-Bound Encryption，yt-dlp 解不开（`Failed to decrypt with DPAPI`）；请改用 Firefox。
- **便携包被 SmartScreen 拦**：右键 zip → 属性 → 勾选“解除锁定”，再解压。
- **文件名被截断**：正常，程序用 `--trim-filenames 120` 防止路径过长。

## 已知限制

- 仅供个人备份使用，请遵守各站点服务条款与版权规定。
- 抖音网页接口需要页面 JS 产生的签名，脚本通过无头浏览器代签；接口或风控变化可能随时失效。
- 不支持 DRM 保护的内容（Netflix、Disney+ 等）。
- 抖音需要本机装有 Chromium 内核浏览器，便携包不包含浏览器。

## 版本

- **v1.3**：下载目录固定为程序目录下的 `download\`，不再读取系统“下载”文件夹与 `download_dir` 配置。
- **v1.2**：两个 bat 改为纯 ASCII，修掉 cmd 在 UTF-8 代码页下误解析中文行的问题。
- **v1.1**：cookie 读取固定优先 Firefox；使用说明新增登录状态章节。
- **v1.0**：首次整合包，内嵌 Python 3.13 + yt-dlp + ffmpeg + node。
