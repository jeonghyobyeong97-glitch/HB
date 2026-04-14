"""
ICMU 설비 데이터 → Google Sheets 자동 업로드
- 당일 데이터만 유지 (이전 데이터 자동 삭제)
- Result = FAIL 행 노란색 음영 자동 적용
- 5분마다 실행
"""

import os
import glob
import time
import traceback
import pandas as pd
import gspread
from google.oauth2.service_account import Credentials
from datetime import datetime

# ──────────────────────────────────────────
# ★ 설정 (각 설비 PC마다 이 부분만 수정)
# ──────────────────────────────────────────
CONFIG = {
    "설비명"        : "설비_ICMU",
    "CSV_폴더"      : r"C:\MES\BACKUP_DIR",
    "인증파일"      : r"C:\MES\PBA_Monitor\credentials.json",
    "스프레드시트ID": "1axBJEtCerGlZgJLVC7ADFuYlrhvEUSut93IwNBefpzU",
    "실행간격(초)"  : 300,
    "알람_임계값(%)": 3.0,
}
# ──────────────────────────────────────────

# ICMU CSV 날짜 컬럼 및 포맷 (YYYYMMDDHHMMSS 정수형)
DATE_COL    = 'INSPECTION DATE'
DATE_FMT    = '%Y%m%d%H%M%S'
# 결과값: PASS / FAIL
PASS_VAL    = 'PASS'
FAIL_VAL    = 'FAIL'


# ══════════════════════════════════════════
# 공통 유틸
# ══════════════════════════════════════════

def log(msg):
    now  = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    text = f"[{now}] {msg}"
    print(text)
    log_path = r"C:\MES\PBA_Monitor\upload_log_ICMU.txt"
    try:
        with open(log_path, 'a', encoding='utf-8') as f:
            f.write(text + '\n')
    except Exception:
        pass


# ══════════════════════════════════════════
# CSV 읽기
# ══════════════════════════════════════════

def get_today_csv(folder, car_type=''):
    """오늘 날짜(YYYYMMDD)가 파일명에 포함된 CSV 반환.
    파일명 형식: {차종}_{YYYYMMDD}_{HHMMSS}_{???}.csv
    car_type 지정 시 해당 차종 파일만 필터링.
    """
    today   = datetime.now().strftime("%Y%m%d")
    pattern = os.path.join(folder, "*.csv")
    files   = sorted(glob.glob(pattern))
    files   = [
        f for f in files
        if f"_{today}_" in os.path.basename(f)
        and os.path.basename(f).startswith(car_type)
    ]
    log(f"[CSV] 오늘({today}) 파일 {len(files)}개: {[os.path.basename(f) for f in files]}")
    return files


def read_today_data(file_list):
    """CSV 읽기 + 헤더 중복 행 제거 + 시간순 정렬"""
    if not file_list:
        log("[읽기] 파일 없음")
        return pd.DataFrame()

    df_list = []
    for filepath in file_list:
        try:
            df = pd.read_csv(filepath, encoding='cp949', dtype=str)
            df_list.append(df)
            log(f"[읽기] {os.path.basename(filepath)} → {len(df)}행")
        except Exception as e:
            log(f"[읽기] 실패: {os.path.basename(filepath)} → {e}")

    if not df_list:
        return pd.DataFrame()

    merged = pd.concat(df_list, ignore_index=True)

    # ① 헤더 중복 행 제거 (DATE_COL 값이 컬럼명과 같은 행)
    if DATE_COL in merged.columns:
        before = len(merged)
        merged = merged[merged[DATE_COL].astype(str).str.strip() != DATE_COL]
        dropped = before - len(merged)
        if dropped:
            log(f"[읽기] 헤더 중복 행 {dropped}건 제거")

    # ② LOT 컬럼 헤더 중복 제거 (보조 방어)
    if 'LOT' in merged.columns:
        merged = merged[merged['LOT'] != 'LOT']

    # ③ 시간순 정렬 (YYYYMMDDHHMMSS 문자열 → 사전순 = 시간순, 원본 값 유지)
    if DATE_COL in merged.columns:
        merged[DATE_COL] = merged[DATE_COL].astype(str).str.strip()
        merged = merged.sort_values(DATE_COL, ascending=True)

    log(f"[읽기] 완료: 총 {len(merged)}행")
    return merged.reset_index(drop=True)


# ══════════════════════════════════════════
# 통계 계산
# ══════════════════════════════════════════

