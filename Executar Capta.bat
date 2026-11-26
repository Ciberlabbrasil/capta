@echo off
chcp 65001 >nul
title Capta
cd /d "%~dp0" || exit /b 1
if exist .venv\instalado-v3.ok goto abrir

rem A transcricao ainda nao tem pacotes para o Python 3.15: procura uma versao compativel
set "PY="
for %%V in (3.13 3.12 3.14 3.11) do (
  py -%%V -c "import struct,sys; sys.exit(struct.calcsize('P') != 8)" >nul 2>nul && (set "PY=py -%%V" & goto instalar)
)
python -c "import struct,sys; sys.exit(not ((3,11) <= sys.version_info[:2] <= (3,14) and struct.calcsize('P') == 8))" >nul 2>nul && (set "PY=python" & goto instalar)
echo.
echo Nao encontrei um Python compativel. O Capta precisa do Python 3.13 de 64 bits.
echo Baixe o "Windows installer (64-bit)" do Python 3.13 em python.org/downloads/windows
echo Instale e abra este arquivo de novo. Nao precisa desinstalar o Python atual.
pause
exit /b 1

:instalar
echo Primeira execucao: instalando componentes com %PY%, aguarde...
rem apaga uma instalacao anterior incompleta (somente a pasta .venv do Capta)
if exist .venv rmdir /s /q .venv
if exist .venv goto emuso
%PY% -m venv .venv || goto falha
.venv\Scripts\python -m pip install --only-binary=:all: -r requirements.txt || goto falha
echo ok> .venv\instalado-v3.ok

:abrir
start "Capta" /min cmd /c ".venv\Scripts\python.exe app.py || pause"
exit /b

:emuso
echo Feche as outras janelas do Capta e tente de novo.
pause
exit /b 1

:falha
echo.
echo Falha na instalacao. Copie as mensagens acima para analise.
pause
exit /b 1
