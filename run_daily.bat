@echo off
REM Daily: fetch new uploads -> transcribe -> summarize -> post by topic.
cd /d "%~dp0"
echo ==== ofmbank run %DATE% %TIME% ==== >> log.txt
".\venv\Scripts\python.exe" pipeline.py >> log.txt 2>&1
