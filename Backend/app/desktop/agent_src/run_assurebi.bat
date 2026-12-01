@echo off
REM One click: opens the model in Power BI Desktop, refreshes it, runs the queries, uploads the results.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0run_assurebi.ps1" %*
echo.
pause
