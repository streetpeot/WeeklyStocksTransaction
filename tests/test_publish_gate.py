"""불완전한 보고서는 공유 채널에 발행하지 않는다.

2026-12-04: KIS 가 20:00~20:27 접속 불가라 KOSPI 시총 상위 종목 수급이 빠지고
(시총 기준 수집률 5.4%, 평소 90.7~92.4%), AI 본문 3파트가 모두 실패했는데도
파이프라인은 성공으로 끝나고 채널에 발행했다.
"""
from unittest import mock

import pandas as pd
import pytest

import main
from modules import quality, reporter


def _market(cap, flows):
    return pd.DataFrame({"시가총액": cap, "1주기관매매": flows})


def _processed(kospi_flows=(1.0, 2.0, 3.0), index=True):
    info = {}
    if index:
        info = {"KOSPI_index": {"종가": 4915.68}, "KOSDAQ_index": {"종가": 708.99}}
    return {
        "kospi": _market([900.0, 80.0, 20.0], list(kospi_flows)),
        "kosdaq": _market([50.0, 50.0], [1.0, 1.0]),
        "market_info": info,
    }


def test_normal_week_has_no_issues():
    assert quality.check_data(_processed()) == []


def test_missing_large_cap_flows_is_an_issue():
    issues = quality.check_data(_processed(kospi_flows=(None, None, 3.0)))
    assert len(issues) == 1
    assert "KOSPI" in issues[0] and "2.0%" in issues[0]


def test_coverage_at_threshold_passes():
    # 시총 1000 중 800 수집 = 80% → 통과 (기준 80%)
    p = _processed()
    p["kospi"] = _market([800.0, 200.0], [1.0, None])
    assert quality.check_data(p) == []


def test_missing_index_is_an_issue():
    issues = quality.check_data(_processed(index=False))
    assert any("KOSPI" in i and "지수" in i for i in issues)
    assert any("KOSDAQ" in i and "지수" in i for i in issues)


def test_missing_market_table_is_an_issue():
    p = _processed()
    del p["kosdaq"]
    assert any("KOSDAQ" in i for i in quality.check_data(p))


# ─── main: 발행 보류와 통지 ───

CFG = {"publish": {"notify_chat_id": "123"}}


def test_publish_blocked_sends_hold_notice_not_failure_notice():
    blocked = main.PublishBlocked(["KOSPI 수급 수집률 5.4%", "파트1 실패"])
    with mock.patch.object(main, "run_pipeline", side_effect=blocked), \
         mock.patch("modules.notifier.send_message") as dm, \
         mock.patch.object(main.sys, "argv", ["main.py", "--run-now"]):
        with pytest.raises(main.PublishBlocked):
            main.run_with_failure_notice(CFG, midweek=False)
    text = dm.call_args[0][1]
    assert "발행 보류" in text
    assert "KOSPI 수급 수집률 5.4%" in text and "파트1 실패" in text
    assert "산출물 없음" not in text  # 산출물은 로컬에 있다


def test_gate_raises_before_publish_when_issues():
    with mock.patch("modules.publisher.publish") as pub:
        with pytest.raises(main.PublishBlocked) as ei:
            main._publish_gate(["x"], CFG, "r.md", None, midweek=False)
    pub.assert_not_called()
    assert ei.value.issues == ["x"]


def test_gate_publishes_when_clean():
    with mock.patch("modules.publisher.publish") as pub:
        main._publish_gate([], CFG, "r.md", "p.md", midweek=False)
    pub.assert_called_once()


def test_gate_midweek_never_publishes_or_raises():
    with mock.patch("modules.publisher.publish") as pub:
        main._publish_gate(["x"], CFG, "r.md", None, midweek=True)
    pub.assert_not_called()


def test_report_incomplete_is_an_exception_with_path_and_failures():
    e = reporter.ReportIncomplete("data/r.md", ["파트1 (…) 실패: 401"])
    assert e.path == "data/r.md" and e.failures == ["파트1 (…) 실패: 401"]
