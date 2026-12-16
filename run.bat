@echo off
chcp 65001 >nul
rem めんだこ水槽 起動用バッチ（初回は PySide6 を自動インストール）
cd /d %~dp0
py -3 -c "import PySide6" 2>nul
if errorlevel 1 (
    echo PySide6 をインストールしています...
    py -3 -m pip install PySide6
    if errorlevel 1 (
        echo.
        echo インストールに失敗しました。Python 3.13 が入っているか確認してください。
        pause
        exit /b 1
    )
)
start "" pyw -3 mendako.py
