@echo off
:: ══════════════════════════════════════════════════════════
:: PBA Monitor 자동 시작 등록 스크립트
:: ★ 반드시 [마우스 우클릭 → 관리자 권한으로 실행] 하세요
:: ══════════════════════════════════════════════════════════

net session >nul 2>&1
if %errorlevel% neq 0 (
    echo [오류] 관리자 권한이 필요합니다.
    echo 이 파일을 마우스 우클릭 후 "관리자 권한으로 실행" 하세요.
    pause
    exit /b 1
)

set SCRIPT_DIR=C:\MES\PBA_Monitor
set TASK_FOLDER=PBA_Monitor

echo.
echo ══════════════════════════════════════════
echo  PBA Monitor 작업 스케줄러 등록
echo  설치 경로 : %SCRIPT_DIR%
echo ══════════════════════════════════════════
echo.

:: ── ICMU 업로더 등록 ─────────────────────────
:: 로그인 후 1분 지연 시작 (네트워크 안정화 대기)
schtasks /create ^
    /tn "%TASK_FOLDER%\ICMU_Uploader" ^
    /tr "cmd /c start \"ICMU 업로더\" /min \"%SCRIPT_DIR%\run_ICMU.bat\"" ^
    /sc onlogon ^
    /delay 0001:00 ^
    /rl HIGHEST ^
    /f > nul 2>&1

if %errorlevel% equ 0 (
    echo [OK] ICMU_Uploader 등록 완료
) else (
    echo [FAIL] ICMU_Uploader 등록 실패 - 경로를 확인하세요: %SCRIPT_DIR%\run_ICMU.bat
)

:: ── Bracket 업로더 등록 ──────────────────────
:: ICMU보다 30초 늦게 시작 (API quota 충돌 방지)
schtasks /create ^
    /tn "%TASK_FOLDER%\Bracket_Uploader" ^
    /tr "cmd /c start \"Bracket 업로더\" /min \"%SCRIPT_DIR%\run_Bracket.bat\"" ^
    /sc onlogon ^
    /delay 0001:30 ^
    /rl HIGHEST ^
    /f > nul 2>&1

if %errorlevel% equ 0 (
    echo [OK] Bracket_Uploader 등록 완료
) else (
    echo [FAIL] Bracket_Uploader 등록 실패 - 경로를 확인하세요: %SCRIPT_DIR%\run_Bracket.bat
)

echo.
echo ──────────────────────────────────────────
echo  등록 결과 확인:
echo  작업 스케줄러 ^> 작업 스케줄러 라이브러리 ^> %TASK_FOLDER%
echo ──────────────────────────────────────────
echo.
echo  [수동 테스트]
echo  schtasks /run /tn "%TASK_FOLDER%\ICMU_Uploader"
echo  schtasks /run /tn "%TASK_FOLDER%\Bracket_Uploader"
echo.
echo  [등록 삭제]
echo  schtasks /delete /tn "%TASK_FOLDER%\ICMU_Uploader" /f
echo  schtasks /delete /tn "%TASK_FOLDER%\Bracket_Uploader" /f
echo.
pause
