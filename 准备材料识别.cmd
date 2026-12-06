@echo off
cd /d "%~dp0"
set "PY=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
if not exist "%PY%" set "PY=python"
if not exist ".venv-crawler\Scripts\python.exe" "%PY%" -m venv .venv-crawler
if errorlevel 1 goto failed
".venv-crawler\Scripts\python.exe" -m pip install -r tools\requirements-material.txt
if errorlevel 1 goto failed
echo Local PDF and image runtime is ready. No documents were sent online.
echo Scanned PDF also needs pdftoppm. See the material guide.
pause
exit /b 0
:failed
echo Setup failed. Read the material guide and check Python and network.
pause
exit /b 1
