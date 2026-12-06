"""주간 지수 등락은 직전 주 DB 종가와 비교해 계산한다 — 정기 실행과 재생성이 같은 함수.

weekly_market.weekly_pt_change·weekly_pct_change 열은 아무 코드도 쓰지 않는다.
regen_report.py 가 이 빈 열을 읽어, 재생성 보고서에만 「주간등락: 미산출」이
나왔다(2026-12-06 확인, 11/27 데이터 재생성).
"""
from unittest import mock

import pandas as pd

import main
import regen_report


def _db(prev):
    db = mock.Mock()
    db.get_prev_index_close.side_effect = lambda m, w: prev.get(m)
    return db


def test_apply_weekly_index_change_uses_previous_week_close():
    info = {"KOSPI_index": {"종가": 5241.55}, "KOSDAQ_index": {"종가": 711.39}}
    main.apply_weekly_index_change(_db({"KOSPI": 4915.68, "KOSDAQ": 708.99}), "20261204", info)
    assert info["KOSPI_index"]["주간등락(p)"] == 325.87
    assert info["KOSPI_index"]["주간등락률(%)"] == 6.63
    assert info["KOSDAQ_index"]["주간등락(p)"] == 2.4
    assert info["KOSDAQ_index"]["주간등락률(%)"] == 0.34


def test_apply_weekly_index_change_skips_without_close_or_history():
    info = {"KOSPI_index": {"종가": None}, "KOSDAQ_index": {"종가": 711.39}}
    main.apply_weekly_index_change(_db({"KOSPI": 4915.68}), "20261204", info)
    assert "주간등락(p)" not in info["KOSPI_index"]
    assert "주간등락(p)" not in info["KOSDAQ_index"]


def test_regen_reconstruct_fills_weekly_index_change(tmp_path):
    """재생성 경로도 직전 주 종가로 주간 등락을 채운다 (DB 빈 열에 의존하지 않는다)."""
    hist = pd.DataFrame([
        {"week_date": "20261204", "index_close": 5241.55, "daily_pt_change": -276.72,
         "daily_pct_change": -5.01, "weekly_pt_change": None, "weekly_pct_change": None},
    ])
    db = _db({"KOSPI": 4915.68, "KOSDAQ": 4915.68})
    db.get_market_history.return_value = hist
    db.get_week_count.return_value = 41
    db.get_stock_week_count.return_value = 41
    with mock.patch.object(regen_report.pd, "read_excel", return_value=pd.DataFrame()), \
         mock.patch("modules.processor.extract_top_stocks", return_value=pd.DataFrame()), \
         mock.patch.object(db, "get_sector_history", create=True, return_value=pd.DataFrame()):
        p = regen_report.reconstruct_processed("x.xlsx", "20261204", db)
    idx = p["market_info"]["KOSPI_index"]
    assert idx["종가"] == 5241.55
    assert idx["주간등락(p)"] == 325.87 and idx["주간등락률(%)"] == 6.63
