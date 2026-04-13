"""
PBA 설비3 전용 업로드 스크립트
- 컬럼 구조: LOT NO / INSPECTION DATE / TOTAL_RESULT
- Unnamed/JUDGE 컬럼 자동 제거
- 중복 스캔 후 신규 데이터만 추가
- 요약/PowerBI 집계는 로컬 CSV 데이터로 직접 계산 (시트 재조회 없음)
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
# ★ 설정
# ──────────────────────────────────────────
CONFIG = {
    "설비명"        : "설비3",
    "CSV_폴더"      : r"C:\MES\BACKUP_DIR",                             # 설비3 CSV 폴더 경로
    "인증파일"       : r"C:\MES\PBA_Monitor\credentials.json",
    "스프레드시트ID" : "1axBJEtCerGlZgJLVC7ADFuYlrhvEUSut93IwNBefpzU",
    "오늘만"        : True,
    "실행간격(초)"   : 300,
    "중복키컬럼"     : "LOT NO",
}
# ──────────────────────────────────────────

SYSTEM_SHEETS = {"요약", "전체통합", "PowerBI집계"}


def log(msg):
    now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    text = f"[{now}] {msg}"
    print(text)
    log_path = r"C:\MES\PBA_Monitor\upload_log_설비3.txt"
    with open(log_path, 'a', encoding='utf-8') as f:
        f.write(text + '\n')


def get_csv_files(folder, today_only=True):
    # 파일명 형식: SP3k LHD_20260401_101556_0058.csv (날짜가 중간에 위치)
    pattern = os.path.join(folder, "*.csv")
    all_files = glob.glob(pattern)
    if today_only:
        today_str = datetime.now().strftime("%Y%m%d")
        all_files = [f for f in all_files if today_str in os.path.basename(f)]
    all_files.sort()
    return all_files


def find_columns(df):
    """설비마다 다른 컬럼명 자동 탐색"""
    result_col = next((c for c in ['TOTAL_RESULT', 'Result', 'RESULT'] if c in df.columns), None)
    date_col   = next((c for c in ['INSPECTION DATE', 'Date', 'DATE'] if c in df.columns), None)
    return result_col, date_col


def read_and_merge_csv(file_list):
    if not file_list:
        return pd.DataFrame()
    df_list = []
    for filepath in file_list:
        try:
            df = pd.read_csv(filepath, encoding='cp949')
            df_list.append(df)
        except Exception as e:
            log(f"파일 읽기 실패: {filepath} → {e}")
    if not df_list:
        return pd.DataFrame()
    merged = pd.concat(df_list, ignore_index=True)
    # Unnamed/JUDGE 컬럼 제거
    drop_cols = [c for c in merged.columns if str(c).startswith('Unnamed:') or 'JUDGE' in str(c) or 'Items_Custom' in str(c)]
    if drop_cols:
        merged = merged.drop(columns=drop_cols)
        log(f"불필요 컬럼 {len(drop_cols)}개 제거")
    # 헤더 중복 행 제거
    key_col = CONFIG['중복키컬럼']
    if key_col in merged.columns:
        merged = merged[merged[key_col] != key_col]
    # 날짜 정렬
    _, date_col = find_columns(merged)
    if date_col:
        merged[date_col] = pd.to_datetime(merged[date_col], errors='coerce')
        merged = merged.sort_values(date_col, ascending=True)
        merged[date_col] = merged[date_col].astype(str)
    return merged.reset_index(drop=True)


def connect_google_sheets():
    scope = [
        "https://spreadsheets.google.com/feeds",
        "https://www.googleapis.com/auth/drive"
    ]
    creds  = Credentials.from_service_account_file(CONFIG['인증파일'], scopes=scope)
    client = gspread.authorize(creds)
    return client.open_by_key(CONFIG['스프레드시트ID'])


def safe_get_df(ws):
    """중복 헤더가 있어도 안전하게 DataFrame으로 반환"""
    try:
        values = ws.get_all_values()
    except Exception:
        return pd.DataFrame()
    if not values or len(values) < 2:
        return pd.DataFrame()
    headers = values[0]
    seen = {}
    unique_headers = []
    for h in headers:
        if h in seen:
            seen[h] += 1
            unique_headers.append(f"{h}_{seen[h]}")
        else:
            seen[h] = 0
            unique_headers.append(h)
    return pd.DataFrame(values[1:], columns=unique_headers)


def get_existing_keys(ws):
    df = safe_get_df(ws)
    if df.empty:
        return set()
    key_col = CONFIG['중복키컬럼']
    if key_col not in df.columns:
        return set()
    return {str(v) for v in df[key_col] if v}


def upload_to_sheet(sheet, df):
    if df.empty:
        log("업로드할 데이터 없음")
        return
    sheet_name = CONFIG['설비명']
    try:
        ws = sheet.worksheet(sheet_name)
    except gspread.exceptions.WorksheetNotFound:
        ws = sheet.add_worksheet(title=sheet_name, rows=50000, cols=len(df.columns))
        log(f"새 시트 생성: {sheet_name}")

    existing_values = ws.get_all_values()
    if not existing_values:
        ws.append_row(df.columns.tolist())
        log(f"헤더 추가: {sheet_name}")

    existing_keys = get_existing_keys(ws)
    key_col = CONFIG['중복키컬럼']
    new_rows = []
    for _, row in df.iterrows():
        key = str(row.get(key_col, ''))
        if key and key in existing_keys:
            continue
        new_rows.append(row.fillna('').tolist())
    if not new_rows:
        log(f"신규 데이터 없음 (기존 {len(existing_keys)}건 유지)")
        return
    ws.append_rows(new_rows)
    log(f"신규 추가: {len(new_rows)}건 / 기존 {len(existing_keys)}건 유지")


def calc_stats(df, result_col, date_col):
    """로컬 df에서 집계 계산 (구글 시트 재조회 없음)"""
    total  = len(df)
    passes = int((df[result_col] == 'PASS').sum())
    fails  = int((df[result_col] == 'FAIL').sum())
    rate   = round(fails / total * 100, 2) if total > 0 else 0
    date_stats = []
    if date_col:
        df = df.copy()
        df['_date'] = pd.to_datetime(df[date_col], errors='coerce').dt.date
        for date, grp in df.groupby('_date', sort=True):
            d_total = len(grp)
            d_pass  = int((grp[result_col] == 'PASS').sum())
            d_fail  = int((grp[result_col] == 'FAIL').sum())
            d_rate  = round(d_fail / d_total * 100, 2) if d_total > 0 else 0
            date_stats.append((str(date), d_total, d_pass, d_fail, d_rate))
    return total, passes, fails, rate, date_stats


def update_powerbi(sheet, df, equip_name):
    """PowerBI집계 시트: 이 설비 행만 교체 (로컬 df 기반)"""
    result_col, date_col = find_columns(df)
    if result_col is None:
        log("PowerBI집계: Result 컬럼 없음")
        return
    total, passes, fails, rate, date_stats = calc_stats(df, result_col, date_col)
    updated = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    header = ['설비명', '기준일', '총검사수', 'PASS', 'FAIL', '불량률(%)', '업데이트시각']
    try:
        ws_pb = sheet.worksheet("PowerBI집계")
        existing = ws_pb.get_all_values()
    except gspread.exceptions.WorksheetNotFound:
        ws_pb = sheet.add_worksheet(title="PowerBI집계", rows=10000, cols=len(header))
        existing = []
    if not existing:
        kept_rows = [header]
    else:
        kept_rows = [existing[0]] if existing else [header]
        for row in existing[1:]:
            if row and row[0] != equip_name:
                kept_rows.append(row)
    kept_rows.append([equip_name, '전체', total, passes, fails, rate, updated])
    for date, d_total, d_pass, d_fail, d_rate in date_stats:
        kept_rows.append([equip_name, date, d_total, d_pass, d_fail, d_rate, updated])
    ws_pb.clear()
    ws_pb.update(range_name='A1', values=kept_rows)
    log(f"PowerBI집계 업데이트 완료 → {equip_name} ({len(date_stats)}일치 데이터)")


def update_summary(sheet, df, equip_name):
    """요약 시트: 이 설비 섹션만 교체 (로컬 df 기반)"""
    result_col, date_col = find_columns(df)
    updated = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    try:
        ws_summary = sheet.worksheet("요약")
        existing = ws_summary.get_all_values()
    except gspread.exceptions.WorksheetNotFound:
        ws_summary = sheet.add_worksheet(title="요약", rows=1000, cols=10)
        existing = []
    kept_rows = []
    skip = False
    for row in existing:
        cell = row[0] if row else ''
        if cell == f'[{equip_name}]':
            skip = True
        elif skip and cell.startswith('[') and cell.endswith(']'):
            skip = False
        if not skip:
            kept_rows.append(row)
    new_rows = [[f'최종 업데이트: {updated}', '', '', '', '', ''], []]
    for row in kept_rows:
        cell = row[0] if row else ''
        if not cell.startswith('최종 업데이트'):
            new_rows.append(row)
    new_rows.append([f'[{equip_name}]', '', '', '', '', ''])
    if result_col is None:
        new_rows.append(['Result 컬럼 없음'])
    else:
        total, passes, fails, rate, date_stats = calc_stats(df, result_col, date_col)
        new_rows.append(['전체', '총수', 'PASS', 'FAIL', '불량률(%)'])
        new_rows.append(['합계', total, passes, fails, rate])
        new_rows.append([])
        if date_stats:
            new_rows.append(['날짜별', '총수', 'PASS', 'FAIL', '불량률(%)'])
            for date, d_total, d_pass, d_fail, d_rate in date_stats:
                new_rows.append([date, d_total, d_pass, d_fail, d_rate])
    new_rows.append([])
    ws_summary.clear()
    ws_summary.update(range_name='A1', values=new_rows)
    log(f"요약 업데이트 완료 → {equip_name}")


def run_once():
    log(f"===== [{CONFIG['설비명']}] 업로드 시작 =====")
    sheet = connect_google_sheets()
    files = get_csv_files(CONFIG['CSV_폴더'], today_only=CONFIG['오늘만'])
    log(f"CSV 파일 수: {len(files)}개")
    if not files:
        log("신규 CSV 없음 → 대기")
        return
    df = read_and_merge_csv(files)
    log(f"데이터 로드: {len(df)}건")
    upload_to_sheet(sheet, df)
    update_powerbi(sheet, df, CONFIG['설비명'])
    update_summary(sheet, df, CONFIG['설비명'])
    log("===== 완료 =====\n")


def run_loop():
    log(f"자동 업로드 시작 → {CONFIG['실행간격(초)']}초({CONFIG['실행간격(초)']//60}분)마다 실행")
    while True:
        try:
            run_once()
        except Exception as e:
            log(f"오류 타입: {type(e).__name__}")
            log(f"오류 내용: {e}")
            log(f"상세:\n{traceback.format_exc()}")
        time.sleep(CONFIG['실행간격(초)'])


if __name__ == '__main__':
    run_loop()
