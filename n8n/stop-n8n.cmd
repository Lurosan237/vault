@echo off
:: Stop the local n8n started by start-n8n.cmd (whatever is listening on 5678).
for /f "tokens=5" %%p in ('netstat -ano ^| findstr "127.0.0.1:5678" ^| findstr LISTENING') do taskkill /PID %%p /T /F
