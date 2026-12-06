"""
main.py - 진입점
실행 방법:
  python main.py              # 스케줄러 모드 (레거시, launchd 사용 권장)
  python main.py --run-now    # 즉시 실행 (금요일 마감 기준 주간 보고서)
  python main.py --midweek    # 즉시 실행 (주중 WTD 중간 수급동향)
  python main.py --run-now --republish  # 같은 주 재발행 (볼트 본 덮어쓰기)
"""

import logging
import sys
from pathlib import Path
from typing import Optional

import pandas as pd
import yaml

# ─────────────────────────────────────────
# 로깅 설정 — 실제 설정은 __main__ 에서 modules.log_setup 이 한다.
# import 시점에 설정하면 이 모듈을 import 하는 테스트·검증 스크립트가
# 운영 pipeline.log 를 오염시킨다 (SJAIINV-51).
# ─────────────────────────────────────────

logger = logging.getLogger(__name__)


# ─────────────────────────────────────────
# 설정 로드
# ─────────────────────────────────────────

# ─────────────────────────────────────────
# DB 이력 기반 enrichment
# ─────────────────────────────────────────

def apply_weekly_index_change(db, week_date: str, market_info: dict) -> dict:
    """market_info 의 지수에 주간등락(p)·주간등락률(%)을 채운다 (직전 주 DB 종가 대비).

    DB weekly_market 의 weekly_pt_change·weekly_pct_change 열은 아무 코드도 쓰지 않는다 —
    주간 등락은 항상 여기서 계산한다. regen_report.py 도 이 함수를 쓴다(빈 열을 읽어
    재생성 보고서에만 「미산출」이 나왔다, 2026-12-06).
    """
    for market in ["KOSPI", "KOSDAQ"]:
        idx = market_info.get(f"{market}_index") or {}
        cur_close = idx.get("종가")
        if not cur_close:
            continue
        prev_close = db.get_prev_index_close(market, week_date)
        if prev_close:
            idx["주간등락(p)"] = round(cur_close - prev_close, 2)
            idx["주간등락률(%)"] = round((cur_close - prev_close) / prev_close * 100, 2)
            market_info[f"{market}_index"] = idx
    return market_info


def _enrich_from_db(db, week_date: str, processed: dict) -> dict:
    """DB 이력을 이용해 processed dict 보강:
    - 주간 지수 등락 계산 (직전 주 종가 대비)
    - 2주 / 1개월(4주) / 3개월(12주) 기관/외국인 매매 누적 합산
    """
    n_weeks = db.get_week_count()         # 지수 이력 주 수 (주간등락 계산용)
    n_stock_weeks = db.get_stock_week_count()  # 종목별 투자자 이력 주 수 (다기간 매매 계산용)
    processed["n_weeks_in_db"] = n_weeks
    processed["n_stock_weeks_in_db"] = n_stock_weeks

    # ── 주간 지수 등락 (직전 주 종가 대비) ──
    market_info = processed.get("market_info", {})
    apply_weekly_index_change(db, week_date, market_info)

    # ── 다기간 기관/외국인 매매 누적 ──
    # weekly_stock 이력 기준으로 가용 기간 판단 (첫 주 이후부터 2주 누적 가능)
    PERIOD_MAP = [
        (2,  "2주기관매매",  "2주외국인매매"),
        (4,  "1개월기관매매", "1개월외국인매매"),
        (12, "3개월기관매매", "3개월외국인매매"),
    ]
    for market in ["KOSPI", "KOSDAQ"]:
        df = processed.get(market.lower(), pd.DataFrame())
        if df.empty:
            continue
        for n, inst_col, fore_col in PERIOD_MAP:
            if n_stock_weeks < n:
                continue
            acc = db.get_stock_investor_accumulate(market, n)
            if acc.empty:
                continue
            acc = acc.rename(columns={
                "ticker": "티커",
                "inst_net_sum": inst_col,
                "foreign_net_sum": fore_col,
            })
            df = df.merge(acc[["티커", inst_col, fore_col]], on="티커", how="left")
        processed[market.lower()] = df

    # ── ETF 4주 추이 ──
    # 이미 weekly_stock(market='ETF')에 쌓인 이력만 쓴다 — KRX를 다시 부르지 않는다.
    etf = processed.get("etf_flows", pd.DataFrame())
    if isinstance(etf, pd.DataFrame) and not etf.empty:
        processed["etf_flows"] = _enrich_etf_trend(db, etf, n_weeks=4)

    return processed


