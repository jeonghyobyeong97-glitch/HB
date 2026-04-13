"""
PBA 설비2 데이터 → Google Sheets 자동 업로드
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
# ★ 설비2 전용 설정
# ──────────────────────────────────────────
CONFIG = {
    "설비명"        : "설비2",
    "CSV_폴더"      : r"C:\MES\BACKUP_DIR",
    "인증파일"       : r"C:\MES\PBA_Monitor\credentials.json",
    "스프레드시트ID" : "1axBJEtCerGlZgJLVC7ADFuYlrhvEUSut93IwNBefpzU",
    "실행간격(초)"   : 300,
}
# ──────────────────────────────────────────

def log(msg):
    now  = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    text = f"[{now}] {msg}"
    print(text)
    log_path = r"C:\MES\PBA_Monitor\upload_log_설비2.txt"
    with open(log_path, 'a', encoding='utf-8') as f:
        f.write(text + '\n')


def get_today_csv(folder):
    today   = datetime.now().strftime("%Y%m%d")
    pattern = os.path.join(folder, "*.csv")
    files   = sorted(glob.glob(pattern))
    return [f for f in files if os.path.basename(f).startswith(today)]


def read_today_data(file_list):
    if not file_list:
        return pd.DataFrame()
    df_list = []
    for filepath in file_list:
        try:
            df = pd.read_csv(filepath, encoding='cp949')
            df_list.append(df)
        except Exception as e:
            log(f"읽기 실패: {os.path.basename(filepath)} → {e}")
    if not df_list:
        return pd.DataFrame()

    merged = pd.concat(df_list, ignore_index=True)

    # 헤더 중복 행 제거 (LOT 컬럼값이 "LOT"인 행)
    if 'LOT' in merged.columns:
        merged = merged[merged['LOT'] != 'LOT']

    # Unnamed 컬럼 제거 (설비2 마지막 빈 컬럼)
    merged = merged.loc[:, ~merged.columns.str.startswith('Unnamed')]

    # 시간순 정렬
    if 'Date' in merged.columns:
        merged['Date'] = pd.to_datetime(merged['Date'], errors='coerce')
        merged = merged.sort_values('Date', ascending=True)
        merged['Date'] = merged['Date'].dt.strftime('%Y-%m-%d %H:%M:%S')

    return merged.reset_index(drop=True)


def calc_stats(df):
    result_col = next((c for c in ['Result', 'RESULT', 'TOTAL_RESULT'] if c in df.columns), None)
    if result_col is None:
        return None
    total  = len(df)
    passes = int((df[result_col] == 'PASS').sum())
    fails  = int((df[result_col] == 'FAIL').sum())
    rate   = round(fails / total * 100, 2) if total > 0 else 0
    return {'total': total, 'pass': passes, 'fail': fails, 'rate': rate, 'result_col': result_col}


def connect_sheets():
    scope  = ["https://spreadsheets.google.com/feeds", "https://www.googleapis.com/auth/drive"]
    creds  = Credentials.from_service_account_file(CONFIG['인증파일'], scopes=scope)
    client = gspread.authorize(creds)
    return client.open_by_key(CONFIG['스프레드시트ID'])


def get_or_create_ws(sheet, name, rows=50000, cols=70):
    try:
        return sheet.worksheet(name)
    except gspread.exceptions.WorksheetNotFound:
        log(f"새 시트 생성: {name}")
        return sheet.add_worksheet(title=name, rows=rows, cols=cols)


def col_to_letter(idx):
    """0-based 컬럼 인덱스 → 열 알파벳 (0=A, 26=AA ...)"""
    result = ''
    idx += 1
    while idx > 0:
        idx, r = divmod(idx - 1, 26)
        result = chr(65 + r) + result
    return result


def apply_fail_highlight(spreadsheet, sheet_name, df):
    """Result = FAIL 인 모든 행 전체에 노란색 음영 적용"""
    if df.empty:
        return
    result_col = next((c for c in ['Result', 'RESULT', 'TOTAL_RESULT'] if c in df.columns), None)
    if result_col is None:
        log("FAIL 음영: Result 컬럼 없음")
        return
    try:
        ws       = spreadsheet.worksheet(sheet_name)
        sheet_id = ws.id
        col_idx  = df.columns.tolist().index(result_col)
        col_ltr  = col_to_letter(col_idx)

        # 기존 조건부 서식 모두 제거 (누적 방지)
        for i in range(20, -1, -1):
            try:
                spreadsheet.batch_update({'requests': [{
                    'deleteConditionalFormatRule': {'sheetId': sheet_id, 'index': i}
                }]})
            except Exception:
                pass

        # FAIL 행 전체 노란색 — 50000행까지 적용 (미래 데이터 자동 포함)
        spreadsheet.batch_update({'requests': [{
            'addConditionalFormatRule': {
                'rule': {
                    'ranges': [{
                        'sheetId':       sheet_id,
                        'startRowIndex': 1,
                        'endRowIndex':   50000,
                    }],
                    'booleanRule': {
                        'condition': {
                            'type':   'CUSTOM_FORMULA',
                            'values': [{'userEnteredValue': f'=${col_ltr}2="FAIL"'}]
                        },
                        'format': {
                            'backgroundColor': {'red': 1.0, 'green': 1.0, 'blue': 0.4}
                        }
                    }
                },
                'index': 0
            }
        }]})
        log(f"FAIL 노란색 음영 적용 완료: {sheet_name} ({col_ltr}열 기준, 전체 범위)")
    except Exception as e:
        log(f"조건부 서식 오류: {e}")


def upload_raw_data(sheet, df):
    ws = get_or_create_ws(sheet, CONFIG['설비명'])
    ws.clear()
    if df.empty:
        ws.update(range_name='A1', values=[['데이터 없음']])
        return
    data = [df.columns.tolist()] + df.fillna('').values.tolist()
    ws.update(range_name='A1', values=data)
    log(f"원본 데이터 업로드 완료: {len(df)}건")

    # FAIL 행 노란색 음영 (전체 범위)
    apply_fail_highlight(sheet, CONFIG['설비명'], df)


def read_sheet_as_df(sheet, sheet_name):
    try:
        ws     = sheet.worksheet(sheet_name)
        values = ws.get_all_values()
        if not values or len(values) < 2:
            return pd.DataFrame()
        df = pd.DataFrame(values[1:], columns=values[0])
        return df[df.iloc[:, 0] != values[0][0]]
    except Exception:
        return pd.DataFrame()


def get_all_equip_sheets(sheet):
    SYSTEM = {'요약', '전체통합', 'PowerBI집계', 'Sheet1', 'Sheet2', 'Sheet3'}
    return [ws.title for ws in sheet.worksheets() if ws.title not in SYSTEM]


def calc_hourly(df, result_col):
    rows = []
    if 'Date' not in df.columns:
        return rows
    df2 = df.copy()
    df2['_hour'] = pd.to_datetime(df2['Date'], errors='coerce').dt.hour
    df2 = df2.dropna(subset=['_hour'])
    for hour, grp in df2.groupby('_hour', sort=True):
        h_total = len(grp)
        h_pass  = int((grp[result_col] == 'PASS').sum())
        h_fail  = int((grp[result_col] == 'FAIL').sum())
        h_rate  = round(h_fail / h_total * 100, 2) if h_total > 0 else 0
        rows.append([f"{int(hour):02d}시", h_total, h_pass, h_fail, h_rate])
    return rows


def upload_summary(sheet, df, stats):
    """
    요약 시트 레이아웃 (설비별 행 유지, 전체통합 시간대)

    ══════════════════════════════════
    PBA 당일 생산 현황
    기준일: ...        최종업데이트: ...
    ══════════════════════════════════

    [ 설비별 현황 ]
    설비명  총검사수  PASS  FAIL  불량률(%)
    ──────────────────────────────────
    설비1     287     270    17    5.92
    설비2     312     300    12    3.85
    ──────────────────────────────────
    전체합계  599     570    29    4.84
    ══════════════════════════════════

    [ 시간대별 현황 - 전체통합 ]
    시간  총수  PASS  FAIL  불량률(%)
    ──────────────────────────────────
    08시   45    43     2    4.44
    09시   52    49     3    5.77
    ══════════════════════════════════
    """
    ws      = get_or_create_ws(sheet, "요약", rows=200, cols=6)
    today   = datetime.now().strftime("%Y-%m-%d")
    updated = datetime.now().strftime("%H:%M:%S")
    equip   = CONFIG['설비명']

    # ── 기존 다른 설비 행 읽기 ──
    # 핵심: '설비명' 헤더 다음 행부터 읽되, S2(───) 나오기 전까지만 캡처
    existing_equip = {}
    try:
        values   = ws.get_all_values()
        in_equip = False
        for row in values:
            cell = row[0].strip() if row else ''
            if cell == '설비명':         # 헤더 → 캡처 시작
                in_equip = True
                continue
            if in_equip:
                if not cell or cell.startswith('─') or cell.startswith('═') \
                        or cell == '전체합계' or cell.startswith('[') or cell.startswith('▶'):
                    in_equip = False    # 구분선/섹션헤더 → 캡처 종료
                    continue
                if cell != equip:       # 다른 설비 행 보존
                    existing_equip[cell] = row[:5]
    except Exception:
        pass

    # 이 설비 행 갱신
    my_row = [equip,
              stats['total'] if stats else 0,
              stats['pass']  if stats else 0,
              stats['fail']  if stats else 0,
              stats['rate']  if stats else 0]
    existing_equip[equip] = my_row
    equip_rows = sorted(existing_equip.values(), key=lambda r: str(r[0]))

    # 전체합계
    try:
        t_total = sum(int(float(str(r[1]))) for r in equip_rows if str(r[1]).replace('.','').lstrip('-').isdigit())
        t_pass  = sum(int(float(str(r[2]))) for r in equip_rows if str(r[2]).replace('.','').lstrip('-').isdigit())
        t_fail  = sum(int(float(str(r[3]))) for r in equip_rows if str(r[3]).replace('.','').lstrip('-').isdigit())
        t_rate  = round(t_fail / t_total * 100, 2) if t_total > 0 else 0
    except Exception:
        t_total = t_pass = t_fail = t_rate = 0

    # ── 전체통합 시간대별 ──
    all_dfs    = [df]
    result_col = stats['result_col'] if stats else None
    for name in get_all_equip_sheets(sheet):
        if name == equip:
            continue
        other_df = read_sheet_as_df(sheet, name)
        if not other_df.empty:
            rc = next((c for c in ['Result', 'RESULT', 'TOTAL_RESULT'] if c in other_df.columns), None)
            if rc and rc != 'Result':
                other_df = other_df.rename(columns={rc: 'Result'})
            all_dfs.append(other_df)

    combined    = pd.concat(all_dfs, ignore_index=True) if all_dfs else pd.DataFrame()
    hourly_rows = calc_hourly(combined, 'Result') if not combined.empty and 'Result' in combined.columns else []

    # ── 시트 조립 ──
    # ★ 핵심: S2(───)는 데이터 행 아래에 위치 (위에 두면 읽기 버그 발생)
    S1 = ['══════════════', '══════════', '══════', '══════', '══════════']
    S2 = ['──────────────', '──────────', '──────', '──────', '──────────']

    out = [
        S1,
        ['PBA 당일 생산 현황', '', '', '', ''],
        ['기준일', today, '최종업데이트', updated, ''],
        S1,
        ['', '', '', '', ''],
        ['▶ 설비별 현황', '', '', '', ''],
        ['설비명', '총검사수', 'PASS', 'FAIL', '불량률(%)'],
        # ★ 데이터 행이 S2 위에 위치해야 읽기 정상 동작
    ]
    out.extend(equip_rows)       # ← 설비1, 설비2, 설비3... 행
    out.append(S2)               # ← 구분선은 데이터 아래
    out.append(['전체합계', t_total, t_pass, t_fail, t_rate])
    out.append(S1)
    out.append(['', '', '', '', ''])
    out.append(['▶ 시간대별 현황 (전체통합)', '', '', '', ''])
    out.append(['시간', '총수', 'PASS', 'FAIL', '불량률(%)'])
    out.append(S2)
    out.extend(hourly_rows if hourly_rows else [['데이터 없음', '', '', '', '']])
    out.append(S1)

    ws.clear()
    ws.update(range_name='A1', values=out)
    log(f"요약 업데이트 완료 → {equip} 총:{my_row[1]} PASS:{my_row[2]} FAIL:{my_row[3]} 불량률:{my_row[4]}%")


def run_once():
    log(f"===== [{CONFIG['설비명']}] 당일 현황 갱신 시작 =====")
    files = get_today_csv(CONFIG['CSV_폴더'])
    log(f"오늘 CSV 파일: {len(files)}개")
    df    = read_today_data(files)
    stats = calc_stats(df)
    log(f"데이터: {len(df)}건 | {stats}")
    sheet = connect_sheets()
    upload_raw_data(sheet, df)
    upload_summary(sheet, df, stats)
    log("===== 완료 =====\n")


def run_loop():
    log(f"자동 업로드 시작 → {CONFIG['실행간격(초)']}초마다 당일 데이터 갱신")
    log(f"CSV 경로: {CONFIG['CSV_폴더']} (읽기 전용)")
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
