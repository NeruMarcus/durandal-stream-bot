@echo off
chcp 65001 >nul
cd /d "%~dp0"
title DURANDAL // BOT + PANEL

set PYEXE=%~dp0venv\Scripts\python.exe
if exist "%PYEXE%" goto :have_python
where python >nul 2>nul
if errorlevel 1 goto :nopython
set PYEXE=python
echo   [WARN] venv not found, using system python.

:have_python
echo.
echo   =====================================================
echo    DURANDAL // BOT + PANEL
echo    PANEL : http://127.0.0.1:9740
echo   =====================================================
echo.

echo   Starting panel...
"%PYEXE%" -c "import subprocess,sys; subprocess.Popen([sys.executable, r'%~dp0panel.py'], creationflags=0x08000000, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)"
ping -n 3 127.0.0.1 >nul
"%PYEXE%" -c "import os; os.startfile('http://127.0.0.1:9740/')"

rem Если оверлей уже слушает 9733 — бот запущен, второй экземпляр не нужен.
"%PYEXE%" -c "import socket,sys;s=socket.socket();s.settimeout(1);sys.exit(0 if s.connect_ex(('127.0.0.1',9733))==0 else 1)"
if %errorlevel%==0 (
    echo   Bot already running - panel opened only.
    goto :end
)

echo   Starting bot...
"%PYEXE%" "%~dp0run_bot.py"

echo.
echo   Bot stopped. Panel is still running: http://127.0.0.1:9740
goto :end

:nopython
echo   [ERROR] python not found in PATH and venv is missing.

:end
pause
