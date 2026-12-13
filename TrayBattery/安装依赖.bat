@echo off
chcp 65001 >nul
rem 安装/修复依赖（首次使用或换电脑时运行一次）
cd /d "%~dp0"
echo 正在安装依赖：pystray pillow hidapi ...
python -m pip install pystray pillow hidapi
echo.
echo 完成！请运行「启动电量小工具.bat」。
pause
