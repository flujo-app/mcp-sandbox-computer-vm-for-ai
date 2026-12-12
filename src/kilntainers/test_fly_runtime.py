"""Tests for the per-user flyctl bootstrap."""

import io
import os
import tarfile
import zipfile

import pytest

from kilntainers import fly_runtime
from kilntainers.errors import BackendError


def test_install_flyctl_downloads_official_archive(monkeypatch, tmp_path) -> None:
    install_root = tmp_path / "fly"
    zipped = os.name == "nt"
    executable_name = "flyctl.exe" if zipped else "flyctl"
    monkeypatch.setenv("FLYCTL_INSTALL", str(install_root))
    monkeypatch.setattr(fly_runtime.shutil, "which", lambda command: None)
    monkeypatch.setattr(
        fly_runtime,
        "_platform_release",
        lambda: ("windows" if zipped else "Linux", "x86_64", zipped),
    )
    monkeypatch.setattr(
        fly_runtime,
        "_open_url",
        lambda url: io.BytesIO(b"https://downloads.example/flyctl-release"),
    )

    def fake_download(url, destination) -> None:
        assert url == "https://downloads.example/flyctl-release"
        if zipped:
            with zipfile.ZipFile(destination, mode="w") as bundle:
                bundle.writestr(executable_name, b"flyctl-binary")
                bundle.writestr("wintun.dll", b"wireguard-helper")
        else:
            with tarfile.open(destination, mode="w:gz") as bundle:
                payload = b"flyctl-binary"
                member = tarfile.TarInfo(executable_name)
                member.size = len(payload)
                bundle.addfile(member, io.BytesIO(payload))

    monkeypatch.setattr(fly_runtime, "_download", fake_download)

    executable = fly_runtime.install_flyctl()

    assert executable == install_root / "bin" / executable_name
    assert executable.read_bytes() == b"flyctl-binary"
    assert fly_runtime.ensure_flyctl("fly") == str(executable)


@pytest.fixture
def windows_fly_install(monkeypatch, tmp_path):
    installed = tmp_path / "fly" / "bin" / "flyctl.exe"
    installed.parent.mkdir(parents=True)
    monkeypatch.setattr(fly_runtime, "_installed_flyctl", lambda: installed)
    monkeypatch.setattr(fly_runtime.platform, "system", lambda: "Windows")
    monkeypatch.setenv("AUTO_INSTALL_FLYCTL", "true")
    return installed


@pytest.mark.parametrize("shim_name", ["fly.cmd", "FLY.BAT", "flyctl.cmd"])
@pytest.mark.parametrize("native_present", [False, True])
def test_windows_launcher_resolves_native_binary(
    monkeypatch, windows_fly_install, shim_name, native_present
) -> None:
    installed = windows_fly_install
    shim = installed.with_name(shim_name)
    shim.write_text('@echo off\n"%~dp0flyctl.exe" %*\n')
    if native_present:
        installed.write_bytes(b"native")
    monkeypatch.setattr(fly_runtime.shutil, "which", lambda command: str(shim))
    downloads = []

    def install():
        downloads.append(True)
        installed.write_bytes(b"native")
        return installed

    monkeypatch.setattr(fly_runtime, "install_flyctl", install)

    assert fly_runtime.ensure_flyctl("fly") == str(installed)
    assert downloads == ([] if native_present else [True])


def test_broken_windows_launcher_respects_install_opt_out(
    monkeypatch, windows_fly_install
) -> None:
    shim = windows_fly_install.with_name("fly.cmd")
    shim.write_text('@echo off\n"%~dp0flyctl.exe" %*\n')
    monkeypatch.setattr(fly_runtime.shutil, "which", lambda command: str(shim))
    monkeypatch.setenv("AUTO_INSTALL_FLYCTL", "false")

    with pytest.raises(BackendError, match="AUTO_INSTALL_FLYCTL=false"):
        fly_runtime.ensure_flyctl("fly")


def test_explicit_windows_launcher_is_repaired(monkeypatch, windows_fly_install):
    shim = windows_fly_install.with_name("fly.cmd")
    shim.write_text('@echo off\n"%~dp0flyctl.exe" %*\n')
    monkeypatch.setattr(fly_runtime.shutil, "which", lambda command: None)

    def install():
        windows_fly_install.write_bytes(b"native")
        return windows_fly_install

    monkeypatch.setattr(fly_runtime, "install_flyctl", install)
    assert fly_runtime.ensure_flyctl(str(shim)) == str(windows_fly_install)


def test_custom_windows_launcher_is_preserved(
    monkeypatch, tmp_path, windows_fly_install
) -> None:
    shim = tmp_path / "fly.cmd"
    shim.write_text("@echo custom fly wrapper\n")
    windows_fly_install.write_bytes(b"native")
    monkeypatch.setattr(fly_runtime.shutil, "which", lambda command: str(shim))

    assert fly_runtime.ensure_flyctl("fly") == str(shim)