def _enrich_etf_trend(db, etf_flows: pd.DataFrame, n_weeks: int = 4) -> pd.DataFrame:
    """ETF별 주간 순매수 추이(오래된 주 → 최신 주)를 리스트 컬럼으로 붙인다.

    렌더러(markdown·Excel)가 DB를 몰라도 되게 여기서 끝낸다. 이력에 없는 ETF는 빈 리스트를
    받는다 — 첫 주에도 섹션이 깨지지 않게 하려는 것이다.
    """
    history = db.get_etf_flow_history(n_weeks=n_weeks)
    inst_by_ticker: dict[str, list] = {}
    fore_by_ticker: dict[str, list] = {}
    if not history.empty:
        for ticker, group in history.sort_values("week_date").groupby("ticker"):
            inst_by_ticker[ticker] = list(group["inst_net_1w"])
            fore_by_ticker[ticker] = list(group["foreign_net_1w"])

    out = etf_flows.copy()
    tickers = out["티커"].astype(str)
    out["기관4주추이"] = [inst_by_ticker.get(t, []) for t in tickers]
    out["외국인4주추이"] = [fore_by_ticker.get(t, []) for t in tickers]
    return out


def load_config(path: str = "config.yaml") -> dict:
    from modules import secrets

    config_path = Path(path)
    if not config_path.exists():
        raise FileNotFoundError(f"설정 파일 없음: {config_path.resolve()}")
    with open(config_path, encoding="utf-8") as f:
        return secrets.resolve(yaml.safe_load(f))


# ─────────────────────────────────────────
# 메인 파이프라인
# ─────────────────────────────────────────

def run_pipeline(config: dict, midweek: bool = False):
    """전체 파이프라인 실행
    midweek=True: 이번 주 월~오늘까지의 중간 수급동향 분석 (--run-now 용)
    """
    logger.info("=" * 60)
    if midweek:
        logger.info("중간 수급동향 파이프라인 시작 (이번 주 ~ 오늘)")
    else:
        logger.info("주간 주가 자금동향 파이프라인 시작")
    logger.info("=" * 60)

    from modules import crawler, processor, database, exporter, visualizer, reporter
    from modules.processor import detect_rotation

    # [1] 데이터 수집
    logger.info("[1/6] 데이터 수집 (KIS + 네이버 증권)...")
    raw = crawler.collect_all(config, midweek=midweek)

    # 전종목 수급(KIS) 폴백 시 DM 경고 (스펙 §4.1) — private-pdf 모드는 텔레그램 발송 전면 금지
    if raw.get("flow_source") == "naver" and config.get("publish"):
        if "--private-pdf" not in sys.argv:
            try:
                from modules import notifier
                notifier.send_message(
                    config["publish"]["notify_chat_id"],
                    "⚠️ WST: KIS 전종목 수급 실패 — Naver 상위200 폴백으로 진행")
            except Exception:
                logger.exception("수급 폴백 통지 실패 (무시)")

    # [2] 데이터 가공
    logger.info("[2/6] 데이터 가공 (파생 컬럼 + 섹터 집계)...")
    processed = processor.process(raw)

    # [3] DB 저장
    logger.info("[3/6] SQLite DB 저장...")
    db_path = config.get("output", {}).get("history_db", "./history.db")
    db = database.Database(db_path)
    week_date = processed.get("week_date", processed.get("base_date", ""))
    max_weeks = config.get("output", {}).get("max_weeks", 52)
    database.upsert_week(db, week_date, processed, max_weeks=max_weeks)

    # DB 이력 기반 enrichment: 주간등락 + 다기간 기관/외국인 매매 누적
    processed = _enrich_from_db(db, week_date, processed)
    n_weeks = processed.get("n_weeks_in_db", 1)
    logger.info(
        f"  DB 누적 이력: {n_weeks}주 | "
        f"2주{'✓' if n_weeks>=2 else '✗'} "
        f"1개월{'✓' if n_weeks>=4 else '✗'} "
        f"3개월{'✓' if n_weeks>=12 else '✗'}"
    )

    # [4] Excel 저장
    logger.info("[4/6] Excel 저장...")
    excel_path = exporter.save_excel(processed, config)
    logger.info(f"  → {excel_path}")

    # [5] 차트 생성
    logger.info("[5/6] 차트 PNG 생성...")
    chart_paths = visualizer.generate_charts(processed, db, config)
    for k, v in chart_paths.items():
        logger.info(f"  → {v}")

    # 섹터 로테이션 감지 (DB 이력 기반)
    rotation_data = {}
    for market in ["KOSPI", "KOSDAQ"]:
        sec_hist = db.get_sector_history(market, n_weeks=4)
        if not sec_hist.empty:
            rotation_data[market] = detect_rotation(sec_hist)

    # [6] AI 보고서 생성 (구독 기반 Claude CLI)
    logger.info(f"[6/6] AI 보고서 생성 (Claude CLI, {config.get('ai', {}).get('model', 'opus')})...")
    from modules import quality
    issues = quality.check_data(processed)
    try:
        report_path = reporter.generate_report(processed, chart_paths, rotation_data, config)
    except reporter.ReportIncomplete as e:
        report_path = e.path
        issues += e.failures
    logger.info(f"  → {report_path}")

    logger.info("=" * 60)
    logger.info("파이프라인 완료!")
    logger.info(f"  Excel:  {excel_path}")
    logger.info(f"  보고서: {report_path}")
    logger.info(f"  차트:   {len(chart_paths)}개")
    logger.info("=" * 60)

    # [6.5] 개인용 보고서 (공유용 + 워치리스트 섹션 — LLM 미사용)
    personal_path = None
    try:
        from modules import watchlist
        personal_path = watchlist.generate_personal_report(report_path, processed, db, config)
    except Exception:
        logger.exception("개인용 보고서 생성 실패 (공유용만 발행)")

    # [7] 발행 — 품질 문제가 있으면 보류한다(PublishBlocked).
    _publish_gate(issues, config, report_path, personal_path, midweek=midweek)


