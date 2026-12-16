@echo off
chcp 65001 >nul
rem めんだこ水槽 exe化バッチ（dist\Mendako.exe ができます）
cd /d %~dp0
py -3 -m pip install PySide6 pyinstaller
if errorlevel 1 (
    echo インストールに失敗しました。
    pause
    exit /b 1
)
py -3 -m PyInstaller --noconsole --onefile --name Mendako --add-data "mendako.png;." mendako.py
echo.
echo 完成しました: dist\Mendako.exe
pause
