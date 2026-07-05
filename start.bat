@echo off
cd /d "%~dp0"
echo ====================================
echo Starting Quant Web Server ...
echo Open http://localhost:8088 in browser
echo ====================================
python -m qsys.cli serve --host 0.0.0.0 --port 8088
pause
