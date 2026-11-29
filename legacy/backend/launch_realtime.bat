@echo off
set AIRTRACE_REALTIME=1
cd /d "E:\Airtrace\AIRTRACE\backend"
"C:\Users\Vishnu\AppData\Local\Programs\Python\Python313\python.exe" -m uvicorn main:app --host 0.0.0.0 --port 8080 > "%TEMP%\airtrace_backend2.log" 2>&1
