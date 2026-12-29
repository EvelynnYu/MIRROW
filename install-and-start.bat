@echo off
chcp 65001 >nul
setlocal EnableExtensions

echo ==================================================
echo   MIRROW One-Click Install ^& Launch (Windows)
echo ==================================================
echo.

set "ROOT=%~dp0"
if "%ROOT:~-1%"=="\" set "ROOT=%ROOT:~0,-1%"

where python >nul 2>nul
if errorlevel 1 (
    echo [ERROR] Python 3.11+ was not found in PATH.
    echo Please install Python 3.11+ from https://www.python.org/downloads/ and check "Add Python to PATH".
    pause
    exit /b 1
)

where npm >nul 2>nul
if errorlevel 1 (
    echo [ERROR] Node.js 22.12+ / npm was not found in PATH.
    echo Please install Node.js 22.12+ LTS from https://nodejs.org/ and try again.
    pause
    exit /b 1
)

set "BACKEND_DIR=%ROOT%\ai-chat-backend"
set "FRONTEND_DIR=%ROOT%\ai-chat-frontend"
set "VENV_PYTHON=%BACKEND_DIR%\.venv\Scripts\python.exe"

echo [1/4] Preparing Python virtual environment...
if not exist "%VENV_PYTHON%" (
    python -m venv "%BACKEND_DIR%\.venv"
    if errorlevel 1 (
        echo [ERROR] Failed to create Python .venv.
        pause
        exit /b 1
    )
)

echo [2/4] Installing full core backend dependencies ^(including local semantic memory retrieval via requirements-core.txt; first run may take several minutes^)...
"%VENV_PYTHON%" -m pip install -r "%BACKEND_DIR%\requirements-core.txt"
if errorlevel 1 (
    echo [ERROR] Failed to install backend core dependencies.
    pause
    exit /b 1
)

if not exist "%BACKEND_DIR%\.env" (
    echo [INFO] Creating initial .env from .env.example...
    copy /Y "%BACKEND_DIR%\.env.example" "%BACKEND_DIR%\.env" >nul
)

echo [3/4] Checking frontend dependencies...
if not exist "%FRONTEND_DIR%\node_modules" (
    pushd "%FRONTEND_DIR%"
    call npm install
    if errorlevel 1 (
        popd
        echo [ERROR] npm install failed.
        pause
        exit /b 1
    )
    popd
)

echo [4/4] Starting MIRROW backend ^(port 8005^) and frontend ^(port 5173^)...
"%VENV_PYTHON%" -B "%ROOT%\scripts\launch_verify.py" launch-windows --backend-dir "%BACKEND_DIR%" --frontend-dir "%FRONTEND_DIR%" --venv-python "%VENV_PYTHON%"
if errorlevel 1 (
    echo [ERROR] MIRROW failed startup verification. See details above.
    pause
    exit /b 1
)

echo.
echo [OK] MIRROW is ready at http://127.0.0.1:5173
echo      First launch opens the 3-step Quick Setup wizard in your browser.
echo      Semantic memory model download/verify/enable can be completed inside Step 3.
echo.
pause
