@echo off
setlocal
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" goto dependencies
where py >nul 2>nul
if errorlevel 1 goto usepython
py -3 -m venv ".venv"
if errorlevel 1 goto failed
goto dependencies
:usepython
python -m venv ".venv"
if errorlevel 1 goto failed
:dependencies
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check --only-binary=:all: -r requirements.txt
if errorlevel 1 goto failed
:launch
".venv\Scripts\python.exe" app.py
if errorlevel 1 goto failed
exit /b 0
:failed
echo Vault could not start. Use Python 3.11 or newer and check the message above.
pause
exit /b 1
