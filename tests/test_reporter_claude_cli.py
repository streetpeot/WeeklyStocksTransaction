"""보고서 본문을 구독 기반 Claude CLI 로 생성한다 (API 종량제 경로 제거).

2026-12-04 주간 보고서가 Anthropic API 401(invalid x-api-key, 결제 실패 뒤
키 무효화)로 본문 없이 발행됐다. 본문 생성을 다른 프로젝트(MacroInterpreter)처럼
`claude -p` 로 옮기고, 실패한 파트가 있으면 조용히 넘어가지 않고 알린다.
"""
import json
import subprocess
from pathlib import Path
from unittest import mock

import pytest

from modules import reporter

AI = {"model": "opus", "effort": "high", "timeout_sec": 60, "claude_bin": "/x/claude"}


def _done(stdout="", returncode=0, stderr=""):
    return subprocess.CompletedProcess(args=[], returncode=returncode,
                                       stdout=stdout, stderr=stderr)


def _ok(text="## 1. 본문", **extra):
    d = {"type": "result", "subtype": "success", "is_error": False,
         "result": text, "stop_reason": "end_turn"}
    d.update(extra)
    return _done(json.dumps(d, ensure_ascii=False))


def _call(prompt="프롬프트", ai=AI, **patches):
    with mock.patch.object(reporter.subprocess, "run", **patches) as run:
        out = reporter._call_claude_cli(prompt, ai)
    return out, run


def test_returns_result_text_on_success():
    out, _ = _call(return_value=_ok("## 1. 이번 주 시장 요약\n본문"))
    assert out == "## 1. 이번 주 시장 요약\n본문"


def test_prompt_goes_on_stdin_with_isolating_flags():
    _, run = _call(prompt="데이터 프롬프트", return_value=_ok())
    argv = run.call_args[0][0]
    kw = run.call_args[1]
    assert argv[0] == "/x/claude"
    assert argv[1] == "-p"
    assert argv[argv.index("--model") + 1] == "opus"
    assert argv[argv.index("--effort") + 1] == "high"
    assert argv[argv.index("--tools") + 1] == ""
    assert argv[argv.index("--output-format") + 1] == "json"
    for flag in ("--safe-mode", "--strict-mcp-config", "--no-session-persistence",
                 "--system-prompt"):
        assert flag in argv
    assert "데이터 프롬프트" not in argv  # argv 가 아니라 stdin 으로
    assert kw["input"] == "데이터 프롬프트"
    assert kw["timeout"] == 60


def test_claude_bin_tilde_is_expanded():
    _, run = _call(ai={**AI, "claude_bin": "~/.local/bin/claude"}, return_value=_ok())
    assert run.call_args[0][0][0] == str(Path("~/.local/bin/claude").expanduser())


def test_env_drops_api_key_and_parent_session_vars(monkeypatch):
    """ANTHROPIC_API_KEY 가 넘어가면 CLI 가 구독 대신 종량제 API 로 과금된다."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-should-not-pass")
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "cli")
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setenv("HOME", "/Users/me")
    _, run = _call(return_value=_ok())
    env = run.call_args[1]["env"]
    assert "ANTHROPIC_API_KEY" not in env
    assert not any(k.startswith("CLAUDE") for k in env)
    assert env["HOME"] == "/Users/me"
    assert "PATH" in env


@pytest.mark.parametrize("result, needle", [
    (_done("", returncode=1, stderr="Not logged in"), "Not logged in"),
    (_done("not json"), "JSON"),
    (_done(json.dumps({"type": "result", "subtype": "success", "is_error": True,
                       "result": "Claude usage limit reached"})), "usage limit"),
    (_done(json.dumps({"type": "result", "subtype": "error_max_turns",
                       "is_error": False, "result": "x"})), "error_max_turns"),
    (_ok("   "), "빈 응답"),
    (_ok("잘린 본문", stop_reason="max_tokens"), "max_tokens"),
])
def test_failures_raise_with_cause(result, needle):
    with pytest.raises(reporter.ClaudeCLIError) as ei:
        _call(return_value=result)
    assert needle in str(ei.value)


def test_timeout_raises():
    with pytest.raises(reporter.ClaudeCLIError) as ei:
        _call(side_effect=subprocess.TimeoutExpired(cmd="claude", timeout=60))
    assert "60" in str(ei.value)


def test_missing_binary_raises():
    with pytest.raises(reporter.ClaudeCLIError) as ei:
        _call(side_effect=FileNotFoundError("/x/claude"))
    assert "/x/claude" in str(ei.value)


# ─── generate_report: 실패한 파트를 숨기지 않는다 ───

def _cfg(tmp_path):
    return {"ai": AI, "output": {"report_dir": str(tmp_path)}}


def _gen(tmp_path, side_effect):
    with mock.patch.object(reporter, "_build_data_context",
                           return_value={"base_date": "20261204"}), \
         mock.patch.object(reporter, "_build_prompt_part1", return_value="p1"), \
         mock.patch.object(reporter, "_build_prompt_part2", return_value="p2"), \
         mock.patch.object(reporter, "_build_prompt_part3", return_value="p3"), \
         mock.patch.object(reporter, "_append_etf_section", side_effect=lambda t, p: t), \
         mock.patch.object(reporter, "_call_claude_cli", side_effect=side_effect) as cli:
        return reporter.generate_report({"base_date": "20261204"}, {}, {}, _cfg(tmp_path)), cli


def test_generate_report_uses_cli_for_three_parts(tmp_path):
    path, cli = _gen(tmp_path, side_effect=["## 1", "## 3", "## 5"])
    assert cli.call_count == 3
    assert [c[0][0] for c in cli.call_args_list] == ["p1", "p2", "p3"]
    text = Path(path).read_text(encoding="utf-8")
    assert "## 1" in text and "## 3" in text and "## 5" in text


def test_generate_report_raises_incomplete_after_saving(tmp_path):
    err = reporter.ClaudeCLIError("Claude usage limit reached")
    with pytest.raises(reporter.ReportIncomplete) as ei:
        _gen(tmp_path, side_effect=["## 1", err, "## 5"])
    e = ei.value
    assert Path(e.path).exists()  # 점검·재실행용으로 파일은 남긴다
    assert len(e.failures) == 1
    assert "파트2" in e.failures[0] and "usage limit" in e.failures[0]


def test_generate_report_needs_no_api_key(tmp_path):
    """config 에 api_key 가 없어도 동작한다 — 키체인 wst-anthropic 의존 제거."""
    path, _ = _gen(tmp_path, side_effect=["a", "b", "c"])
    assert Path(path).exists()
