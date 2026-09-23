@echo off
setlocal
cd /d "C:\Users\Gary\Documents\job_search_tool"

if not exist "logs" mkdir "logs"

set "LOGFILE=logs\pipeline_cron.log"
echo ---------------------------------------------------- >> "%LOGFILE%"
echo [%date% %time%] Starting scheduled job search pipeline... >> "%LOGFILE%"

"C:\Users\Gary\AppData\Local\Programs\Python\Python314\python.exe" -m app.main >> "%LOGFILE%" 2>&1
"C:\Users\Gary\AppData\Local\Programs\Python\Python314\python.exe" -m app.ai_evaluate --limit 20 >> "%LOGFILE%" 2>&1

echo [%date% %time%] Pipeline run completed. >> "%LOGFILE%"
endlocal
