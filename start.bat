@echo off
:: ============================================================
:: vault desktop launcher for Windows
:: Double-click this file to start the web UI.
:: Auto-installs everything the first time.
:: ============================================================

title vault
cd /d "%~dp0"

chcp 65001 >nul

echo.
echo  ========================================
echo   vault is starting...
echo  ========================================
echo.

:: ---- 1. Check Python ----
where python >nul 2>nul
if errorlevel 1 goto :no_python
echo  [OK] Python found
echo.
goto :step2

:no_python
echo  [X] Python is not installed or not on your PATH.
echo      Download from https://python.org/downloads/
echo      IMPORTANT: tick "Add Python to PATH" during install.
echo.
pause
exit /b 1

:: ---- 2. Create venv if missing ----
:step2
if exist ".venv\Scripts\python.exe" goto :venv_ready
echo  [..] Creating virtual environment...
python -m venv .venv
if errorlevel 1 goto :venv_fail
echo  [OK] Venv created
goto :venv_done

:venv_fail
echo  [X] Failed to create venv
pause
exit /b 1

:venv_done
echo.

:venv_ready
echo  [OK] Venv ready
echo.

:: ---- 3. Install deps if missing ----
if exist ".venv\Scripts\streamlit.exe" goto :deps_ready
echo  [..] Installing dependencies. This may take a minute the first time.
call .venv\Scripts\activate.bat
python -m pip install --upgrade pip --quiet
if errorlevel 1 goto :install_fail
pip install streamlit python-dotenv --quiet
if errorlevel 1 goto :install_fail
pip install -e . --quiet
if errorlevel 1 goto :pkg_fail
echo  [OK] Dependencies installed
echo.
goto :deps_ready

:install_fail
echo  [X] Failed to install dependencies.
echo      Check your internet connection and try again.
pause
exit /b 1

:pkg_fail
echo  [X] Failed to install vault package.
pause
exit /b 1

:deps_ready
echo  [OK] Streamlit ready
echo.

:: ---- 4. Open browser ----
echo  [..] Opening browser to http://localhost:8501
start http://localhost:8501

:: ---- 5. Launch streamlit ----
echo  [..] Starting vault
echo.
echo      Press Ctrl+C in this window to stop.
echo.
.venv\Scripts\streamlit.exe run vault_ui.py --server.headless true --browser.gatherUsageStats false
if errorlevel 1 goto :streamlit_fail
goto :end

:streamlit_fail
echo.
echo  [X] vault crashed. See error above.
pause

:end
