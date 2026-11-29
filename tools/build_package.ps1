# 视频下载器 整合包构建脚本
#   用法（在 PowerShell 里）： powershell -ExecutionPolicy Bypass -File tools\build_package.ps1
#   产物：dist\视频下载器\ 目录，以及 dist\视频下载器_v1.0.zip
param(
    [string]$YtDlp = "C:\Users\jsszb\yt-dlp\yt-dlp.exe",
    [string]$Node  = "C:\nvm4w\nodejs\node.exe",
    [string]$PyExe = "",
    [string]$PythonVersion = "3.13.13",
    [string]$Version = "1.0",
    [string]$Proxy = "http://127.0.0.1:7890"
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot          # 项目目录（douyin-downloader）
$DistRoot = Join-Path $Root "dist"
$Pkg = Join-Path $DistRoot "视频下载器"

if (-not $Pkg.StartsWith($DistRoot + [IO.Path]::DirectorySeparatorChar)) {
    throw "输出路径异常：$Pkg"
}
if (-not $PyExe) {
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if (-not $cmd) { throw "找不到 python，请用 -PyExe 指定" }
    $PyExe = $cmd.Source
}

Write-Host "== 1/6 准备目录" -ForegroundColor Cyan
if (Test-Path $Pkg) { Remove-Item -Recurse -Force $Pkg }
New-Item -ItemType Directory -Force -Path $Pkg, (Join-Path $Pkg "runtime"), (Join-Path $Pkg "bin") | Out-Null

$tmp = Join-Path $env:TEMP "vd-build"
if (Test-Path $tmp) { Remove-Item -Recurse -Force $tmp }
New-Item -ItemType Directory -Force -Path $tmp | Out-Null

function Get-File([string]$Url, [string]$Out) {
    foreach ($px in @($Proxy, "")) {
        if ($px) {
            & $PyExe (Join-Path $PSScriptRoot "fetch.py") $Url $Out $px
        } else {
            & $PyExe (Join-Path $PSScriptRoot "fetch.py") $Url $Out
        }
        if ($LASTEXITCODE -eq 0 -and (Test-Path $Out) -and (Get-Item $Out).Length -gt 1000000) { return }
        Write-Host "   重试另一种网络路径…" -ForegroundColor DarkYellow
    }
    throw "下载失败：$Url"
}

Write-Host "== 2/6 拷贝 yt-dlp / node" -ForegroundColor Cyan
Copy-Item $YtDlp (Join-Path $Pkg "bin\yt-dlp.exe") -Force
Copy-Item $Node  (Join-Path $Pkg "bin\node.exe")  -Force

Write-Host "== 3/6 下载 Python embeddable $PythonVersion" -ForegroundColor Cyan
$pyZip = Join-Path $tmp "python-embed.zip"
$embed = "python-$PythonVersion-embed-amd64.zip"
Get-File "https://registry.npmmirror.com/-/binary/python/$PythonVersion/$embed" $pyZip
Expand-Archive -Path $pyZip -DestinationPath (Join-Path $Pkg "runtime") -Force

Write-Host "== 4/6 下载 ffmpeg essentials（约 114 MB）" -ForegroundColor Cyan
$ffZip = Join-Path $tmp "ffmpeg-essentials.zip"
Get-File "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip" $ffZip
Expand-Archive -Path $ffZip -DestinationPath (Join-Path $tmp "ff") -Force
$ff = Get-ChildItem (Join-Path $tmp "ff") -Recurse -Filter "ffmpeg.exe" | Select-Object -First 1
$fp = Get-ChildItem (Join-Path $tmp "ff") -Recurse -Filter "ffprobe.exe" | Select-Object -First 1
if (-not $ff) { throw "压缩包里没找到 ffmpeg.exe" }
Copy-Item $ff.FullName (Join-Path $Pkg "bin\ffmpeg.exe") -Force
if ($fp) { Copy-Item $fp.FullName (Join-Path $Pkg "bin\ffprobe.exe") -Force }

Write-Host "== 5/6 拷贝脚本与说明" -ForegroundColor Cyan
foreach ($item in @("douyin_dl.py", "双击运行下载器.bat", "双击下载合集.bat", "config.ini", "使用说明.txt")) {
    Copy-Item (Join-Path $Root $item) (Join-Path $Pkg $item) -Force
}

Write-Host "== 6/6 自检 + 打包" -ForegroundColor Cyan
& (Join-Path $Pkg "runtime\python.exe") -c "import sys, json, urllib.request, subprocess, ctypes; print('  embedded python', sys.version.split()[0])"
if ($LASTEXITCODE -ne 0) { throw "包内 Python 无法运行" }
& (Join-Path $Pkg "bin\yt-dlp.exe") --version | ForEach-Object { "  yt-dlp $_" }
& (Join-Path $Pkg "bin\node.exe") -v | ForEach-Object { "  node $_" }
& (Join-Path $Pkg "bin\ffmpeg.exe") -version | Select-Object -First 1 | ForEach-Object { "  $_" }

$zip = Join-Path $DistRoot ("视频下载器_v" + $Version + ".zip")
if (Test-Path $zip) { Remove-Item -Force $zip }
& $PyExe (Join-Path $PSScriptRoot "make_zip.py") $Pkg $zip
if ($LASTEXITCODE -ne 0) { throw "打包失败" }

Write-Host ""
Write-Host "完成：" -ForegroundColor Green
Write-Host "  目录 $Pkg"
Write-Host "  压缩包 $zip"
Get-ChildItem $Pkg | ForEach-Object { "  {0,-16} {1,10:N1} MB" -f $_.Name, ($(if ($_.PSIsContainer) { (Get-ChildItem $_.FullName -Recurse -File | Measure-Object Length -Sum).Sum } else { $_.Length }) / 1MB) }
