"""
PBA 설비 데이터 → Google Sheets 자동 업로드
- 당일 데이터만 유지 (이전 데이터 자동 삭제)
- 5분마다 실행 시 시트 전체 갱신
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
    "설비명"         : "설비1",
    "CSV_폴더"       : r"C:\MES\BACKUP_DIR",
    "인증파일"       : r"C:\MES\PBA_Monitor\credentials.json",
    "스프레드시트ID" : "1axBJEtCerGlZgJLVC7ADFuYlrhvEUSut93IwNBefpzU",
    "실행간격(초)"   : 300,
    "알람_임계값(%)" : 3.0,   # 이 값 이상이면 알람 표시
}
# ──────────────────────────────────────────

CHUNK_ROWS = 5000

import re


# ══════════════════════════════════════════
# 공통 유틸
# ══════════════════════════════════════════

def log(msg):
    now  = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    text = f"[{now}] {msg}"
    print(text)
    log_path = r"C:\MES\PBA_Monitor\upload_log.txt"
    try:
        with open(log_path, 'a', encoding='utf-8') as f:
            f.write(text + '\n')
    except Exception:
        pass


def api_retry(func, *args, max_retries=4, **kwargs):
    """
    Google Sheets API 호출 재시도 (quota / 네트워크 오류 대비).
    실패 시 2→4→8→16초 대기 후 재시도.
    """
    for attempt in range(max_retries):
        try:
            return func(*args, **kwargs)
        except gspread.exceptions.APIError as e:
            if attempt == max_retries - 1:
                raise
            wait = 2 ** (attempt + 1)
            log(f"  API 오류 재시도 {attempt+1}/{max_retries}: {e} → {wait}초 대기")
            time.sleep(wait)
        except Exception:
            raise


# ══════════════════════════════════════════
# CSV 읽기
# ══════════════════════════════════════════

def get_today_csv(folder):
    """오늘 날짜로 시작하는 CSV 파일 목록 반환. 없으면 최신 파일로 대체."""
    log(f"[CSV] 폴더 탐색: {folder}")
    today     = datetime.now().strftime("%Y%m%d")
    pattern   = os.path.join(folder, "*.csv")
    all_files = glob.glob(pattern)
    files     = [f for f in all_files if os.path.basename(f).startswith(today)]
    if not files and all_files:
        log("[CSV] 오늘 날짜 파일 없음 → 최신 파일 1개로 대체")
        files = [sorted(all_files)[-1]]
    log(f"[CSV] 대상 파일 {len(files)}개: {[os.path.basename(f) for f in files]}")
    return sorted(files)


def read_today_data(file_list):
    """CSV 읽기 + 헤더 중복 제거 + 합치기"""
    log("[읽기] CSV 파싱 시작")
    if not file_list:
        log("[읽기] 파일 없음 → 빈 DataFrame 반환")
        return pd.DataFrame()

    df_list = []
    for filepath in file_list:
        try:
            df = pd.read_csv(filepath, encoding='cp949')
            # 차종 컬럼 없으면 파일명에서 자동 추출
            if '차종' not in df.columns:
                df['차종'] = extract_car_type(filepath)
            df_list.append(df)
            log(f"[읽기] {os.path.basename(filepath)} → {len(df)}행")
        except Exception as e:
            log(f"[읽기] 실패: {os.path.basename(filepath)} → {e}")

    if not df_list:
        log("[읽기] 읽은 파일 없음 → 빈 DataFrame 반환")
        return pd.DataFrame()

    merged = pd.concat(df_list, ignore_index=True)

    # 헤더 중복 행 제거 (LOT 컬럼값이 "LOT"인 행)
    if 'LOT' in merged.columns:
        merged = merged[merged['LOT'] != 'LOT']

    # 시간순 정렬 (24시간 기준)
    if 'Date' in merged.columns:
        merged['Date'] = pd.to_datetime(merged['Date'], format='mixed', errors='coerce')
        nat_cnt = merged['Date'].isna().sum()
        if nat_cnt > 0:
            log(f"[읽기] 날짜 파싱 실패 {nat_cnt}건 (시간대 집계에서 제외)")
        merged = merged.sort_values('Date', ascending=True)
        merged['Date'] = merged['Date'].dt.strftime('%Y-%m-%d %H:%M:%S')

    log(f"[읽기] 완료: 총 {len(merged)}행")
    return merged.reset_index(drop=True)


def calc_stats(df):
    """당일 통계 계산 (PASS/FAIL/불량률)"""
    result_col = next((c for c in ['Result', 'RESULT', 'TOTAL_RESULT'] if c in df.columns), None)
    if result_col is None:
        log("[통계] Result 컬럼 없음 → None 반환")
        return None
    col    = df[result_col].astype(str).str.strip().str.upper()
    total  = len(df)
    passes = int((col == 'PASS').sum())
    fails  = int((col == 'FAIL').sum())
    rate   = round(fails / total * 100, 2) if total > 0 else 0
    result = {'total': total, 'pass': passes, 'fail': fails, 'rate': rate, 'result_col': result_col}
    log(f"[통계] {result}")
    return result


def calc_model_stats(df):
    """차종별 통계 계산 (PASS/FAIL/불량률)"""
    result_col = next((c for c in ['Result', 'RESULT', 'TOTAL_RESULT'] if c in df.columns), None)
    if result_col is None or '차종' not in df.columns:
        return []
    rows = []
    for model, grp in df.groupby('차종', sort=True):
        total  = len(grp)
        gcol   = grp[result_col].astype(str).str.strip().str.upper()
        passes = int((gcol == 'PASS').sum())
        fails  = int((gcol == 'FAIL').sum())
        rate   = round(fails / total * 100, 2) if total > 0 else 0
        rows.append([str(model), total, passes, fails, rate])
    return rows


# ══════════════════════════════════════════
# Google Sheets 연결
# ══════════════════════════════════════════

def connect_sheets():
    """
    Google Sheets 연결.
    gspread.service_account() 사용 (Client(auth=creds)보다 세션 안정성 높음).
    """
    log("[연결] Google Sheets 인증 시작")
    try:
        client = gspread.service_account(filename=CONFIG['인증파일'])
        sheet  = client.open_by_key(CONFIG['스프레드시트ID'])
        log("[연결] 성공")
        return sheet
    except Exception as e:
        log(f"[연결] 실패: {e}")
        raise


def get_or_create_ws(sheet, name, rows=2000, cols=70):
    """시트 탭 가져오기 (없으면 생성, 기본 2000행)"""
    try:
        return sheet.worksheet(name)
    except gspread.exceptions.WorksheetNotFound:
        log(f"[시트] '{name}' 없음 → 신규 생성 ({rows}행)")
        return sheet.add_worksheet(title=name, rows=rows, cols=cols)


def col_to_letter(idx):
    """0-based 컬럼 인덱스 → 알파벳 (0=A, 26=AA ...)"""
    result = ''
    idx += 1
    while idx > 0:
        idx, r = divmod(idx - 1, 26)
        result = chr(65 + r) + result
    return result


def extract_car_type(filepath):
    """파일명에서 차종 추출.
    형식: {차종}_{YYYYMMDD}_{HHMMSS}_{???}.csv
    예 : SP3k LHD_20260413_133930_0747.csv → 'SP3k LHD'
    """
    basename = os.path.basename(filepath)
    match    = re.match(r'^(.+?)_\d{8}_', basename)
    return match.group(1).strip() if match else '미분류'


# ══════════════════════════════════════════
# 설비 원본 시트 업로드
# ══════════════════════════════════════════

def apply_fail_highlight(spreadsheet, sheet_name, df):
    """FAIL 행 노란색 조건부 서식 적용"""
    if df.empty:
        return
    result_col = next((c for c in ['Result', 'RESULT', 'TOTAL_RESULT'] if c in df.columns), None)
    if result_col is None:
        log(f"[서식] Result 컬럼 없음 ({sheet_name})")
        return
    try:
        ws       = spreadsheet.worksheet(sheet_name)
        sheet_id = ws.id
        col_ltr  = col_to_letter(df.columns.tolist().index(result_col))

        # 기존 조건부 서식 일괄 삭제 (API 1회)
        del_reqs = [
            {'deleteConditionalFormatRule': {'sheetId': sheet_id, 'index': i}}
            for i in range(20, -1, -1)
        ]
        try:
            api_retry(spreadsheet.batch_update, {'requests': del_reqs})
        except Exception:
            pass  # 규칙 없어도 무시

        # FAIL 노란색 추가
        api_retry(spreadsheet.batch_update, {'requests': [{
            'addConditionalFormatRule': {
                'rule': {
                    'ranges': [{'sheetId': sheet_id, 'startRowIndex': 1, 'endRowIndex': 50000}],
                    'booleanRule': {
                        'condition': {
                            'type':   'CUSTOM_FORMULA',
                            'values': [{'userEnteredValue': f'=UPPER(TRIM(${col_ltr}2))="FAIL"'}]
                        },
                        'format': {'backgroundColor': {'red': 1.0, 'green': 1.0, 'blue': 0.4}}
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
    try:
        ws = get_or_create_ws(sheet, equip)
        log(f"[원본] clear() 실행")
        api_retry(ws.clear)
        time.sleep(1)

        if df.empty:
            api_retry(ws.update, values=[['데이터 없음']], range_name='A1')
            log(f"[원본] 데이터 없음 기록")
            return

        data = [df.columns.tolist()] + df.fillna('').astype(str).values.tolist()
        log(f"[원본] update() 실행 ({len(df)}행)")
        api_retry(ws.update, values=data, range_name='A1')
        log(f"[원본] 업로드 완료: {len(df)}건")
        time.sleep(1)

        apply_fail_highlight(sheet, equip, df)

    except Exception as e:
        log(f"[원본] 업로드 실패: {type(e).__name__}: {e}\n{traceback.format_exc()}")
        raise


# ══════════════════════════════════════════
# 다른 설비 시트 읽기 (시간대별 집계용)
# ══════════════════════════════════════════

def read_sheet_as_df(sheet, sheet_name):
    """설비 시트 → DataFrame (헤더 중복 제거 포함)"""
    try:
        ws     = sheet.worksheet(sheet_name)
        values = api_retry(ws.get_all_values)
        if not values or len(values) < 2:
            return pd.DataFrame()
        df = pd.DataFrame(values[1:], columns=values[0])
        df = df[df.iloc[:, 0] != values[0][0]]  # 헤더 중복 행 제거
        return df
    except Exception as e:
        log(f"[읽기] '{sheet_name}' 시트 읽기 실패(무시): {e}")
        return pd.DataFrame()


def get_all_equip_sheets(sheet):
    """설비 시트 목록 (시스템 시트 제외)"""
    SYSTEM = {'요약', '전체통합', 'PowerBI집계', 'Sheet1', 'Sheet2', 'Sheet3'}
    try:
        return [ws.title for ws in sheet.worksheets() if ws.title not in SYSTEM]
    except Exception as e:
        log(f"[시트목록] 조회 실패(무시): {e}")
        return []


def calc_hourly(df, result_col):
    """시간대별 집계 (24시간 기준, 0~23시)"""
    rows = []
    if 'Date' not in df.columns or result_col not in df.columns:
        return rows
    df2             = df.copy()
    df2['_dt']      = pd.to_datetime(df2['Date'], errors='coerce')
    df2['_hour']    = df2['_dt'].dt.hour
    df2             = df2.dropna(subset=['_hour'])
    df2[result_col] = df2[result_col].astype(str).str.strip().str.upper()
    for hour, grp in df2.groupby('_hour', sort=True):
        h_total = len(grp)
        h_pass  = int((grp[result_col] == 'PASS').sum())
        h_fail  = int((grp[result_col] == 'FAIL').sum())
        h_rate  = round(h_fail / h_total * 100, 2) if h_total > 0 else 0
        rows.append([f"{int(hour):02d}시", h_total, h_pass, h_fail, h_rate])
    return rows


# ══════════════════════════════════════════
# 요약 시트 업로드
# ══════════════════════════════════════════

def upload_summary(sheet, df, stats):
    """
    요약 시트 갱신.
    - 설비별 누적 현황과 시간대별 현황을 분리하여 기록
    - 기존 데이터 읽기 시 '시간' 관련 행 무시 (중복 방지)
    - 전체 합계 자동 계산 및 시트 레이아웃 조립
    """
    log("[요약] 시트 갱신 시작")
    equip   = CONFIG['설비명']
    today   = datetime.now().strftime("%Y-%m-%d")
    updated = datetime.now().strftime("%H:%M:%S")

    # ── 1. 요약 워크시트 확보 ──
    try:
        ws = get_or_create_ws(sheet, "요약", rows=200, cols=6)
        log("[요약] 워크시트 확보 완료")
    except Exception as e:
        log(f"[요약] 워크시트 접근 실패: {e}")
        return

    # ── 2. 기존 데이터 읽기 및 설비 데이터만 보존 ──
    existing_equip  = {}   # {설비명: [데이터]}
    existing_order  = []   # 순서 보존용
    try:
        log("[요약] 기존 데이터 읽기 및 필터링")
        all_values   = api_retry(ws.get_all_values)
        header_found = False
        
        for row in all_values:
            if not row: continue
            first_cell = str(row[0]).strip()
            
            if first_cell == '설비명':
                header_found = True
                continue
                
            if header_found:
                # [방어 로직] 설비명이 아닌 특수행, 시간행, 합계행 제외
                ignore_list = ('─', '═', '▶', '[', '전체합계', '시간')
                if any(first_cell.startswith(k) for k in ignore_list) or first_cell.endswith('시'):
                    continue
                
                # 순수 설비 데이터만 저장
                existing_equip[first_cell] = [first_cell] + [str(c).strip() for c in row[1:5]]
                if first_cell not in existing_order:
                    existing_order.append(first_cell)
                    
        log(f"[요약] 기존 설비 {len(existing_equip)}개 필터링 완료")
    except Exception as e:
        log(f"[요약] 기존 데이터 읽기 실패(빈 상태 진행): {e}")

    # ── 3. 현재 설비 데이터 갱신 ──
    is_new = equip not in existing_equip
    existing_equip[equip] = [
        equip,
        str(stats['total'] if stats else 0),
        str(stats['pass']  if stats else 0),
        str(stats['fail']  if stats else 0),
        str(stats['rate']  if stats else 0),
    ]
    if is_new:
        existing_order.append(equip)
    
    # ── 4. 설비별 요약 리스트 및 전체 합계 계산 ──
    sorted_rows = [existing_equip[k] for k in existing_order if k in existing_equip]
    t_total = t_pass = t_fail = 0
    for r in sorted_rows:
        try:
            t_total += int(float(str(r[1]).replace(',', '')))
            t_pass  += int(float(str(r[2]).replace(',', '')))
            t_fail  += int(float(str(r[3]).replace(',', '')))
        except: continue
    t_rate = round(t_fail / t_total * 100, 2) if t_total > 0 else 0

    # ── 5. 차종별 통계 계산 ──
    model_rows = calc_model_stats(df)

    # ── 6. 시간대별 집계 (모든 설비 시트 통합) ──
    log("[요약] 전체 설비 시간대별 합산 시작")
    result_col = stats['result_col'] if stats else 'Result'
    all_dfs = []
    
    # (1) 현재 설비 DF 준비
    if not df.empty:
        cur = df.copy()
        if result_col in cur.columns and result_col != 'Result':
            cur = cur.rename(columns={result_col: 'Result'})
        all_dfs.append(cur)
        
    # (2) 타 설비 시트 DF 읽기 및 통합
    for name in get_all_equip_sheets(sheet):
        if name == equip: continue
        other_df = read_sheet_as_df(sheet, name)
        if not other_df.empty:
            rc = next((c for c in ['Result', 'RESULT', 'TOTAL_RESULT'] if c in other_df.columns), None)
            if rc:
                if rc != 'Result': other_df = other_df.rename(columns={rc: 'Result'})
                all_dfs.append(other_df)
    
    combined = pd.concat(all_dfs, ignore_index=True) if all_dfs else pd.DataFrame()
    hourly_rows = calc_hourly(combined, 'Result') if not combined.empty and 'Result' in combined.columns else []

    # ── 7. 최종 시트 데이터 조립 ──
    S1 = ['══════════════', '══════════', '══════', '══════', '══════════']
    S2 = ['──────────────', '──────────', '──────', '──────', '──────────']
    
    out = [
        S1,
        ['PBA 공장 통합 생산 현황', '', '', '', ''],
        ['기준일', today, '최종업데이트', updated, ''],
        S1,
        ['', '', '', '', ''],
        ['▶ 설비별 누적 현황', '', '', '', ''],
        ['설비명', '총검사수', 'PASS', 'FAIL', '불량률(%)'],
    ]
    out.extend(sorted_rows)
    out += [
        S2,
        ['전체합계', t_total, t_pass, t_fail, f"{t_rate}%"],
        S1,
        ['', '', '', '', ''],
        ['▶ 시간대별 현황 (전체 설비 합산)', '', '', '', ''],
        ['시간', '총수', 'PASS', 'FAIL', '불량률(%)'],
        S2,
    ]
    
    if hourly_rows:
        out.extend(hourly_rows)
    else:
        out.append(['데이터 없음', '', '', '', ''])

    out.append(S1)

    # ── 차종별 현황 섹션 ──
    out += [
        ['', '', '', '', ''],
        ['▶ 차종별 현황', '', '', '', ''],
        ['차종', '총검사수', 'PASS', 'FAIL', '불량률(%)'],
        S2,
    ]
    if model_rows:
        out.extend(model_rows)
    else:
        out.append(['데이터 없음', '', '', '', ''])
    out.append(S1)

    # ── 알람 현황 섹션 ──
    threshold = CONFIG.get('알람_임계값(%)', 3.0)
    alarms = []
    for row in sorted_rows:
        try:
            rate = float(str(row[4]).replace('%', ''))
            if rate >= threshold:
                alarms.append([row[0], f"{rate}%", '⚠ 설비 불량률 초과'])
        except Exception:
            pass
    for row in model_rows:
        try:
            rate = float(row[4])
            if rate >= threshold:
                alarms.append([str(row[0]), f"{rate}%", '⚠ 차종 불량률 초과'])
        except Exception:
            pass

    out += [
        ['', '', '', '', ''],
        [f'▶ 알람 현황  (임계값: {threshold}% 이상)', '', '', '', ''],
        ['구분', '불량률', '상태', '', ''],
        S2,
    ]
    if alarms:
        out.extend([r + ['', ''] for r in alarms])
    else:
        out.append(['정상  (알람 없음)', '', '', '', ''])
    out.append(S1)

    # ── 8. 시트 쓰기 ──
    try:
        log(f"[요약] 시트 업데이트 실행 ({len(out)}행)")
        api_retry(ws.clear)
        time.sleep(1)
        api_retry(ws.update, values=out, range_name='A1')
        log("[요약] 업데이트 완료")
    except Exception as e:
        log(f"[요약] 쓰기 실패: {e}")
        
# ══════════════════════════════════════════
# 메인 실행
# ══════════════════════════════════════════

def run_once():
    log(f"{'='*10} [{CONFIG['설비명']}] 당일 갱신 시작 {'='*10}")

    # 1. CSV 읽기
    files = get_today_csv(CONFIG['CSV_폴더'])
    df    = read_today_data(files)
    stats = calc_stats(df)

    # 2. Google Sheets 연결
    sheet = connect_sheets()

    # 3. 설비 원본 시트 업로드
    upload_raw_data(sheet, df)
    time.sleep(2)  # API quota 보호 대기

    # 4. 요약 시트 갱신
    upload_summary(sheet, df, stats)

    log(f"{'='*10} 완료 {'='*10}\n")


def run_loop():
    log(f"자동 업로드 시작 → {CONFIG['실행간격(초)']}초 간격")
    log(f"CSV 경로: {CONFIG['CSV_폴더']}")
    while True:
        try:
            run_once()
        except Exception as e:
            log(f"[오류] {type(e).__name__}: {e}\n{traceback.format_exc()}")
        log(f"다음 실행까지 {CONFIG['실행간격(초)']}초 대기")
        time.sleep(CONFIG['실행간격(초)'])


if __name__ == '__main__':
    run_loop()
