"""같은 주 재발행: 명시 플래그(--republish)일 때만 볼트 본을 덮어쓴다.

2026-12-06 12/4 재발행 때 vault_ingest 가 「이미 존재」로 실패해 --force 반입을
손으로 했다. 정기 실행은 덮어쓰지 않는다(사용자 결정 2026-12-06) — 실수로 두 번
돌려도 볼트 본은 그대로 남아야 한다.
"""
from unittest import mock

import main
from modules import publisher

from tests.test_publisher import CFG, _setup_report

NAME = "국내증시 자금동향_20260706~0710"


def _publish(tmp_path, ingest_result, **kw):
    md = _setup_report(tmp_path)
    with mock.patch.object(publisher, "dest_name_for", return_value=NAME), \
         mock.patch.object(publisher.subprocess, "run", return_value=ingest_result) as ingest, \
         mock.patch.object(publisher.pdf_export, "md_to_pdf", side_effect=lambda m, p: p), \
         mock.patch.object(publisher.notifier, "send_document"), \
         mock.patch.object(publisher.notifier, "send_message"):
        errs = publisher.publish(CFG, md, **kw)
    return errs, ingest.call_args[0][0]


def _ok():
    return mock.Mock(returncode=0, stdout="반입 완료", stderr="")


def test_regular_publish_does_not_force(tmp_path):
    _, cmd = _publish(tmp_path, _ok())
    assert "--force" not in cmd


def test_republish_passes_force(tmp_path):
    _, cmd = _publish(tmp_path, _ok(), republish=True)
    assert cmd[-1] == "--force" or "--force" in cmd


def test_already_exists_error_hints_republish_flag(tmp_path):
    exists = mock.Mock(returncode=1, stdout="",
                       stderr="오류: 이미 존재: /vault/x.md (--force로 덮어쓰기)")
    errs, _ = _publish(tmp_path, exists)
    assert len(errs) == 1
    assert "--republish" in errs[0]


def test_main_gate_forwards_republish_flag():
    cfg = {"publish": {"notify_chat_id": "1"}}
    with mock.patch("modules.publisher.publish") as pub, \
         mock.patch.object(main.sys, "argv", ["main.py", "--run-now", "--republish"]):
        main._publish_gate([], cfg, "r.md", None, midweek=False)
    assert pub.call_args[1]["republish"] is True


def test_main_gate_default_is_not_republish():
    cfg = {"publish": {"notify_chat_id": "1"}}
    with mock.patch("modules.publisher.publish") as pub, \
         mock.patch.object(main.sys, "argv", ["main.py", "--run-now"]):
        main._publish_gate([], cfg, "r.md", None, midweek=False)
    assert pub.call_args[1]["republish"] is False
