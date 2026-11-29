@echo off
REM Run the bot and restart it 30s after any exit. Log: data\bot.log
cd /d "%~dp0.."
set PYTHONUTF8=1
if not exist data mkdir data
:loop
echo [%date% %time%] starting bot >> data\bot.log
.venv\Scripts\fin-agent-discord.exe >> data\bot.log 2>&1
echo [%date% %time%] bot exited (code %errorlevel%), restarting in 30s >> data\bot.log
timeout /t 30 /nobreak > nul
goto loop
