@echo off
chcp 65001 >nul
title Video Downloader - Playlist
cd /d "%~dp0"
set "PYTHONHOME="
set "PYTHONPATH="

set "PYEXE="
set "PYARGS="
if exist "%~dp0runtime\python.exe" set "PYEXE=%~dp0runtime\python.exe"
if not defined PYEXE (
    where py >nul 2>nul
    if not errorlevel 1 (
        set "PYEXE=py"
        set "PYARGS=-3"
    )
)
if not defined PYEXE set "PYEXE=python"

"%PYEXE%" %PYARGS% "%~dp0douyin_dl.py" --playlist %*

if errorlevel 1 (
    echo.
    echo [ERROR] press any key to close this window...
    pause >nul
)
