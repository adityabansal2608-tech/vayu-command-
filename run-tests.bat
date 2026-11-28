@echo off
cd /d "%~dp0backend"
if not exist "..\.venv\Scripts\python.exe" ( echo Run start.bat once first. & pause & exit /b 1 )
set PYTHONPATH=.
"..\.venv\Scripts\python.exe" tests\test_core.py
pause
