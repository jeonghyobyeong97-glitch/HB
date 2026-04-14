@echo off
title PBA Monitor - Bracket 업로더
cd /d C:\MES\PBA_Monitor

:restart
echo [%date% %time%] Bracket 업로더 시작 >> C:\MES\PBA_Monitor\run_log_Bracket.txt
python pba_uploader_Bracket.py
echo [%date% %time%] Bracket 업로더 비정상 종료 - 10초 후 재시작 >> C:\MES\PBA_Monitor\run_log_Bracket.txt
timeout /t 10 /nobreak > nul
goto restart
