import io

from scanner.progress import emit_progress, finish_progress, format_bar, format_duration


def test_format_bar_empty_total_is_full():
    assert format_bar(0, 0, width=10) == "[##########] 100.0%"


def test_format_bar_partial():
    assert format_bar(1, 4, width=8) == "[##------]  25.0%"


def test_format_bar_clamps_over_100():
    assert format_bar(9, 3, width=4) == "[####] 100.0%"


def test_format_duration():
    assert format_duration(9) == "9s"
    assert format_duration(75) == "1m15s"
    assert format_duration(3661) == "1h01m"


def test_emit_progress_always_prints_a_full_line():
    stream = io.StringIO()
    stream.isatty = lambda: True  # type: ignore[method-assign]
    emit_progress("hello", stream=stream)
    assert stream.getvalue() == "hello\n"


def test_emit_progress_prints_newline_when_not_tty():
    stream = io.StringIO()
    emit_progress("hello", stream=stream)
    assert stream.getvalue() == "hello\n"


def test_finish_progress_is_a_noop():
    stream = io.StringIO()
    stream.isatty = lambda: True  # type: ignore[method-assign]
    finish_progress(stream=stream)
    assert stream.getvalue() == ""
