@echo off
setlocal
chcp 65001 > nul
cd /d "%~dp0"
where python > nul 2>&1
if errorlevel 1 (
  echo Python bulunamadı. Python 3.11 veya üzerini kurun ve komut yoluna ekleyin.
  if "%~1"=="" pause
  exit /b 1
)
python -m meta_ai_center.launcher %*
set "META_AI_LAUNCH_EXIT=%ERRORLEVEL%"
if not "%META_AI_LAUNCH_EXIT%"=="0" if "%~1"=="" pause
exit /b %META_AI_LAUNCH_EXIT%
