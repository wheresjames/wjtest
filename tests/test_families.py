"""More package families: zypper (openSUSE) and pacman (Arch) for VMs and
container targets, apk (Alpine) for container targets only; a preset's desktop on another
family's image; a project's packages installed with the target's family. The real runs: the
container targets built and tested, the VMs built and checked."""

from __future__ import annotations

import pytest

from wjtest.catalog import blueprints
from wjtest.providers import container


def manifest(kind="cloud-image", family="zypper", **extra):
    m = {"format": 1, "blueprint": {"name": "x", "version": "1", "description": "x"},
         "source": {"kind": kind, **({"url": "https://example.com/x.qcow2"} if kind == "cloud-image"
                                     else {"image": "docker.io/library/x:1"})},
         "access": {"kind": "cloud-init"}, "system": {"family": family, "disk": "32G"},
         "desktops": {"xfce": {"description": "x", "packages": ["xfwm4"], "dm": "lightdm", "x11": "xfce",
                               "default": "x11", **({"wm": "w.sh"} if kind == "container" else {})}}}
    return blueprints.merge(m, extra)


@pytest.mark.parametrize("family", ["apt", "dnf", "zypper", "pacman"])
def test_vm_families(family):
    assert blueprints.validate(manifest(family=family)) == []


def test_apk_is_for_container_targets_only():
    assert any("container targets" in e for e in blueprints.validate(manifest(family="apk")))
    assert blueprints.validate(manifest("container", "apk"), files=None) == []


def test_an_unknown_family_names_the_known_ones():
    errs = blueprints.validate(manifest(family="xbps"))
    assert any("zypper" in e and "pacman" in e and "apk" in e for e in errs)


def test_a_desktop_lists_packages_per_family():
    ok = manifest(**{"desktops": {"xfce": {"packages_pacman": ["xfwm4"], "packages_aarch64": ["x"]}}})
    assert blueprints.validate(ok) == []
    bad = manifest(**{"desktops": {"xfce": {"packages_xbps": ["xfwm4"]}}})
    assert any("packages_xbps" in e for e in blueprints.validate(bad))


@pytest.mark.parametrize("pm,fam,closest", [("zypper", "zypper", "opensuse-leap-16.0"), ("pacman", "pacman", "arch"),
                                            ("apt", "apt", "debian-13"), ("emerge", "other", "")])
def test_an_inspected_images_package_manager_gives_its_family(pm, fam, closest):
    s = blueprints.suggest({"package_management": pm, "distro": "", "major": ""})
    assert s["family"] == fam and s["closest"] == closest


def test_the_built_in_blueprints_of_the_new_families_load():
    for name, fam in (("opensuse-leap-16.0", "zypper"), ("arch", "pacman")):
        bp = blueprints.load(name)
        assert bp.manifest["system"]["family"] == fam and blueprints.validate(bp.manifest) == []


@pytest.mark.parametrize("family,install", [
    ("zypper", "zypper --non-interactive install --no-recommends xfwm4 xfconf xfce4-settings"),
    ("pacman", "pacman -Syu --noconfirm --needed xfwm4 xfconf xfce4-settings"),
    ("apk", "apk add --no-cache xfwm4 xfconf xfce4-settings"),
    ("dnf", "dnf -y install --setopt=install_weak_deps=False --setopt=retries=5 xfwm4 xfconf xfce4-settings"),
])
def test_a_preset_desktop_on_another_familys_image(family, install):
    """The debian-13-xfce preset on an openSUSE, Arch, Alpine or Fedora image: its packages under that
    family's names, installed with its package manager, FROM the image pinned by digest."""
    dig = "sha256:" + "c" * 64
    blueprints.save(f"t-{family}", {"blueprint": {"extends": "debian-13-xfce", "version": "1"},
                                    "source": {"kind": "container", "image": "docker.io/library/x:1", "digest": dig},
                                    "system": {"family": family}})
    df = container.base_dockerfile(f"t-{family}")
    assert f"FROM docker.io/library/x:1@{dig}" in df and install in df


@pytest.mark.parametrize("family,install,check", [
    ("zypper", "zypper --non-interactive install --no-recommends cmake gcc", "rpm -q --whatprovides cmake gcc"),
    ("pacman", "pacman -Syu --noconfirm --needed cmake gcc", "pacman -Q cmake gcc"),
    ("apk", "apk add --no-cache cmake gcc", "apk info -e cmake gcc"),
    ("apt", "apt-get install -y -qq --no-install-recommends -o Acquire::Retries=5 cmake gcc",
     "dpkg-query -W -f='${Status} ${Package}\\n' cmake gcc"),
])
def test_a_projects_packages_go_in_with_the_targets_family(family, install, check):
    blueprints.save(f"p-{family}", {"blueprint": {"extends": "debian-13-xfce", "version": "1"},
                                    "source": {"kind": "container", "image": "docker.io/library/x:1"},
                                    "system": {"family": family}})
    df = container.dockerfile(f"p-{family}", ["gcc", "cmake"], "prepare.sh")
    assert install in df and check in df and f"WJTEST_FAMILY={family}" in df
