@echo off
chcp 65001 > nul
cd /d C:\MES\PBA_Monitor

echo ================================
echo  PBA Monitor - Task Scheduler
echo ================================

schtasks /create /tn "PBA_설비1_업로드" /tr "pythonw C:\MES\PBA_Monitor\pba_uploader.py" /sc onlogon /ru "%USERNAME%" /f
echo [OK] 설비1 등록 완료

schtasks /create /tn "PBA_설비2_업로드" /tr "pythonw C:\MES\PBA_Monitor\pba_uploader_설비2.py" /sc onlogon /ru "%USERNAME%" /f
echo [OK] 설비2 등록 완료

schtasks /create /tn "PBA_Bracket_업로드" /tr "pythonw C:\MES\PBA_Monitor\pba_uploader_Bracket.py" /sc onlogon /ru "%USERNAME%" /f
echo [OK] Bracket 등록 완료

echo.
echo Done! PC 재시작 후 자동 실행됩니다.
pause
