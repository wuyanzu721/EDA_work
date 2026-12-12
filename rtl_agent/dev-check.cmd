@echo off
setlocal
cd /d "%~dp0"
set "PATH=%~dp0..\..\tools\oss-cad-suite\bin;%~dp0..\..\tools\oss-cad-suite\lib;%PATH%"
set "PYTHONUTF8=1"
python -m unittest discover -s tests -p "test_*.py"
if errorlevel 1 exit /b 1
python tests/test_selfcheck.py
exit /b %errorlevel%