class PublishBlocked(RuntimeError):
    """산출물은 만들었지만 품질 문제로 채널 발행을 보류했다."""

    def __init__(self, issues: list[str]):
        self.issues = list(issues)
        super().__init__("발행 보류: " + " / ".join(self.issues))


def _publish_gate(issues: list, config: dict, report_path, personal_path, *, midweek: bool):
    """품질 문제가 없을 때만 발행한다. 발행 자체의 실패는 파이프라인을 멈추지 않는다.

    2026-12-04 에는 AI 본문 3파트 실패와 KOSPI 수급 누락에도 발행됐다 —
    실패를 HTML 주석으로 바꾸고 결과를 검사하지 않았기 때문이다.
    """
    for issue in issues:
        logger.error(f"품질 문제: {issue}")
    if midweek:
        if config.get("publish"):
            logger.info("중간 실행(midweek) — 발행 단계 생략")
        return
    if not config.get("publish"):
        return
    if issues:
        raise PublishBlocked(issues)
    try:
        from modules import publisher
        publisher.publish(config, report_path, personal_path=personal_path,
                          private_pdf=("--private-pdf" in sys.argv),
                          republish=("--republish" in sys.argv))
    except Exception:
        logging.exception("발행 단계 예외 (파이프라인은 계속)")


def run_with_failure_notice(config: dict, midweek: bool = False):
    """run_pipeline 을 실행하고, 죽으면 DM 으로 알린 뒤 예외를 그대로 다시 올린다.

    통지 코드가 발행 단계에만 있어서, 수집 단계의 미처리 예외는 아무 말 없이
    exit 1 로 끝났다(09-11·09-18 2주 연속, SJAIINV-197). 트레이스백도 boot 로그에만
    남았다 — 여기서 logger.exception 으로 pipeline.log 에도 남긴다.
    """
    try:
        run_pipeline(config, midweek=midweek)
    except PublishBlocked as e:
        logger.error(str(e))
        if "--private-pdf" not in sys.argv and config.get("publish"):
            try:
                from modules import notifier
                reasons = "\n".join(f"- {i[:200]}" for i in e.issues)
                notifier.send_message(
                    config["publish"]["notify_chat_id"],
                    "⚠️ WST 발행 보류 — 보고서·엑셀은 로컬에 생성됨, 채널 발행 안 함\n"
                    f"{reasons}\n"
                    "원인 해소 뒤 재실행: main.py --run-now")
            except Exception:
                logger.exception("발행 보류 통지 전송 실패 (무시)")
        raise
    except Exception as e:
        logger.exception("파이프라인 실패")
        # --private-pdf 는 텔레그램 발송 전면 금지 모드 — 실패 통지도 예외가 아니다
        if "--private-pdf" not in sys.argv and config.get("publish"):
            try:
                from modules import notifier
                notifier.send_message(
                    config["publish"]["notify_chat_id"],
                    f"❌ WST 파이프라인 실패 — 산출물 없음\n{type(e).__name__}: {str(e)[:300]}\n"
                    "상세: pipeline.log · pipeline_boot.log")
            except Exception:
                logger.exception("실패 통지 전송 실패 (무시)")
        raise


# ─────────────────────────────────────────
# 진입점
# ─────────────────────────────────────────

if __name__ == "__main__":
    from modules.log_setup import setup_logging

    setup_logging("pipeline.log")
    config = load_config()

    if "--midweek" in sys.argv:
        # 주중 WTD 중간 수급동향 (월~목 수동 실행 시)
        run_with_failure_notice(config, midweek=True)
    elif "--run-now" in sys.argv:
        # 즉시 실행 — 금요일 마감 기준 주간 보고서
        # (crawler가 weekday를 보고 base_date를 last_friday로 자동 정렬)
        run_with_failure_notice(config, midweek=False)
    else:
        # 스케줄러 시작
        from modules.scheduler import create_scheduler

        logger.info("스케줄러 모드로 시작합니다. (Ctrl+C로 종료)")
        scheduler = create_scheduler(
            pipeline_func=lambda: run_pipeline(config),
            schedule_config=config.get("schedule", {}),
        )
        try:
            scheduler.start()
        except (KeyboardInterrupt, SystemExit):
            logger.info("스케줄러 종료.")
