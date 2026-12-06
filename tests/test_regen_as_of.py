"""regen_report.py 는 재생성하는 주 「시점」의 DB 로 보고서를 만든다.

2026-12-06 11/27 재생성 테스트에서 발견:
A. 섹터 이력을 n_weeks=1(가장 최근 주=12/4)로 읽고 11/27 로 걸러 섹터가 비었다
   (「섹터별 매매동향: 미제공」, 섹터 차트 빈 그림). 차트 이력도 12/4 까지 섞였다.
B. ETF 수급을 불러오지 않아 「## ETF 수급」 섹션이 통째로 빠졌다.
"""
import sqlite3

import pandas as pd
import pytest

import regen_report
from modules import database


def _seed(path):
    database.Database(str(path))  # 스키마 생성
    with sqlite3.connect(path) as c:
        for wd in ("20261120", "20261127", "20261204"):
            c.execute("INSERT INTO weekly_market (week_date, market, index_close) VALUES (?, 'KOSPI', 1)", (wd,))
            c.execute("INSERT INTO weekly_sector (week_date, market, sector) VALUES (?, 'KOSPI', '반도체')", (wd,))
            c.execute("INSERT INTO weekly_cap_weight (week_date, market, group_name) VALUES (?, 'KOSPI', '상위10')", (wd,))
            for ticker, inst in (("005930", 1.0), ("069500", 10.0)):
                market = "ETF" if ticker == "069500" else "KOSPI"
                c.execute("INSERT INTO weekly_stock (week_date, market, ticker, inst_net_1w, foreign_net_1w) "
                          "VALUES (?, ?, ?, ?, ?)", (wd, market, ticker, inst + int(wd[-2:]), -1.0))


def test_as_of_db_drops_later_weeks_without_touching_original(tmp_path):
    src = tmp_path / "history.db"
    _seed(src)
    db = regen_report.as_of_db(str(src), "20261127", str(tmp_path / "snap"))
    assert db.get_latest_week_date() == "20261127"
    assert sorted(db.get_sector_history("KOSPI", n_weeks=1)["week_date"].unique()) == ["20261127"]
    with sqlite3.connect(db.db_path) as c:
        for t in ("weekly_market", "weekly_sector", "weekly_cap_weight", "weekly_stock"):
            assert c.execute(f"SELECT MAX(week_date) FROM {t}").fetchone()[0] == "20261127"
    with sqlite3.connect(src) as c:  # 원본은 그대로
        assert c.execute("SELECT MAX(week_date) FROM weekly_sector").fetchone()[0] == "20261204"
    assert db.db_path != src


def test_latest_week_reads_original_read_only(tmp_path):
    src = tmp_path / "history.db"
    _seed(src)
    assert regen_report.latest_week(str(src)) == "20261204"


def _etf_xlsx(path, rows):
    """exporter._write_etf_sheet 와 같은 모양: 1행 제목, 2행 헤더."""
    with pd.ExcelWriter(path) as w:
        head = pd.DataFrame([["ETF 수급 (20261127)", None, None, None],
                             ["티커", "종목명", "기관(억)", "외국인(억)"]])
        body = pd.DataFrame(rows)
        pd.concat([head, body]).to_excel(w, sheet_name="ETF", index=False, header=False)


def test_read_etf_flows_keeps_ticker_zeros_and_builds_trend_and_agg(tmp_path):
    src = tmp_path / "history.db"
    _seed(src)
    db = regen_report.as_of_db(str(src), "20261127", str(tmp_path / "snap"))
    x = tmp_path / "w.xlsx"
    _etf_xlsx(x, [["069500", "KODEX 200", 37.0, -1.0], ["0167A0", "SOL AI반도체", -5.0, 2.0]])
    flows, agg = regen_report.read_etf_flows(str(x), db)
    assert list(flows["티커"]) == ["069500", "0167A0"]
    assert flows.loc[0, "1주기관매매"] == 37.0
    assert flows.loc[0, "기관4주추이"] == [30.0, 37.0]  # 11/20, 11/27 — 12/4 는 섞이지 않는다
    assert flows.loc[1, "기관4주추이"] == []
    assert agg["기관"] == 32.0 and agg["외국인"] == 1.0
    assert "상위 2 ETF" in agg["범위"] and "개인" not in agg


def test_read_etf_flows_missing_or_empty_sheet_returns_empty(tmp_path):
    x = tmp_path / "no_etf.xlsx"
    pd.DataFrame({"a": [1]}).to_excel(x, sheet_name="코스피", index=False)
    flows, agg = regen_report.read_etf_flows(str(x), None)
    assert flows.empty and agg is None
    y = tmp_path / "empty_etf.xlsx"
    pd.DataFrame([["ETF 수급"], ["ETF 수급 데이터 없음"]]).to_excel(
        y, sheet_name="ETF", index=False, header=False)
    flows, agg = regen_report.read_etf_flows(str(y), None)
    assert flows.empty and agg is None


def test_etf_section_renders_from_regen_data(tmp_path):
    from modules import etf_section
    src = tmp_path / "history.db"
    _seed(src)
    db = regen_report.as_of_db(str(src), "20261127", str(tmp_path / "snap"))
    x = tmp_path / "w.xlsx"
    _etf_xlsx(x, [["069500", "KODEX 200", 37.0, -1.0]])
    md = etf_section.build_etf_section(*regen_report.read_etf_flows(str(x), db))
    assert md.startswith("## ETF 수급")
    agg_line = md.split("\n")[4]
    assert "기관 +37억" in agg_line and "개인 +" not in agg_line and "개인 -" not in agg_line