def calc_stats(df):
    """당일 전체 통계 (FAIL 기준)"""
    result_col = next(
        (c for c in ['Result', 'RESULT', 'TOTAL_RESULT'] if c in df.columns), None
    )
    if result_col is None:
        log("[통계] Result 컬럼 없음")
        return None

    col    = df[result_col].astype(str).str.strip().str.upper()
    total  = len(df)
    passes = int((col == PASS_VAL).sum())
    fails  = int((col == FAIL_VAL).sum())        # ★ FAIL 기준
    rate   = round(fails / total * 100, 2) if total > 0 else 0

    result = {
        'total': total, 'pass': passes,
        'fail': fails,  'rate': rate,
        'result_col': result_col,
    }
    log(f"[통계] {result}")
    return result


def calc_hourly(df, result_col):
    """시간대별 집계 (FAIL 기준, DATE_COL = YYYYMMDDHHMMSS 숫자형)"""
    rows = []
    if DATE_COL not in df.columns or result_col not in df.columns:
        return rows

    df2 = df.copy()

    # YYYYMMDDHHMMSS 숫자 → datetime
    df2['_hour'] = pd.to_datetime(
        df2[DATE_COL].astype(str).str.strip(), format=DATE_FMT, errors='coerce'
    ).dt.hour

    df2 = df2.dropna(subset=['_hour'])
    df2[result_col] = df2[result_col].astype(str).str.strip().str.upper()

    for hour, grp in df2.groupby('_hour', sort=True):
        h_total = len(grp)
        h_pass  = int((grp[result_col] == PASS_VAL).sum())
        h_fail  = int((grp[result_col] == FAIL_VAL).sum())   # ★ FAIL 기준
        h_rate  = round(h_fail / h_total * 100, 2) if h_total > 0 else 0
        rows.append([f"{int(hour):02d}시", h_total, h_pass, h_fail, h_rate])

    return rows


# ══════════════════════════════════════════
# Google Sheets 연결
# ══════════════════════════════════════════

def connect_sheets():
    log("[연결] Google Sheets 인증 시작")
    try:
        client = gspread.service_account(filename=CONFIG['인증파일'])
        sheet  = client.open_by_key(CONFIG['스프레드시트ID'])
        log("[연결] 성공")
        return sheet
    except Exception as e:
        log(f"[연결] 실패: {e}")
        raise


def get_or_create_ws(sheet, name, rows=5000, cols=70):
    try:
        return sheet.worksheet(name)
    except gspread.exceptions.WorksheetNotFound:
        log(f"[시트] '{name}' 없음 → 신규 생성")
        return sheet.add_worksheet(title=name, rows=rows, cols=cols)


def col_to_letter(idx):
    """0-based 컬럼 인덱스 → 알파벳 (0=A, 26=AA ...)"""
    result = ''
    idx += 1
    while idx > 0:
        idx, r = divmod(idx - 1, 26)
        result = chr(65 + r) + result
    return result


# ══════════════════════════════════════════
# 설비 원본 시트 업로드
# ══════════════════════════════════════════

def apply_fail_highlight(spreadsheet, sheet_name, df):
    """Result = FAIL 행 전체 노란색 음영 적용"""
    if df.empty:
        return
    result_col = next(
        (c for c in ['Result', 'RESULT', 'TOTAL_RESULT'] if c in df.columns), None
    )
    if result_col is None:
        log(f"[서식] Result 컬럼 없음 ({sheet_name})")
        return
    try:
        ws       = spreadsheet.worksheet(sheet_name)
        sheet_id = ws.id
        col_ltr  = col_to_letter(df.columns.tolist().index(result_col))

        # 기존 조건부 서식 일괄 삭제
        del_reqs = [
            {'deleteConditionalFormatRule': {'sheetId': sheet_id, 'index': i}}
            for i in range(20, -1, -1)
        ]
        try:
            spreadsheet.batch_update({'requests': del_reqs})
        except Exception:
            pass

        # ★ FAIL 행 노란색 적용
        spreadsheet.batch_update({'requests': [{
            'addConditionalFormatRule': {
                'rule': {
                    'ranges': [{
                        'sheetId':       sheet_id,
                        'startRowIndex': 1,      # 헤더(1행) 제외
                        'endRowIndex':   50000,
                    }],
                    'booleanRule': {
                        'condition': {
                            'type':   'CUSTOM_FORMULA',
                            'values': [{'userEnteredValue': f'=UPPER(TRIM(${col_ltr}2))="{FAIL_VAL}"'}]
                        },
                        'format': {
                            'backgroundColor': {'red': 1.0, 'green': 1.0, 'blue': 0.4}
                        }
                    }
                },
                'index': 0
            }
        }]})
        log(f"[서식] FAIL 음영 적용: {sheet_name} ({col_ltr}열)")
    except Exception as e:
        log(f"[서식] 조건부 서식 오류 ({sheet_name}): {e}")


