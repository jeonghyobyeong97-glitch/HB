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

# 결과 컬럼 (OK / NG)  ※ 포트는 A/B 값이므로 별도 처리
RESULT_COLS = ['합격여부', 'Bracket품번매칭여부', '체결결과']
SPECIAL_MODELS = ['SP3k', 'JG1']   # 토크/앵글 평균 별도 산출 차종
DATE_COL    = '날짜'
TIME_COL    = '시간'
MODEL_COL   = '차종'
Port_COL    = '포트'
Torque1_COL = '토크1'
Torque2_COL = '토크2'
Torque3_COL = '토크3'
Torque4_COL = '토크4'
Angle1_COL  = '앵글1'
Angle2_COL  = '앵글2'
Angle3_COL  = '앵글3'
Angle4_COL  = '앵글4'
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
    """CSV 읽기 + 합치기 (날짜 필터 없이 파일 내 전체 데이터 그대로 사용)"""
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

    # ① 헤더 중복 행 제거 (여러 CSV 합칠 때 헤더행이 데이터로 섞이는 경우)
    #    예: 날짜 컬럼값이 '날짜' 인 행 → dropna/빈문자열 체크로는 못 잡음
    if DATE_COL in merged.columns:
        before_hdr = len(merged)
        merged = merged[merged[DATE_COL].astype(str).str.strip() != DATE_COL]
        dropped_hdr = before_hdr - len(merged)
        if dropped_hdr > 0:
            log(f"헤더 중복 행 {dropped_hdr}건 제거 ('{DATE_COL}' 값이 컬럼명과 동일)")

    # ② 핵심 컬럼(날짜·시간·차종)이 하나라도 비어 있는 행 제거
    #    → CSV 하단 집계/요약 행(총건수 등)이 섞여 들어오는 것 방지
    key_cols = [c for c in [DATE_COL, TIME_COL, MODEL_COL] if c in merged.columns]
    if key_cols:
        before = len(merged)
        merged = merged.dropna(subset=key_cols, how='any')
        # 빈 문자열('')도 제거
        mask = (merged[key_cols].astype(str).eq('') | merged[key_cols].astype(str).eq('nan')).any(axis=1)
        merged = merged[~mask]
        dropped = before - len(merged)
        if dropped > 0:
            log(f"불완전 행 {dropped}건 제거 (날짜/시간/차종 누락)")

    # 중복 행 제거 (동일 레코드가 2회 기록되는 경우 대비)
    merged = merged.drop_duplicates()

    # 시간순 정렬
    if DATE_COL in merged.columns and TIME_COL in merged.columns:
        merged = merged.sort_values([DATE_COL, TIME_COL], ascending=True, na_position='last')

    # 토크 평균 / 앵글 평균 컬럼 추가
    torque_cols = [c for c in [Torque1_COL, Torque2_COL, Torque3_COL, Torque4_COL] if c in merged.columns]
    angle_cols  = [c for c in [Angle1_COL,  Angle2_COL,  Angle3_COL,  Angle4_COL]  if c in merged.columns]

    if torque_cols:
        # 0은 미체결로 간주 → NaN 처리 후 유효값만 평균
        merged['토크평균'] = (merged[torque_cols]
                              .apply(pd.to_numeric, errors='coerce')
                              .replace(0, pd.NA)
                              .mean(axis=1)
                              .round(2))
    if angle_cols:
        merged['앵글평균'] = (merged[angle_cols]
                              .apply(pd.to_numeric, errors='coerce')
                              .replace(0, pd.NA)
                              .mean(axis=1)
                              .round(2))

    return merged.reset_index(drop=True)


