"""doctor on faked hosts: its WSL section, what a node inside WSL2 needs; and a
Mac that can't run VMs (a macOS VM) or has no Homebrew."""

from wjtest import config
from wjtest.cli import doctor
from wjtest.host import hostos


def run(monkeypatch, capsys, tmp_path, *, kind=2, mode="nat", init="systemd", windrive=False, node=None,
        rules=None):
    from wjtest.daemon import server
    monkeypatch.setattr(server, "node_config", lambda: node or {})
    monkeypatch.setattr(hostos, "hyperv_rules", lambda: rules)
    monkeypatch.setattr(hostos, "wsl", lambda: kind)
    monkeypatch.setattr(hostos, "wsl_networking", lambda: mode)
    monkeypatch.setattr(hostos, "init_name", lambda: init)
    monkeypatch.setattr(hostos, "mem_total_mb", lambda: 24 * 1024)
    monkeypatch.setattr(hostos, "on_windows_drive", lambda p: windrive)
    fail = doctor.wsl_checks(config.Layout(tmp_path))
    return fail, capsys.readouterr().out


def test_nat_and_no_systemd_are_warnings_not_failures(monkeypatch, capsys, tmp_path):
    fail, out = run(monkeypatch, capsys, tmp_path, mode="nat", init="init")
    assert not fail
    assert "networking: nat" in out and "networkingMode=mirrored" in out
    assert "systemd=true" in out
    assert "24 GiB in WSL's VM" in out


def test_mirrored_with_systemd_is_all_good(monkeypatch, capsys, tmp_path):
    fail, out = run(monkeypatch, capsys, tmp_path, mode="mirrored")
    assert not fail
    assert "✗" not in out and "!" not in out.replace("✓", "")


def test_wsl1_and_a_home_on_a_windows_drive_fail(monkeypatch, capsys, tmp_path):
    fail, out = run(monkeypatch, capsys, tmp_path, kind=1)
    assert fail and "WSL 1" in out
    fail, out = run(monkeypatch, capsys, tmp_path, windrive=True)
    assert fail and "Windows drive" in out


def test_wsls_dns_proxy_is_not_exposure(monkeypatch):
    socks = [("udp", "10.255.255.254", 53), ("tcp", "10.255.255.254", 53), ("tcp", "0.0.0.0", 8080)]
    monkeypatch.setattr(hostos, "wsl", lambda: 2)
    assert [t for _, t in doctor.exposure(socks, {})] == ["tcp 0.0.0.0:8080: not wjtest's; close it or "
                                                          "firewall it (default-deny inbound)"]
    monkeypatch.setattr(hostos, "wsl", lambda: 0)
    assert len(doctor.exposure(socks, {})) == 3


def test_storage_under_wsl_counts_the_windows_drive(monkeypatch, capsys, tmp_path):
    from wjtest import util
    monkeypatch.setattr(hostos, "wsl", lambda: 2)
    monkeypatch.setattr(hostos, "wsl_windows_free_gb", lambda: ("/mnt/c", 34))
    monkeypatch.setattr(util, "free_gb", lambda p: 948)
    monkeypatch.setattr(config, "features", lambda: set(config.FEATURES))
    doctor.tools_and_storage(config.Layout(tmp_path), set(config.FEATURES), [], False)
    got = capsys.readouterr()
    assert "shows 948 GiB free" in got.err and "34 GiB free for" in got.out


# As Windows PowerShell 5 on Windows 11 24H2 writes it (shortened).
HYPERV_JSON = ('[{"Name":"CoreNet-IGMP-In","VMCreatorId":"Any","Protocol":"2","LocalPorts":"Any"},'
               '{"Name":"wjtest-sshd","VMCreatorId":"Any","Protocol":"TCP","LocalPorts":"22"},'
               '{"Name":"wjtest","VMCreatorId":"{40E0AC32-46A5-438A-A0B2-2B479E8F2E90}","Protocol":"TCP",'
               '"LocalPorts":{"value":["7311","7312"],"Count":2}},'
               '{"Name":"other-vm","VMCreatorId":"{11111111-2222-3333-4444-555555555555}","Protocol":"TCP",'
               '"LocalPorts":"8000-9000"}]')


def test_hyperv_rules_are_parsed_and_matched():
    rules = hostos.parse_hyperv_rules(HYPERV_JSON)
    assert rules[2] == {"name": "wjtest", "vm": "{40E0AC32-46A5-438A-A0B2-2B479E8F2E90}", "protocol": "TCP",
                        "ports": ["7311", "7312"]}
    assert hostos.hyperv_allows(rules, 7311) == "wjtest" and hostos.hyperv_allows(rules, 22) == "wjtest-sshd"
    assert hostos.hyperv_allows(rules, 8500) is None           # another VM's rule
    assert hostos.hyperv_allows(rules, 7313) is None           # IGMP's "Any" isn't TCP
    single = hostos.parse_hyperv_rules('{"Name":"x","VMCreatorId":"Any","Protocol":"6","LocalPorts":"7000-7400"}')
    assert hostos.hyperv_allows(single, 7311) == "x"
    assert hostos.parse_hyperv_rules("") is None and hostos.parse_hyperv_rules("nope") is None


def test_a_wsl_node_checks_its_ports_in_hyper_vs_firewall(monkeypatch, capsys, tmp_path):
    node = {"listen": "0.0.0.0:7311", "enrol_port": 7312}
    fail, out = run(monkeypatch, capsys, tmp_path, node=node, rules=hostos.parse_hyperv_rules(HYPERV_JSON))
    assert "Hyper-V firewall: 7311, 7312 let in (rule wjtest)" in out and not fail
    fail, out = run(monkeypatch, capsys, tmp_path, node=node, rules=[])
    assert "nothing lets other computers in on 7311, 7312" in out and "-LocalPorts 7311,7312" in out
    fail, out = run(monkeypatch, capsys, tmp_path, node=node, rules=None)
    assert "couldn't ask Windows" in out
    fail, out = run(monkeypatch, capsys, tmp_path, node=None, rules=[])      # not a node: not asked
    assert "Hyper-V firewall" not in out


def test_a_mac_that_is_a_vm_is_told_its_vms_run_emulated(monkeypatch, capsys):
    monkeypatch.setattr(hostos, "MACOS", True)
    monkeypatch.setattr(hostos, "mac_is_vm", lambda: True)
    doctor.no_hvf()
    c = capsys.readouterr()
    assert "virtual machine itself" in c.out and "emulated" in c.out and "Colima's containers can't run" in c.out
    assert "wjtest settings engines.qemu off" in c.out


def test_without_homebrew_its_line_says_to_get_homebrew_first(monkeypatch, capsys):
    from wjtest import util
    monkeypatch.setattr(hostos, "MACOS", True)
    have = util.have
    monkeypatch.setattr(util, "have", lambda t: False if t == "brew" else have(t))
    assert doctor.finish(False, ["rsync", "--cask tigervnc-viewer"]) == 0
    out = capsys.readouterr().err
    assert "Homebrew first" in out and "https://brew.sh" in out
    assert "brew install rsync" in out and "brew install --cask tigervnc-viewer" in out
    monkeypatch.setattr(util, "have", lambda t: True)
    doctor.finish(False, ["rsync"])
    out = capsys.readouterr().err
    assert "to install what's missing: brew install rsync" in out and "Homebrew first" not in out