def upload_raw_data(sheet, df):
    """설비 원본 시트: 당일 데이터 전체 교체"""
    equip = CONFIG['설비명']
    log(f"[원본] '{equip}' 시트 업로드 시작")

    ws = get_or_create_ws(sheet, equip)

    # 빈 행/열 완전 초기화 후 업로드
    try:
        ws.resize(rows=1, cols=1)
    except Exception as e:
        log(f"[원본] resize 알림(무시): {e}")
    ws.clear()

    if df.empty:
        ws.update(values=[['데이터 없음']], range_name='A1')
        log("[원본] 데이터 없음")
        return

    data = [df.columns.tolist()] + df.fillna('').astype(str).values.tolist()
    ws.update(values=data, range_name='A1')
    log(f"[원본] 업로드 완료: {len(df)}건")

    apply_fail_highlight(sheet, equip, df)


# ══════════════════════════════════════════
# ICMU 전용 요약 시트
# ══════════════════════════════════════════

def upload_summary(sheet, df, stats):
    """ICMU요약 탭 갱신.
    구성:
      ▶ 전체 현황    — 총수 / PASS / FAIL / 불량률
      ▶ 시간대별 현황 — 시간별 PASS / FAIL / 불량률
    """
    ws      = get_or_create_ws(sheet, "ICMU요약", rows=5000, cols=10)
    today   = datetime.now().strftime("%Y-%m-%d")
    updated = datetime.now().strftime("%H:%M:%S")
    equip   = CONFIG['설비명']

    # ── 전체 현황 행 ──
    my_row = [
        equip,
        stats['total'] if stats else 0,
        stats['pass']  if stats else 0,
        stats['fail']  if stats else 0,    # ★ FAIL 집계값
        f"{stats['rate']}%" if stats else '0%',
    ]

    # ── 시간대별 현황 (FAIL 기준) ──
    result_col  = stats['result_col'] if stats else None
    hourly_rows = []
    if not df.empty and result_col:
        df_rc = df.copy()
        # result_col 이 'Result' 가 아닌 경우 통일
        if result_col != 'Result':
            df_rc = df_rc.rename(columns={result_col: 'Result'})
        hourly_rows = calc_hourly(df_rc, 'Result')

    # ── 레이아웃 조립 ──
    S1 = ['══════════════', '══════════', '══════', '══════', '══════════']
    S2 = ['──────────────', '──────────', '──────', '──────', '──────────']

    out = [
        S1,
        ['ICMU 당일 생산 현황', '', '', '', ''],
        ['기준일', today, '최종 업데이트', updated, ''],
        S1,
        ['', '', '', '', ''],
        ['▶ 전체 현황', '', '', '', ''],
        ['설비명', '총검사수', 'PASS', 'FAIL', '불량률(%)'],   # ★ 헤더도 FAIL
        my_row,
        S1,
        ['', '', '', '', ''],
        ['▶ 시간대별 현황 (FAIL 기준)', '', '', '', ''],         # ★ 헤더도 FAIL
        ['시간', '총수', 'PASS', 'FAIL', '불량률(%)'],
        S2,
    ]
    out.extend(hourly_rows if hourly_rows else [['데이터 없음', '', '', '', '']])
    out.append(S1)

    ws.clear()
    ws.update(range_name='A1', values=out)
    log(
        f"[요약] ICMU요약 갱신 완료 → "
        f"총:{my_row[1]} PASS:{my_row[2]} FAIL:{my_row[3]} 불량률:{my_row[4]}"
    )


# ══════════════════════════════════════════
# 메인 실행
# ══════════════════════════════════════════

def run_once():
    log(f"===== [{CONFIG['설비명']}] 당일 현황 갱신 시작 =====")

    files = get_today_csv(CONFIG['CSV_폴더'])
    df    = read_today_data(files)
    stats = calc_stats(df)

    sheet = connect_sheets()
    upload_raw_data(sheet, df)
    upload_summary(sheet, df, stats)

    log("===== 완료 =====\n")


def run_loop():
    log(f"ICMU 자동 업로드 시작 → {CONFIG['실행간격(초)']}초마다 당일 데이터 갱신")
    log(f"CSV 경로: {CONFIG['CSV_폴더']} (읽기 전용)")
    while True:
        try:
            run_once()
        except Exception as e:
            log(f"[오류] {type(e).__name__}: {e}\n{traceback.format_exc()}")
        log(f"다음 실행까지 {CONFIG['실행간격(초)']}초 대기")
        time.sleep(CONFIG['실행간격(초)'])


if __name__ == '__main__':
    run_loop()
