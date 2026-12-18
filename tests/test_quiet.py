from agent_terminal.attention import IDLE, WORKING
from agent_terminal.quiet import DONE, QuietWatch


def test_a_tool_drawing_its_screen_then_going_quiet_is_idle_once():
    watch = QuietWatch(5)
    assert watch.check(0) is None  # nothing drawn yet
    assert watch.on_output(1) is None
    assert watch.check(5) is None
    assert watch.check(6) == IDLE
    assert watch.check(60) is None


def test_due_in_counts_down_from_the_last_output():
    watch = QuietWatch(5)
    assert watch.due_in(0) == 0.0  # nothing drawn: nothing to wait for
    watch.on_output(1)
    assert watch.due_in(1) == 5
    assert watch.due_in(5.99) == 6 - 5.99
    assert watch.due_in(6) == 0.0
    assert watch.due_in(60) == 0.0


def test_output_after_enter_is_a_turn_and_quiet_after_it_is_done():
    watch = QuietWatch(5)
    watch.on_output(0)
    watch.on_input("fix the bug")
    assert watch.on_output(1) is None  # the echo of typing is no turn
    watch.on_input("\r")
    assert watch.on_output(2) == WORKING
    assert watch.on_output(3) is None
    assert watch.check(7) is None
    assert watch.check(8) == DONE
    assert watch.check(20) is None


def test_ctrl_c_abandons_a_sent_line_before_any_output():
    watch = QuietWatch(5)
    watch.on_input("\r")
    watch.on_input("\x03")
    assert watch.on_output(1) is None


def test_the_terminals_own_replies_are_not_the_user():
    watch = QuietWatch(5)
    watch.on_input("\x1b[I\r")
    assert watch.on_output(1) is None


def test_a_second_enter_during_a_turn_reports_nothing_new():
    watch = QuietWatch(5)
    watch.on_input("\r")
    assert watch.on_output(1) == WORKING
    watch.on_input("\r")
    assert watch.on_output(2) is None
    assert watch.check(7) == DONE


def test_after_a_done_the_next_turn_starts_again():
    watch = QuietWatch(5)
    watch.on_input("\r")
    watch.on_output(0)
    assert watch.check(5) == DONE
    watch.on_input("\r")
    assert watch.on_output(6) == WORKING
    assert watch.check(11) == DONE