def calc_stats(df):
    """차종별 + 전체 통계 계산 (포트A/B 별도 카운트)"""
    if df.empty:
        return None

    valid_cols = [c for c in RESULT_COLS if c in df.columns]
    has_port   = Port_COL in df.columns

    header = (['차종', '총수', '포트A', '포트B']
              + [f'{c}_OK' for c in valid_cols]
              + [f'{c}_NG' for c in valid_cols]
              + ['불합격률(%)'])

    rows   = []
    models = sorted(df[MODEL_COL].dropna().unique()) if MODEL_COL in df.columns else ['전체']

    for model in models:
        grp     = df[df[MODEL_COL] == model] if MODEL_COL in df.columns else df
        total   = len(grp)
        port_a  = int((grp[Port_COL] == 'A').sum()) if has_port else ''
        port_b  = int((grp[Port_COL] == 'B').sum()) if has_port else ''
        ok_counts = [int((grp[c] == 'OK').sum()) for c in valid_cols]
        ng_counts = [int((grp[c] == 'NG').sum()) for c in valid_cols]
        main_ng   = ng_counts[0] if ng_counts else 0
        rate      = round(main_ng / total * 100, 2) if total > 0 else 0
        rows.append([model, total, port_a, port_b] + ok_counts + ng_counts + [rate])

    # 전체합계
    total_all  = len(df)
    port_a_all = int((df[Port_COL] == 'A').sum()) if has_port else ''
    port_b_all = int((df[Port_COL] == 'B').sum()) if has_port else ''
    ok_all     = [int((df[c] == 'OK').sum()) for c in valid_cols]
    ng_all     = [int((df[c] == 'NG').sum()) for c in valid_cols]
    rate_all   = round(ng_all[0] / total_all * 100, 2) if total_all > 0 and ng_all else 0
    total_row  = ['전체합계', total_all, port_a_all, port_b_all] + ok_all + ng_all + [rate_all]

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
        hdr = stats['header'] + [''] * max(0, 16 - len(stats['header']))
        out.append(hdr)
        out.extend([r + [''] * max(0, 16 - len(r)) for r in stats['rows']])
        out.append(S2)
        total_r = stats['total_row'] + [''] * max(0, 16 - len(stats['total_row']))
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

    # ── 토크 / 앵글 평균 섹션 ──────────────────────────────
    torque_cols = [c for c in [Torque1_COL, Torque2_COL, Torque3_COL, Torque4_COL] if c in df.columns]
    angle_cols  = [c for c in [Angle1_COL,  Angle2_COL,  Angle3_COL,  Angle4_COL]  if c in df.columns]

    def _row_avgs(grp, cols):
        """cols 컬럼들의 평균 리스트 + 전체평균 반환
        - 체결결과 NG 행 제외
        - 값이 0인 셀 제외 (미체결로 간주)
        """
        # 체결결과 NG 행 제외
        if '체결결과' in grp.columns:
            grp = grp[grp['체결결과'] != 'NG']
        avgs = [
            round(pd.to_numeric(grp[c], errors='coerce').replace(0, pd.NA).mean(), 2)
            for c in cols
        ]
        mean = round(sum(a for a in avgs if pd.notna(a)) / sum(1 for a in avgs if pd.notna(a)), 2) \
               if any(pd.notna(a) for a in avgs) else ''
        return avgs + [mean]

    # 산출 대상: 전체 + SPECIAL_MODELS 중 실제 존재하는 차종
    existing_models = df[MODEL_COL].dropna().unique().tolist() if MODEL_COL in df.columns else []
    special_present = [m for m in SPECIAL_MODELS if m in existing_models]

    out.append(['', '', '', '', '', '', '', '', '', '', ''])
    out.append(['▶ 토크 / 앵글 평균', '', '', '', '', '', '', '', '', '', ''])
    out.append(S2)

    if not df.empty and (torque_cols or angle_cols):
        # 헤더
        t_hdr = ['토크1', '토크2', '토크3', '토크4', '토크평균'] if torque_cols else []
        a_hdr = ['앵글1', '앵글2', '앵글3', '앵글4', '앵글평균'] if angle_cols else []
        out.append(['차종'] + t_hdr + a_hdr)
        out.append(S2)

        # 전체 평균 행
        t_vals = _row_avgs(df, torque_cols) if torque_cols else []
        a_vals = _row_avgs(df, angle_cols)  if angle_cols  else []
        out.append(['전체'] + t_vals + a_vals)

        # SP3k_LH / JG1 별도 행
        for model in special_present:
            grp    = df[df[MODEL_COL] == model]
            t_vals = _row_avgs(grp, torque_cols) if torque_cols else []
            a_vals = _row_avgs(grp, angle_cols)  if angle_cols  else []
            out.append([model] + t_vals + a_vals)
    else:
        out.append(['데이터 없음', '', '', '', '', '', '', '', '', '', ''])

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
