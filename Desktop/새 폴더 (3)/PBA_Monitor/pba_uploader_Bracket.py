"""
Bracket 설비 데이터 → Google Sheets 자동 업로드
- 당일 데이터만 유지 (이전 데이터 자동 삭제)
- 차종별 합격여부 / Bracket품번매칭여부 / 체결결과 통계
- NG 행 노란색 음영 자동 적용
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
# ★ 설정
# ──────────────────────────────────────────
CONFIG = {
    "설비명"        : "Bracket",
    "CSV_폴더"      : r"C:\MES\BACKUP_DIR",        # ★ Bracket 설비 CSV 경로로 변경 필요
    "인증파일"       : r"C:\MES\PBA_Monitor\credentials.json",
    "스프레드시트ID" : "1axBJEtCerGlZgJLVC7ADFuYlrhvEUSut93IwNBefpzU",
    "실행간격(초)"   : 300,
}

# 결과 컬럼 (OK / NG)
RESULT_COLS = ['합격여부', 'Bracket품번매칭여부', '체결결과']
DATE_COL    = '날짜'
TIME_COL    = '시간'
MODEL_COL   = '차종'
# ──────────────────────────────────────────


def log(msg):
    now  = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    text = f"[{now}] {msg}"
    print(text)
    log_path = r"C:\MES\PBA_Monitor\upload_log_Bracket.txt"
    with open(log_path, 'a', encoding='utf-8') as f:
        f.write(text + '\n')


def get_today_csv(folder):
    """오늘 날짜에 해당하는 CSV 파일 목록
    파일명 형식: file_YYMMDD_HHMMSS.csv  (예: file_260403_122638.csv)
    """
    today   = datetime.now().strftime("%y%m%d")   # 2자리 연도: 260403
    prefix  = f"file_{today}_"                     # file_260403_
    pattern = os.path.join(folder, "*.csv")
    files   = sorted(glob.glob(pattern))
    return [f for f in files if os.path.basename(f).startswith(prefix)]


def read_today_data(file_list):
    """CSV 읽기 + 오늘 날짜 행만 필터 + 합치기"""
    if not file_list:
        return pd.DataFrame()

    df_list = []
    for filepath in file_list:
        try:
            # 인코딩 자동 시도 (cp949 → utf-8-sig)
            for enc in ['cp949', 'utf-8-sig', 'utf-8']:
                try:
                    df = pd.read_csv(filepath, encoding=enc)
                    df_list.append(df)
                    break
                except UnicodeDecodeError:
                    continue
        except Exception as e:
            log(f"읽기 실패: {os.path.basename(filepath)} → {e}")

    if not df_list:
        return pd.DataFrame()

    merged = pd.concat(df_list, ignore_index=True)

    # 날짜 컬럼 필터 (파일에 기록된 형식: MM/DD)
    if DATE_COL in merged.columns:
        merged[DATE_COL] = merged[DATE_COL].astype(str).str.strip()
        today_mmdd  = datetime.now().strftime("%m/%d")   # 04/03  ← 실제 파일 형식
        today_full  = datetime.now().strftime("%Y-%m-%d") # 2026-04-03
        today_short = datetime.now().strftime("%Y%m%d")   # 20260403
        merged = merged[
            (merged[DATE_COL] == today_mmdd) |
            merged[DATE_COL].str.startswith(today_full) |
            merged[DATE_COL].str.startswith(today_short)
        ]

    # 시간순 정렬
    if TIME_COL in merged.columns:
        merged = merged.sort_values([DATE_COL, TIME_COL], ascending=True, na_position='last')

    return merged.reset_index(drop=True)


def calc_stats(df):
    """차종별 + 전체 통계 계산"""
    if df.empty:
        return None

    # 실제로 존재하는 결과 컬럼만 사용
    valid_cols = [c for c in RESULT_COLS if c in df.columns]
    if not valid_cols:
        return None

    rows   = []
    header = [MODEL_COL, '총수'] + [f'{c}_OK' for c in valid_cols] + [f'{c}_NG' for c in valid_cols] + ['불합격률(%)']

    models = sorted(df[MODEL_COL].dropna().unique()) if MODEL_COL in df.columns else ['전체']

    for model in models:
        grp   = df[df[MODEL_COL] == model] if MODEL_COL in df.columns else df
        total = len(grp)
        ok_counts = [int((grp[c] == 'OK').sum()) for c in valid_cols]
        ng_counts = [int((grp[c] == 'NG').sum()) for c in valid_cols]
        # 불합격률: 합격여부 기준 (첫 번째 결과 컬럼)
        main_ng   = ng_counts[0] if ng_counts else 0
        rate      = round(main_ng / total * 100, 2) if total > 0 else 0
        rows.append([model, total] + ok_counts + ng_counts + [rate])

    # 전체합계
    total_all = len(df)
    ok_all    = [int((df[c] == 'OK').sum()) for c in valid_cols]
    ng_all    = [int((df[c] == 'NG').sum()) for c in valid_cols]
    rate_all  = round(ng_all[0] / total_all * 100, 2) if total_all > 0 and ng_all else 0
    total_row = ['전체합계', total_all] + ok_all + ng_all + [rate_all]

    return {'header': header, 'rows': rows, 'total_row': total_row, 'valid_cols': valid_cols}


def calc_hourly(df):
    """시간대별 집계"""
    rows = []
    if TIME_COL not in df.columns:
        return rows

    valid_cols = [c for c in RESULT_COLS if c in df.columns]
    if not valid_cols:
        return rows

    df2 = df.copy()
    df2['_hour'] = pd.to_datetime(df2[TIME_COL], format='%H:%M:%S', errors='coerce').dt.hour
    df2 = df2.dropna(subset=['_hour'])

    for hour, grp in df2.groupby('_hour', sort=True):
        h_total = len(grp)
        h_ng    = int((grp[valid_cols[0]] == 'NG').sum())  # 합격여부 기준
        h_rate  = round(h_ng / h_total * 100, 2) if h_total > 0 else 0
        rows.append([f"{int(hour):02d}시", h_total, h_ng, h_rate])

    return rows


def connect_sheets():
    scope  = ["https://spreadsheets.google.com/feeds", "https://www.googleapis.com/auth/drive"]
    creds  = Credentials.from_service_account_file(CONFIG['인증파일'], scopes=scope)
    client = gspread.authorize(creds)
    return client.open_by_key(CONFIG['스프레드시트ID'])


def get_or_create_ws(sheet, name, rows=50000, cols=30):
    try:
        return sheet.worksheet(name)
    except gspread.exceptions.WorksheetNotFound:
        log(f"새 시트 생성: {name}")
        return sheet.add_worksheet(title=name, rows=rows, cols=cols)


def col_to_letter(idx):
    result = ''
    idx += 1
    while idx > 0:
        idx, r = divmod(idx - 1, 26)
        result = chr(65 + r) + result
    return result


def apply_ng_highlight(spreadsheet, sheet_name, df):
    """합격여부 = NG 행 전체 노란색 음영"""
    if df.empty or '합격여부' not in df.columns:
        return
    try:
        ws       = spreadsheet.worksheet(sheet_name)
        sheet_id = ws.id
        col_idx  = df.columns.tolist().index('합격여부')
        col_ltr  = col_to_letter(col_idx)

        # 기존 조건부 서식 제거
        for i in range(20, -1, -1):
            try:
                spreadsheet.batch_update({'requests': [{
                    'deleteConditionalFormatRule': {'sheetId': sheet_id, 'index': i}
                }]})
            except Exception:
                pass

        # NG 행 노란색 적용 (전체 범위)
        spreadsheet.batch_update({'requests': [{
            'addConditionalFormatRule': {
                'rule': {
                    'ranges': [{'sheetId': sheet_id, 'startRowIndex': 1, 'endRowIndex': 50000}],
                    'booleanRule': {
                        'condition': {
                            'type':   'CUSTOM_FORMULA',
                            'values': [{'userEnteredValue': f'=${col_ltr}2="NG"'}]
                        },
                        'format': {
                            'backgroundColor': {'red': 1.0, 'green': 1.0, 'blue': 0.4}
                        }
                    }
                },
                'index': 0
            }
        }]})
        log(f"NG 노란색 음영 적용 완료: {sheet_name} ({col_ltr}열 기준)")
    except Exception as e:
        log(f"조건부 서식 오류: {e}")


def upload_raw_data(sheet, df):
    """원본 데이터 시트: 당일분 전체 교체"""
    ws = get_or_create_ws(sheet, CONFIG['설비명'])
    ws.clear()

    if df.empty:
        ws.update(range_name='A1', values=[['데이터 없음']])
        return

    data = [df.columns.tolist()] + df.fillna('').values.tolist()
    ws.update(range_name='A1', values=data)
    log(f"원본 데이터 업로드 완료: {len(df)}건")

    # NG 행 노란색 음영
    apply_ng_highlight(sheet, CONFIG['설비명'], df)


def upload_summary(sheet, df, stats):
    """
    Bracket요약 시트 레이아웃:

    ══════════════════════════════════════════════════
    Bracket 당일 생산 현황
    기준일  2026-04-03   최종업데이트  14:30
    ══════════════════════════════════════════════════

    ▶ 차종별 현황
    차종   총수   합격여부_OK  합격여부_NG  품번매칭_OK  ...  불합격률(%)
    ──────────────────────────────────────────────────
    MV1    150    145          5            148          ...  3.33
    SX2    120    118          2            120          ...  1.67
    ──────────────────────────────────────────────────
    전체합계 270  263           7            268          ...  2.59

    ▶ 시간대별 현황 (합격여부 기준)
    시간   총수   NG건수   불합격률(%)
    ──────
    08시    45     2       4.44
    ══════════════════════════════════════════════════
    """
    ws      = get_or_create_ws(sheet, "Bracket요약", rows=200, cols=20)
    today   = datetime.now().strftime("%Y-%m-%d")
    updated = datetime.now().strftime("%H:%M:%S")

    hourly_rows = calc_hourly(df)

    S1 = ['══════════════', '══════════', '══════', '══════', '══════', '══════', '══════', '══════']
    S2 = ['──────────────', '──────────', '──────', '──────', '──────', '──────', '──────', '──────']

    out = [
        S1,
        ['Bracket 당일 생산 현황', '', '', '', '', '', '', ''],
        ['기준일', today, '최종업데이트', updated, '', '', '', ''],
        S1,
        ['', '', '', '', '', '', '', ''],
        ['▶ 차종별 현황', '', '', '', '', '', '', ''],
    ]

    if stats:
        # 헤더를 8칸으로 패딩
        hdr = stats['header'] + [''] * max(0, 8 - len(stats['header']))
        out.append(hdr)
        out.extend([r + [''] * max(0, 8 - len(r)) for r in stats['rows']])
        out.append(S2)
        total_r = stats['total_row'] + [''] * max(0, 8 - len(stats['total_row']))
        out.append(total_r)
    else:
        out.append(['데이터 없음', '', '', '', '', '', '', ''])

    out.append(S1)
    out.append(['', '', '', '', '', '', '', ''])
    out.append(['▶ 시간대별 현황 (합격여부 기준)', '', '', '', '', '', '', ''])
    out.append(['시간', '총수', 'NG건수', '불합격률(%)', '', '', '', ''])
    out.append(S2)

    if hourly_rows:
        out.extend([r + [''] * max(0, 8 - len(r)) for r in hourly_rows])
    else:
        out.append(['데이터 없음', '', '', '', '', '', '', ''])

    out.append(S1)

    ws.clear()
    ws.update(range_name='A1', values=out)

    if stats:
        t = stats['total_row']
        log(f"Bracket요약 업데이트 완료 → 총:{t[1]} NG:{t[3+len(stats['valid_cols'])]} 불합격률:{t[-1]}%")
    else:
        log("Bracket요약 업데이트 완료 → 데이터 없음")


def run_once():
    log(f"===== [Bracket] 당일 현황 갱신 시작 =====")

    files = get_today_csv(CONFIG['CSV_폴더'])
    log(f"오늘 CSV 파일: {len(files)}개")

    df    = read_today_data(files)
    stats = calc_stats(df)
    log(f"데이터: {len(df)}건 | 차종: {df[MODEL_COL].unique().tolist() if not df.empty and MODEL_COL in df.columns else '없음'}")

    sheet = connect_sheets()

    # 원본 데이터 시트 (당일분만, NG 노란색)
    upload_raw_data(sheet, df)

    # Bracket 전용 요약 시트
    upload_summary(sheet, df, stats)

    log("===== 완료 =====\n")


def run_loop():
    log(f"Bracket 자동 업로드 시작 → {CONFIG['실행간격(초)']}초마다 갱신")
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
