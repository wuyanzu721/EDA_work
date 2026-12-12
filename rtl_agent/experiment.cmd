@echo off
setlocal
cd /d "%~dp0"
set "PATH=%~dp0..\..\tools\oss-cad-suite\bin;%~dp0..\..\tools\oss-cad-suite\lib;%PATH%"
set "PYTHONUTF8=1"
python experiment.py %*
exit /b %errorlevel%
