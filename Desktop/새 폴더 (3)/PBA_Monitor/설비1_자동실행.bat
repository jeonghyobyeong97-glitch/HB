@echo off
title PBA 설비1 자동 업로드
echo ================================
echo  PBA 설비1 Google Sheets 업로드
echo  시작 시간: %date% %time%
echo ================================

:: Python 패키지 설치 확인
pip install gspread pandas google-auth -q

:: 스크립트 실행
python C:\MES\PBA_Monitor\pba_uploader.py

pause
