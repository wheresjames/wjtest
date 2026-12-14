"""nodemac.keep_awake: a Mac node's display kept awake (an idle display locks the session, and a
locked session stops macOS VMs saving and resuming their states); never outside a node install."""

import json
import subprocess

from wjtest.host import hostos
from wjtest.sharing import nodemac


def test_only_for_a_node_install(tmp_path, monkeypatch):
    started = []
    monkeypatch.setattr(subprocess, "Popen", lambda argv, **kw: started.append(argv))
    monkeypatch.setattr(hostos, "session_locked", lambda uid=None: False)
    assert nodemac.keep_awake(tmp_path / "node-install.json") is None and not started   # someone's own Mac
    rec = tmp_path / "node-install.json"
    rec.write_text(json.dumps({"user": "wjtest"}))
    assert nodemac.keep_awake(rec) is None
    (argv,) = started
    assert argv[:3] == ["caffeinate", "-d", "-w"]


def test_a_locked_session_is_said(tmp_path, monkeypatch):
    monkeypatch.setattr(subprocess, "Popen", lambda argv, **kw: None)
    monkeypatch.setattr(hostos, "session_locked", lambda uid=None: True)
    rec = tmp_path / "node-install.json"
    rec.write_text(json.dumps({"user": "wjtest"}))
    assert "screen is locked" in nodemac.keep_awake(rec)
