"""Why wjtestd didn't start, as the tray and `wjtest daemon start` explain it."""

from wjtest.host.diagnose import diagnose, log_tail


def test_log_tail_reads_from_the_start_attempt(tmp_path):
    log = tmp_path / "wjtestd.log"
    log.write_text("old crash\n")
    offset = log.stat().st_size
    log.write_text("old crash\nTraceback\nModuleNotFoundError: No module named 'cryptography.x509'\n")
    tail = log_tail(log, offset)
    assert "old crash" not in tail and "cryptography" in tail
    assert log_tail(tmp_path / "missing.log").startswith("(no log")
    assert "wrote nothing" in log_tail(log, log.stat().st_size)


def test_diagnose():
    py = "/opt/wjtest/bin/python3"
    hint = diagnose("ModuleNotFoundError: No module named 'cryptography.x509'", py)
    assert "'cryptography'" in hint and py in hint and "reinstall" in hint
    assert "108 bytes" in diagnose("OSError: AF_UNIX path too long", py)
    assert "port" in diagnose("OSError: [Errno 98] Address already in use", py)
    assert diagnose("something else entirely", py) == ""
