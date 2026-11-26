@echo off
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (echo Rode o Executar Capta.bat primeiro. & pause & exit /b 1)
.venv\Scripts\python -m pip install -U --only-binary=:all: -r requirements.txt
pause
