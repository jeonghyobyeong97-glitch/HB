@echo off
title PBA 설비2 자동 업로드
echo ================================
echo  PBA 설비2 Google Sheets 업로드
echo  시작 시간: %date% %time%
echo ================================

pip install gspread pandas google-auth -q

python C:\MES\PBA_Monitor\pba_uploader_설비2.py

pause
