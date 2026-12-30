@echo off
cd /d "%~dp0"
echo 正在启动 douyin-notes 网页版（http://127.0.0.1:5178）...
start "" http://127.0.0.1:5178
py -3 -m api.app --host 127.0.0.1 --port 5178
pause
