@echo off
setlocal EnableExtensions
chcp 65001 >nul
set "KLASOR=%~dp0"
echo Meta AI Toplu Indirici 2.1
echo Chrome Uzantilar ekraninda eski 2.0 surumunu kapatin.
echo Gelistirici modu - Paketlenmemis oge yukle - su klasoru secin:
echo "%KLASOR%"
start "" explorer.exe "%KLASOR%"
if exist "%ProgramFiles%\Google\Chrome\Application\chrome.exe" goto chrome64
if exist "%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe" goto chrome32
if exist "%LocalAppData%\Google\Chrome\Application\chrome.exe" goto chromeuser
echo Chrome adres cubuguna chrome://extensions yazin.
goto finish
:chrome64
start "" "%ProgramFiles%\Google\Chrome\Application\chrome.exe" "chrome://extensions/"
goto finish
:chrome32
start "" "%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe" "chrome://extensions/"
goto finish
:chromeuser
start "" "%LocalAppData%\Google\Chrome\Application\chrome.exe" "chrome://extensions/"
:finish
echo Kurulumdan sonra Meta AI kutuphane sekmesini F5 ile yenileyin.
pause
