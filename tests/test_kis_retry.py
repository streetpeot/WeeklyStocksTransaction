"""KIS 일시 장애로 빠진 수급·지수를 수집 끝에 다시 조회한다.

2026-12-04: KIS 9443 이 20:00~20:27 접속 불가였다. 종목을 시총순으로 조회해
앞쪽 155종목(KOSPI 시총 85.8%)이 실패했고 지수도 비었다. 본 수집은 20:37 쯤
끝났으므로, 그 뒤 실패 종목만 다시 조회했다면 복구됐다.
재시도 정책(2026-12-06 사용자 결정): 10분 대기 후 최대 3회.
"""
from unittest import mock

import pytest

from modules import crawler

ROWS = [{"stck_bsop_date": "20261204", "orgn_ntby_tr_pbmn": "100",
         "frgn_ntby_tr_pbmn": "-200", "prsn_ntby_tr_pbmn": "0"}]


class _Kis:
    """티커별로 정해진 횟수만큼 실패한 뒤 성공하는 가짜 조회."""

    def __init__(self, fail_times: dict):
        self.left = dict(fail_times)
        self.calls = []

    def __call__(self, kis, ticker):
        self.calls.append(ticker)
        if self.left.get(ticker, 0) > 0:
            self.left[ticker] -= 1
            raise RuntimeError("connect timeout")
        return ROWS


def _crawl(fake, tickers, **kw):
    with mock.patch.object(crawler, "fetch_kis_investor_daily", side_effect=fake), \
         mock.patch.object(crawler.time, "sleep") as slept:
        df = crawler.crawl_kis_investor_flows(mock.Mock(), {"KOSPI": tickers},
                                              "20261130", "20261204", **kw)
    return df, slept


def test_default_policy_is_ten_minutes_three_rounds():
    assert crawler.KIS_FLOW_RETRY_ROUNDS == 3
    assert crawler.KIS_FLOW_RETRY_WAIT_SEC == 600


def test_failed_tickers_are_retried_after_wait_and_recovered():
    fake = _Kis({"A": 1, "B": 1})
    df, slept = _crawl(fake, ["A", "B", "C"])
    assert sorted(df["티커"]) == ["A", "B", "C"]
    assert fake.calls == ["A", "B", "C", "A", "B"]  # 재시도는 실패한 종목만
    assert mock.call(600) in slept.call_args_list


def test_no_retry_wait_when_nothing_failed():
    df, slept = _crawl(_Kis({}), ["A", "B"])
    assert len(df) == 2
    assert mock.call(600) not in slept.call_args_list


def test_retry_gives_up_after_max_rounds():
    fake = _Kis({"A": 99})
    df, slept = _crawl(fake, ["A", "B"])
    assert list(df["티커"]) == ["B"]
    assert fake.calls.count("A") == 1 + 3
    assert slept.call_args_list.count(mock.call(600)) == 3


def test_round_stops_early_while_kis_is_still_down():
    """회차 첫 10종목이 연달아 실패하면 아직 장애 중이다 — 나머지를 두드리지 않는다.

    장애는 시간으로 풀린다: 재시도 대기(600초)를 두 번 지나야 KIS 가 돌아온다.
    """
    tickers = [f"T{i:02d}" for i in range(30)]
    waits = []
    calls = []

    def fetch(kis, ticker):
        calls.append(ticker)
        if len(waits) < 2:
            raise RuntimeError("connect timeout")
        return ROWS

    def sleep(sec):
        if sec == 600:
            waits.append(sec)

    with mock.patch.object(crawler, "fetch_kis_investor_daily", side_effect=fetch), \
         mock.patch.object(crawler.time, "sleep", side_effect=sleep):
        df = crawler.crawl_kis_investor_flows(mock.Mock(), {"KOSPI": tickers},
                                              "20261130", "20261204")
    assert len(df) == 30
    # 본 수집 30 + 1회차는 첫 10종목만 시도하고 중단 + 2회차 30
    assert len(calls) == 30 + 10 + 30
    assert calls[30:40] == tickers[:10] and calls[40:] == tickers  # 시총순 유지


def test_round_continues_when_some_of_the_first_probes_succeed():
    tickers = [f"T{i:02d}" for i in range(30)]
    fake = _Kis({t: 1 for t in tickers})
    fake.left["T00"] = 2  # 1회차 첫 종목만 또 실패, 나머지는 회복
    df, _ = _crawl(fake, tickers)
    assert len(df) == 30
    assert len(fake.calls) == 30 + 30 + 1


def test_everything_failing_still_raises_after_retries():
    fake = _Kis({"A": 99})
    with pytest.raises(RuntimeError, match="빈 응답"):
        _crawl(fake, ["A"])


def test_retry_rounds_zero_disables_retry():
    fake = _Kis({"A": 1})
    df, slept = _crawl(fake, ["A", "B"], retry_rounds=0)
    assert list(df["티커"]) == ["B"]
    assert fake.calls == ["A", "B"]


# ─── 지수: 수급 수집이 끝난 뒤 비어 있는 지수만 다시 조회 ───

def _idx(close):
    return {"종가": close, "전일대비": None, "등락률": None, "거래대금": None}


def test_refill_missing_index_only_requeries_when_missing():
    info = {"KOSPI_index": _idx(5241.55), "KOSDAQ_index": _idx(711.39)}
    with mock.patch.object(crawler, "collect_kis_market_info") as again:
        assert crawler.refill_missing_index(mock.Mock(), info) == info
    again.assert_not_called()


def test_refill_missing_index_fills_only_the_missing_market():
    info = {"KOSPI_index": _idx(5241.55)}
    fresh = {"KOSPI_index": _idx(1.0), "KOSDAQ_index": _idx(711.39)}
    with mock.patch.object(crawler, "collect_kis_market_info", return_value=fresh):
        out = crawler.refill_missing_index(mock.Mock(), info)
    assert out["KOSPI_index"]["종가"] == 5241.55  # 이미 있던 값은 그대로
    assert out["KOSDAQ_index"]["종가"] == 711.39


def test_refill_missing_index_tolerates_second_failure():
    with mock.patch.object(crawler, "collect_kis_market_info", side_effect=RuntimeError("down")):
        assert crawler.refill_missing_index(mock.Mock(), {}) == {}
