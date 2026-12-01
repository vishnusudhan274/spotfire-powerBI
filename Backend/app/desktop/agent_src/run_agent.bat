@echo off
REM Double-click after the .pbip is open in Power BI Desktop and the data is refreshed.
cd /d "%~dp0"
python assurebi_agent.py %*
echo.
pause
