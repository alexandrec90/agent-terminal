"""The window driver's own logic: no window, so no `ci_e2e` marker."""

from __future__ import annotations

from driver import LOG_TAIL_LINES, no_window, tail, truthy


def test_truthy_judges_the_expression_in_the_page():
    wrapped = truthy("document.querySelector('#x')")
    assert "await (document.querySelector('#x'))" in wrapped
    assert "ok: Boolean(value)" in wrapped


def test_truthy_sends_an_element_as_true_since_it_cannot_come_back_by_value():
    assert "value instanceof Node ? true : value" in truthy("x")


def test_no_window_names_what_the_port_said_and_each_logs_tail(tmp_path):
    log = tmp_path / "agent-terminal.log"
    log.write_text("".join(f"line {n}\n" for n in range(LOG_TAIL_LINES + 5)), encoding="utf-8")
    output = tmp_path / "app-output.log"
    output.write_text("renderer failed\n", encoding="utf-8")
    message = no_window("the window never appeared", "[]", [log, output], "no tasks")
    assert message.startswith("the window never appeared\n")
    assert "the debugging port answered: []" in message
    assert "WebView2 processes:\nno tasks" in message
    assert f"line {LOG_TAIL_LINES + 4}" in message
    assert "line 4\n" not in message, "only the tail is kept"
    assert message.endswith(f"{output}:\nrenderer failed")


def test_no_window_leaves_out_processes_it_was_not_given(tmp_path):
    assert "WebView2" not in no_window("x", "y", [])


def test_a_missing_log_says_why_it_has_no_tail(tmp_path):
    assert tail(tmp_path / "missing.log").startswith("(unreadable:")


def test_an_empty_log_says_so(tmp_path):
    log = tmp_path / "agent-terminal.log"
    log.write_text("", encoding="utf-8")
    assert tail(log) == "(empty)"
