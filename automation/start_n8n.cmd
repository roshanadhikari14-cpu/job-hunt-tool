@echo off
rem Starts n8n in the background for the job tool (localhost only). Logs: logs\n8n.log
set N8N_PORT=5678
set N8N_LISTEN_ADDRESS=127.0.0.1
set N8N_HOST=localhost
set N8N_SECURE_COOKIE=false
set GENERIC_TIMEZONE=Asia/Kolkata
set TZ=Asia/Kolkata
set N8N_DIAGNOSTICS_ENABLED=false
set N8N_VERSION_NOTIFICATIONS_ENABLED=false
set N8N_PERSONALIZATION_ENABLED=false
set EXECUTIONS_DATA_PRUNE=true
set EXECUTIONS_DATA_MAX_AGE=168
set DB_SQLITE_VACUUM_ON_STARTUP=true
cd /d "C:\Users\MY PC\n8n"
node node_modules\n8n\bin\n8n start >> "C:\Users\MY PC\linkedin\logs\n8n.log" 2>&1
