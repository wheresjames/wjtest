"""Windows guests on QEMU.

Windows installs from Microsoft's ISO with its blueprint's install/autounattend.xml on a seed CD,
provisions itself at its first login (install/provision.ps1: Windows' own setup, no project's
toolchain) and powers off.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from pathlib import Path

from .. import RECIPES, config
from ..catalog import disktree
from .. import ui, util
from ..project import Project
from . import checkrun, qemu, qmp

WIN_DIR = RECIPES / "windows"
WIN_PS = "powershell -NoProfile -ExecutionPolicy Bypass -File"
# wjtest's own guest scripts, kept current in C:\wjtest (the project adds its own).
SESSION_SCRIPTS = ["wjtest-desktop.ps1", "wjtest-hidden.vbs", "wjtest-session.ps1", "wjtest-app.ps1"]


def download(layout, url: str) -> Path:
    """Into downloads/, under the file name the URL redirects to; resumes a partial download."""
    r = subprocess.run(["curl", "-fsSIL", "-o", "/dev/null", "-w", "%{url_effective}", url],
                       capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"cannot resolve {url}")
    final = r.stdout.strip()
    name = os.path.basename(final.split("?", 1)[0])
    f = layout.downloads / name
    if not f.exists():
        ui.log(f"downloading {name}")
        part = f.with_name(name + ".part")
        if not util.curl(final, part, "-C", "-"):
            raise RuntimeError(f"download of {final} failed")
        part.rename(f)
    return f


def install_file(vm: qemu.VM, name: str) -> Path:
    """One of the unattended install's files: the machine's blueprint's install/<name>, its own
    or what it extends' (the Windows family's)."""
    bp = vm.blueprint()
    if bp and f"install/{name}" in bp.files:
        return bp.files[f"install/{name}"]
    ui.die(f"{vm.g.name}: its blueprint {bp.name if bp else '(none)'} has no install/{name} "
           "(a Windows blueprint has it, or extends one that does: windows)")


def make_seed(vm: qemu.VM, out: Path) -> None:
    g = vm.g
    with tempfile.TemporaryDirectory() as tmp:
        s = Path(tmp)
        xml = install_file(vm, "autounattend.xml").read_text()
        xml = xml.replace("@GUEST@", g.name).replace("@IMAGE_INDEX@", g["GUEST_WIN_IMAGE_INDEX"])
        if g.arch == "aarch64":
            xml = arm64_answers(xml)
        (s / "autounattend.xml").write_text(xml)
        shutil.copy(install_file(vm, "provision.ps1"), s / "wjtest-provision.ps1")
        shutil.copy(str(util.guest_key(vm.layout)) + ".pub", s / "wjtest-key.pub")
        (s / "wjtest-guest.ps1").write_text(f"# Settings of the machine {g.name}, for wjtest-provision.ps1.\n$Guest = '{g.name}'\n")
        util.make_iso(out, "TBSEED", s, joliet_long=True)


def arm64_answers(xml: str) -> str:
    r"""The answer file for Windows on ARM: its components are arm64's, the
    virtio-win drivers come from each folder's ARM64 (w11\ARM64, 2k25\ARM64: whichever the
    answer file names), and Setup skips its TPM and Secure Boot checks (an arm64 machine's UEFI
    firmware has no Microsoft keys; the TPM is there all the same)."""
    import re as _re
    xml = xml.replace('processorArchitecture="amd64"', 'processorArchitecture="arm64"')
    xml = _re.sub(r"\\amd64</Path>", r"\\ARM64</Path>", xml)
    # After the answer file's own WinPE commands, numbered on from them: Setup rejects order
    # numbers with gaps (0x8007000D, "invalid parameter", before it touches the disk).
    pe = xml.find("<RunSynchronous>")
    end = xml.find("</RunSynchronous>", pe)
    if pe < 0 or end < 0:
        raise ValueError("the answer file has no WinPE RunSynchronous to add the arm64 bypasses to")
    last = max(int(n) for n in _re.findall(r"<Order>(\d+)</Order>", xml[pe:end]))
    bypass = "".join(
        f'  <RunSynchronousCommand wcm:action="add"><Order>{last + 1 + i}</Order><Path>reg add HKLM\\SYSTEM\\Setup\\LabConfig '
        f'/v {v} /t REG_DWORD /d 1 /f</Path></RunSynchronousCommand>\n      '
        for i, v in enumerate(("BypassTPMCheck", "BypassSecureBootCheck")))
    xml = xml[:end] + bypass + xml[end:]
    # No Dynamic Update in WinPE: 24H2's Setup on ARM64 failed there (OneSettings, 0x8007000D)
    # before touching the disk; a test machine installs the ISO as it is anyway.
    setup = '<component name="Microsoft-Windows-Setup" processorArchitecture="arm64"'
    i = xml.find(setup)
    if i >= 0 and "<DynamicUpdate>" not in xml:
        j = xml.index(">", i) + 1
        xml = xml[:j] + "\n      <DynamicUpdate><Enable>false</Enable><WillShowUI>Never</WillShowUI></DynamicUpdate>" + xml[j:]
    return xml


def press_keys(qmp_sock: Path, proc: subprocess.Popen) -> None:
    """Answers the ISO's "Press any key to boot from CD or DVD" in the first 25 seconds, with a
    letter: presses that outlast the prompt reach Windows Setup, whose focused button is Cancel."""
    for _ in range(25):
        if proc.poll() is not None:
            return
        try:
            qmp.command(str(qmp_sock), "send-key", {"keys": [{"type": "qcode", "data": "x"}]})
        except (OSError, RuntimeError):
            pass
        time.sleep(1)


def create(vm: qemu.VM) -> None:
    g, layout = vm.g, vm.layout
    if not util.have("swtpm"):
        ui.die("swtpm not found: Windows 11 needs a TPM (apt install swtpm swtpm-tools)")
    if g.arch == "aarch64":
        vars_src = qemu.vars_template(g)       # arm64 UEFI, no Secure Boot keys (Setup's check skipped)
    else:
        if not util.first_file(util.OVMF_SECURE_CODE):
            ui.die("no Secure Boot OVMF firmware (OVMF_CODE*.secboot.fd)")
        vars_src = util.first_file(util.OVMF_SECURE_VARS)
        if not vars_src:
            ui.die("no OVMF variables with Microsoft's keys (OVMF_VARS*.ms.fd)")
    free = util.free_gb(layout.root)
    need = int(g["GUEST_MIN_FREE_GB"] or 40)
    if free < need:
        ui.die(f"only {free} GiB free; {g.name} needs about {need} GiB with its downloads")
    layout.downloads.mkdir(parents=True, exist_ok=True)

    iso_env = config.env("WIN_ISO")
    if iso_env:
        iso = Path(iso_env).expanduser().resolve()
        if not iso.is_file():
            ui.die(f"WJTEST_WIN_ISO: {iso_env} not found")
    elif not g["GUEST_ISO_URL"]:
        # A blueprint with no download (windows-10: Microsoft no longer offers one).
        ui.die(f"{g.name} installs from a user-supplied ISO ({g.desc or 'Windows'}): there is no download for it.\n"
               f"  Run: WJTEST_WIN_ISO=<path to the .iso> wjtest vm create {g.name}")
    else:
        try:
            iso = download(layout, g["GUEST_ISO_URL"])
        except RuntimeError:
            ui.die("could not download the Windows ISO.\n"
                   "  Download it from Microsoft's Evaluation Center (64-bit, English):\n"
                   "  https://www.microsoft.com/evalcenter\n"
                   f"  and run: WJTEST_WIN_ISO=<path to the .iso> wjtest vm create {g.name}")
    try:
        virtio = download(layout, g["GUEST_VIRTIO_URL"])
    except RuntimeError:
        ui.die(f"could not download {g['GUEST_VIRTIO_URL']}")

    image = vm.new_image_dir()
    with qemu.cancellable(image, layout.state / f"provision-{g.name}"):
        _install(vm, image, iso, virtio, vars_src, iso_env)


def _install(vm: qemu.VM, image: Path, iso: Path, virtio: Path, vars_src, iso_env) -> None:
    g = vm.g
    ui.log(f"base disk ({g['GUEST_DISK']}, empty: Windows Setup installs onto it)")
    subprocess.run([util.need_qemu_img(), "create", "-q", "-f", "qcow2", str(image / "base.qcow2"),
                    g["GUEST_DISK"]], check=True)
    shutil.copy(vars_src, image / "OVMF_VARS.base.fd")
    seed = image / "seed.iso"
    make_seed(vm, seed)
    files, state = vm.provision_files(image, seed)
    files.install_iso, files.virtio_iso = iso, virtio
    files.serial.write_text("")

    ui.log(f"installing {g.name} ({g.desc}) headless: Windows, then wjtest's setup on it")
    ui.log("  this takes 20-40 minutes; WJTEST_PROVISION_DISPLAY=gtk shows it in a window")
    ui.log(f"  progress: {files.serial}, {image / 'provision-qemu.log'}")
    t0 = time.time()
    files.tpm_sock = qemu.start_swtpm(state, image / "tpm.base")
    port = util.free_port(int(config.env("SSH_PORT") or 2222))
    # Its screen on a Unix socket in the state directory: Setup can be looked at while it runs
    # (a screenshot through it), headless or not.
    cmd = qemu.build_command(g, "provision", files, port=port, ovmf_code=qemu.ovmf_code_for(g),
                             name=f"wjtest-{g.name}", provision_display=config.env("PROVISION_DISPLAY"),
                             cpus=config.env("VM_CPUS"), memory=config.env("VM_MEMORY"),
                             vnc=state / "provision-vnc.sock")
    proc = qemu.spawn(cmd, image / "provision-qemu.log")
    threading.Thread(target=press_keys, args=(files.qmp, proc), daemon=True).start()
    limit = int(config.env("PROVISION_MINUTES") or g["GUEST_PROVISION_MINUTES"] or 180) * 60
    shown = 0
    while proc.poll() is None:
        if time.time() - t0 > limit:
            proc.kill()
            ui.die(f"provisioning took longer than {limit // 60} minutes; see {files.serial}")
        shown = qemu.console_steps(files.serial, t0, shown)
        time.sleep(10)
    seed.unlink(missing_ok=True)
    shutil.rmtree(state, ignore_errors=True)
    console = files.serial.read_text(errors="replace")
    ok = qemu.PROVISION_OK in console
    if not ok and g.arch == "aarch64" and qemu.PROVISION_FAILED not in console and time.time() - t0 > 300 \
            and (image / "base.qcow2").stat().st_size > 4 * 1024 ** 3:
        # Windows on ARM has no COM port on QEMU's UART: no report comes. It ran and switched
        # itself off with Windows on the disk; the setup layer's SSH (next) tells whether
        # provisioning got that far.
        ui.log("no report on the serial console (Windows on ARM has no COM port there): the setup layer's SSH checks")
        ok = True
    if ok:
        # The base: Windows and what lets wjtest in. wjtest's setup goes on it as its own layer
        # (recipes/setup/windows.ps1, over SSH), as on Linux: built again on the same base in
        # minutes (vm setup).
        bp = vm.blueprint()
        meta = vm.image_meta(layout="layered", base_hash=vm.base_hash(), sources=[
            disktree.record_source(iso, "" if iso_env else g["GUEST_ISO_URL"], "installer"),
            disktree.record_source(virtio, g["GUEST_VIRTIO_URL"], "drivers")],
            **({"blueprint": bp.name, "blueprint_version": bp.version, "blueprint_hash": bp.content_hash()} if bp else {}))
        import json
        (image / "image.json").write_text(json.dumps(meta, indent=2) + "\n")
        ui.log(f"{g.name}'s base installed in {int((time.time() - t0) / 60)} min: {util.du(image / 'base.qcow2')}")
        vm.setup_layer(image)
        vm.finish_image(image, meta)
        ui.log(f"{g.name} created in {int((time.time() - t0) / 60)} min")
        ui.log(f"the evaluation runs {g['GUEST_EVAL_DAYS']} days (wjtest vm list shows until when)")
        ui.log(f"next: wjtest vm up {g.name} && wjtest ssh {g.name}")
    else:
        lines = console.splitlines()
        idx = next((i for i, ln in enumerate(lines) if qemu.PROVISION_FAILED in ln), None)
        qlog = (image / "provision-qemu.log").read_text(errors="replace").strip() \
            if (image / "provision-qemu.log").exists() else ""
        if idx is not None:
            print("\n".join(lines[idx:idx + 41]), file=sys.stderr)
        elif qlog and time.time() - t0 < 120:
            # QEMU itself stopped at once (a device it refused): its own words, not Setup's silence.
            ui.warn("QEMU stopped as it started:\n" + "\n".join(qlog.splitlines()[-10:]))
        else:
            ui.warn("no report from the guest: Setup itself may have stopped (WJTEST_PROVISION_DISPLAY=gtk shows it)")
        (image / "base.qcow2").rename(image / "base.failed.qcow2")
        ui.die(f"provisioning failed (kept as {image / 'base.failed.qcow2'} for inspection)")


# ---- deploy / check -------------------------------------------------------------------

def sync_scripts(vm: qemu.VM, project: Project | None) -> None:
    """wjtest's guest scripts and the project's, current in C:\\wjtest."""
    paths = [str(WIN_DIR / s) for s in SESSION_SCRIPTS]
    if project:
        paths += [str(project.root / s) for s in project.section("deploy", "windows").get("scripts", [])]
    if not vm.scp(*paths, "tester@127.0.0.1:C:/wjtest/"):
        ui.die(f"could not copy wjtest's scripts to {vm.g.name}")


def tar_filter(excludes: list[str], ignored: list[str] = ()):
    """A tarfile filter leaving out the project's exclude patterns (rsync style), and the paths
    git ignores (Project.git_ignored: a folder's ends in '/', all under it with it)."""
    import fnmatch
    files = {x for x in ignored if not x.endswith("/")}
    folders = tuple(x for x in ignored if x.endswith("/"))

    anchored = [e.strip("/") for e in excludes if e.startswith("/")]
    loose = [e.strip("/") for e in excludes if not e.startswith("/")]

    def f(info: tarfile.TarInfo):
        rel = info.name.removeprefix("./")
        if not rel or rel == ".":
            return info
        if rel in files or (rel + "/").startswith(folders):
            return None
        top = rel.split("/", 1)[0]
        if any(fnmatch.fnmatch(top, pat) for pat in anchored):
            return None
        if any(fnmatch.fnmatch(part, pat) for part in rel.split("/") for pat in loose):
            return None
        return info
    return f


def push_source(vm: qemu.VM, project: Project) -> None:
    dest = util.expand(project.section("deploy", "windows").get("dest") or f"{project.name}-src",
                       project.values("windows", guest=vm.g.name))
    ui.log(f"copying the source to {vm.g.name}")
    with tempfile.TemporaryDirectory() as tmp:
        tgz = Path(tmp) / "src.tgz"
        # Keeps the files' times, so the guest's incremental build rebuilds only what changed.
        with tarfile.open(tgz, "w:gz") as t:
            t.add(project.root, arcname=".", filter=tar_filter(project.exclude, project.git_ignored()))
        vm.track(dest, f"{dest}.tgz")
        if not vm.scp(str(tgz), f"tester@127.0.0.1:{dest}.tgz"):
            ui.die("copying the source failed")
    sync_scripts(vm, project)
    script = (f"Remove-Item -Recurse -Force {dest} -ErrorAction SilentlyContinue; "
              f"New-Item -ItemType Directory {dest} | Out-Null; tar -xzf {dest}.tgz -C {dest}; "
              f"if ($LASTEXITCODE) {{ exit 1 }}; Remove-Item {dest}.tgz")
    if vm.ssh(script).returncode != 0:
        ui.die(f"unpacking the source failed in {vm.g.name}")


def deploy_script(commands: list[str]) -> str:
    """C:\\wjtest\\run\\deploy.ps1: [deploy.windows] commands in order, from the home folder,
    each stopping it when it fails; with the compiler set up first when the machine has vsdev
    (an environment with wjtest's msvc tools), as a developer prompt would. The checks get it
    as WJTEST_DEPLOY."""
    lines = ["# wjtest deploy: [deploy.windows] commands (wjtest.toml), written by wjtest",
             "$ErrorActionPreference = 'Continue'",
             "Set-Location $env:USERPROFILE",
             "if (Get-Command vsdev -ErrorAction SilentlyContinue) {",
             "  # The compiler's environment (cl, the Windows SDK, CC, CXX), as vsdev gives it.",
             "  cmd.exe /d /c 'vsdev set' | ForEach-Object {",
             "    if ($_ -match '^([^=]+)=(.*)$') { [Environment]::SetEnvironmentVariable($Matches[1], $Matches[2], 'Process') }",
             "  }",
             "  if ($LASTEXITCODE) { Write-Host 'deploy: setting up the compiler (vsdev) failed'; exit 1 }",
             "}"]
    for c in commands:
        said = c.replace("'", "''")
        lines += ["$global:LASTEXITCODE = 0", c,
                  f"if (-not $? -or $LASTEXITCODE) {{ Write-Host 'deploy: failed: {said}'; "
                  "exit ([Math]::Max(1, [int]$LASTEXITCODE)) }"]
    return "\r\n".join(lines) + "\r\n"


def put_text(vm: qemu.VM, text: str, dest: str, encoding: str = "utf-8") -> None:
    """A file written in the guest, at dest (C:/wjtest/...)."""
    with tempfile.TemporaryDirectory() as tmp:
        f = Path(tmp) / Path(dest).name
        f.write_bytes(text.encode(encoding))
        if not vm.scp(str(f), f"tester@127.0.0.1:{dest}"):
            ui.die(f"could not copy {Path(dest).name} to {vm.g.name}")


def app(vm: qemu.VM, project: Project, values: dict, action: str) -> str:
    """The project's app in the desktop session (wjtest-app.ps1): its command into app.cmd, its
    program's name into app.name, then `action` (restart -Fresh after a deploy, ensure before
    the checks). The command, or "" when the project has none."""
    from ..cli.guestcmds import app_command
    cmd = app_command(project, "windows", values)
    if not cmd:
        return ""
    import importlib.util
    spec = importlib.util.spec_from_file_location("wjtest_agent_app", Path(__file__).parent.parent / "agent" / "app.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    vm.ssh('New-Item -ItemType Directory -Force "C:\\wjtest\\run", "$env:USERPROFILE\\.cache\\wjtest" | Out-Null', quiet=True)
    put_text(vm, f'@{cmd} >> "%USERPROFILE%\\.cache\\wjtest\\app.log" 2>&1\r\n', "C:/wjtest/run/app.cmd")   # a batch file: CRLF
    put_text(vm, mod.program(cmd) + "\r\n", "C:/wjtest/run/app.name")
    if vm.ssh(f"{WIN_PS} C:\\wjtest\\wjtest-app.ps1 {action}").returncode != 0:
        ui.die(f"could not start the app in {vm.g.name}: {cmd}")
    return cmd


def deploy(vm: qemu.VM, project: Project) -> None:
    sec = project.section("deploy", "windows")
    values = project.values("windows", guest=vm.g.name)
    push_source(vm, project)
    from ..cli.guestcmds import copy_files
    copy_files(vm, project, "windows")
    from .. import progress
    progress.report(30, "deploy: building and installing", force=True)
    ui.log(f"building and installing in {vm.g.name}")
    commands = [util.expand(str(c), values) for c in sec.get("commands", [])]
    if commands:
        put_text(vm, deploy_script(commands), "C:/wjtest/run/deploy.ps1", "utf-8-sig")
        if vm.ssh(f"{WIN_PS} C:\\wjtest\\run\\deploy.ps1").returncode != 0:
            ui.die(f"deploy failed in {vm.g.name} (its output is above)")
    if project.section("check", "windows").get("app"):
        progress.report(95, "deploy: starting the app", force=True)
        app(vm, project, values, "restart -Fresh")
    progress.report(100, "deployed", force=True)
    ui.log(f"deployed to {vm.g.name}'s desktop session")


def check(vm: qemu.VM, project: Project, out: Path, only: str | None, bundle: Path) -> int:
    g = vm.g
    sec = project.section("check", "windows")
    values = project.values("windows", sec, guest=g.name)
    if sec.get("require") and not vm.ssh_ok(util.expand(sec["require"], values)):
        ui.die(util.expand(sec.get("require_message", "{guest} is not ready (wjtest deploy {guest})"), values))
    sync_scripts(vm, project)
    the_app = app(vm, project, values, "ensure")
    if not vm.ssh_ok('Remove-Item -Recurse -Force "$env:USERPROFILE\\.cache\\wjtest\\checks", '
                     '"$env:USERPROFILE\\.cache\\wjtest\\out" -ErrorAction SilentlyContinue; '
                     'New-Item -ItemType Directory -Force "$env:USERPROFILE\\.cache\\wjtest", "C:\\wjtest\\run" | Out-Null'):
        ui.die(f"cannot reach {g.name}")
    if not vm.scp("-r", str(bundle), "tester@127.0.0.1:.cache/wjtest/"):
        ui.die("could not copy the checks")
    # The checks run in the desktop session (windows, focus, screenshots exist only there).
    args = util.expand(sec.get("args", ""), values).strip()
    from ..cli.guestcmds import deploy_command
    redeploy = deploy_command(project, "windows", values)
    lines = ["@set PYTHONIOENCODING=utf-8",
             *([f'@set "WJTEST_APP={the_app}"', '@set "WJTEST_APP_LOG=%USERPROFILE%\\.cache\\wjtest\\app.log"']
               if the_app else []),
             *([f'@set "WJTEST_DEPLOY={redeploy}"'] if redeploy else []),
             f'@{g["GUEST_PYTHON"] or "python"} -u "%USERPROFILE%\\.cache\\wjtest\\checks\\run.py" --driver win32 --target {g.name} '
             f'--out "%USERPROFILE%\\.cache\\wjtest\\out" ^']
    arg_lines = [ln.strip() for ln in args.splitlines() if ln.strip()]
    if only:
        arg_lines.append(f"--only {only}")
    for i, ln in enumerate(arg_lines):
        lines.append("  " + ln + (" ^" if i < len(arg_lines) - 1 else ""))
    if not arg_lines:
        lines[-1] = lines[-1].removesuffix(" ^")
    with tempfile.TemporaryDirectory() as tmp:
        cmd = Path(tmp) / "checks.cmd"
        cmd.write_bytes(("\r\n".join(lines) + "\r\n").encode())  # a batch file: CRLF
        if not vm.scp(str(cmd), "tester@127.0.0.1:C:/wjtest/run/checks.cmd"):
            ui.die("could not copy the check command")
    from .. import progress
    progress.report(5, "check: running the checks", force=True)
    ui.log(f"checks in {g.name} (desktop session, win32 driver)")
    out.mkdir(parents=True, exist_ok=True)
    rc = checkrun.run(vm, f"{WIN_PS} C:\\wjtest\\wjtest-desktop.ps1 run C:\\wjtest\\run\\checks.cmd 3600", out)
    if not vm.scp("-r", "tester@127.0.0.1:.cache/wjtest/out/*", f"{out}/"):
        ui.warn("could not copy the results back")
    rc = checkrun.finish(out, rc)
    if the_app:
        (out / "logs").mkdir(parents=True, exist_ok=True)
        if not vm.scp("tester@127.0.0.1:.cache/wjtest/app.log", f"{out}/logs/app.log"):
            ui.warn("could not copy the app's log back")
    shot = out / "shots" / "screen.png"
    if not vm.screenshot(shot):
        shot.unlink(missing_ok=True)
    return rc
