"""발행 전 데이터 품질 검사 — 문제가 있으면 사유 목록을 돌려준다(빈 목록 = 발행 가능).

2026-12-04: KIS 가 20:00~20:27 접속 불가였다. 종목을 시총순으로 조회하다 앞쪽
155종목이 실패해 KOSPI 수급이 시총 기준 5.4%만 모였고(평소 90.7~92.4%,
KOSPI 표에 수급이 없는 ETF·ETN 이 섞여 100% 가 아니다), 지수도 비었다.
개별 실패는 debug 로그뿐이라 아무도 모른 채 채널에 발행됐다.
"""

# 시총 기준 수급 수집률 하한. 2026-09-18~11-27 정상 11주: KOSPI 90.7~92.4%,
# KOSDAQ 98.6~100%. 12-04 장애 주: KOSPI 5.4%.
MIN_FLOW_CAP_COVERAGE = 0.80

_MARKETS = (("kospi", "KOSPI"), ("kosdaq", "KOSDAQ"))


def check_data(processed: dict) -> list[str]:
    issues = []
    for key, label in _MARKETS:
        df = processed.get(key)
        if df is None or getattr(df, "empty", True):
            issues.append(f"{label} 종목 표가 비었다")
            continue
        if "시가총액" not in df.columns or "1주기관매매" not in df.columns:
            issues.append(f"{label} 표에 시가총액·1주기관매매 열이 없다")
            continue
        cap = df["시가총액"].fillna(0)
        total = cap.sum()
        covered = cap[df["1주기관매매"].notna()].sum()
        ratio = covered / total if total else 0.0
        if ratio < MIN_FLOW_CAP_COVERAGE:
            issues.append(
                f"{label} 수급 수집률 {ratio:.1%} (시총 기준, 하한 {MIN_FLOW_CAP_COVERAGE:.0%})")

    info = processed.get("market_info") or {}
    for _, label in _MARKETS:
        if not (info.get(f"{label}_index") or {}).get("종가"):
            issues.append(f"{label} 지수 종가 없음 (KIS 지수 조회 실패)")
    return issues
