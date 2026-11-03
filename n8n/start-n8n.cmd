@echo off
:: Start local n8n for vault (npm install in D:\n8n-local, no Docker).
:: Uses a portable Node 24 in D:\n8n-local\node (n8n 2.x needs Node >= 24);
:: the system Node install is left alone.
:: Editor: http://localhost:5678
:: From n8n, reach vault on this PC at http://127.0.0.1:<vault port>

set N8N_HOME=D:\n8n-local
set N8N_USER_FOLDER=%N8N_HOME%\data
set N8N_PORT=5678
set N8N_LISTEN_ADDRESS=127.0.0.1
set N8N_HOST=localhost
set N8N_PROTOCOL=http
set WEBHOOK_URL=http://localhost:5678/
set GENERIC_TIMEZONE=Africa/Lagos
set TZ=Africa/Lagos
set N8N_DIAGNOSTICS_ENABLED=false
set N8N_PERSONALIZATION_ENABLED=false
set N8N_ENFORCE_SETTINGS_FILE_PERMISSIONS=false

set PATH=%N8N_HOME%\node;%PATH%

cd /d "%N8N_HOME%"
"%N8N_HOME%\node\node.exe" "%N8N_HOME%\node_modules\n8n\bin\n8n" start >> "%N8N_HOME%\n8n.log" 2>&1
