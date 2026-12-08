import shutil
import subprocess
import zipfile

import pytest
from scripts import iron_god_lab as lab


@pytest.fixture
def host(tmp_path, monkeypatch):
    folder = tmp_path / "vm"
    folder.mkdir()
    iso = tmp_path / "windows.iso"
    iso.write_bytes(b"fixture")
    vbox = tmp_path / "VBoxManage.exe"
    vbox.touch()
    monkeypatch.setattr(lab.shutil, "disk_usage", lambda _: shutil._ntuple_diskusage(
        lab.MIN_FREE*2, 0, lab.MIN_FREE))
    calls = []
    def run(*args):
        calls.append(args[1:])
        if args[1] == "--version":
            return "7.2.0r123"
        if args[1] == "showvminfo":
            return 'VMState="poweroff"\nmemory=6144\ncpus=4\n' + "\n".join(
                f'nic{i}="none"' for i in range(1, 5))
        return ""
    monkeypatch.setattr(lab, "run", run)
    return folder, iso, vbox, calls


def test_plan_no_start(tmp_path):
    commands = lab.plan(tmp_path, tmp_path / "windows.iso")
    assert not any(c[0] in {"startvm", "sharedfolder", "unattended"} for c in commands)
    assert commands[1][commands[1].index("--nic1")+1] == "none"


def test_create_powered_off(host):
    folder, iso, vbox, calls = host
    result = lab.provision(folder, iso, lab.digest(iso), vbox)
    assert result["status"] == "VM_CREATED_POWERED_OFF"
    assert not result["engine_installed"] and not result["guest_installed"]
    assert calls[2][0] == "createvm"
    assert calls[-1][0] == "showvminfo"


@pytest.mark.parametrize("fault", ["space", "hash", "exists"])
def test_refuse_before_mutation(host, monkeypatch, fault):
    folder, iso, vbox, calls = host
    expected = lab.digest(iso)
    if fault == "space":
        monkeypatch.setattr(lab.shutil, "disk_usage", lambda _: shutil._ntuple_diskusage(1, 0, 1))
    elif fault == "hash":
        expected = "0"*64
    else:
        (folder / lab.NAME).mkdir()
    with pytest.raises(ValueError):
        lab.provision(folder, iso, expected, vbox)
    assert not any(c[0] == "createvm" for c in calls)


def test_export_only_tracked_source(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo/"engine.py").write_text("pass\n")
    subprocess.run(["git", "-C", str(repo), "add", "engine.py"], check=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=Lab", "-c",
                    "user.email=lab@example.invalid", "commit", "-qm", "fixture"], check=True)
    revision = lab.run("git", "-C", str(repo), "rev-parse", "HEAD")
    (repo/"credentials.txt").write_text("fixture only")
    archive = tmp_path/"source.zip"
    result = lab.export_source(repo, revision, archive)
    assert result["sha256"] == lab.digest(archive)
    with zipfile.ZipFile(archive) as z:
        assert z.namelist() == ["engine.py"]
    with pytest.raises(ValueError):
        lab.export_source(repo, revision, archive)

def test_guest_refuses_physical_host_before_writing(tmp_path, monkeypatch):
    from scripts import iron_god_lab_guest as guest
    monkeypatch.setattr(guest.sys, "platform", "linux")
    dest = tmp_path / "new"
    with pytest.raises(ValueError, match="WINDOWS_GUEST"):
        guest.install(tmp_path/"source", "", tmp_path, tmp_path/"lock", "", dest)
    assert not dest.exists()


@pytest.mark.parametrize("entry", ["../outside", "C:/outside", "/absolute"])
def test_guest_rejects_unsafe_archive(tmp_path, entry):
    from scripts import iron_god_lab_guest as guest
    archive = tmp_path/"bad.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr(entry, "fixture")
    dest = tmp_path/"source"
    with pytest.raises(ValueError, match="UNSAFE_PATH"):
        guest.checked_extract(archive, dest)
    assert not dest.exists()


def test_guest_install_requires_exact_input_hashes(tmp_path, monkeypatch):
    from scripts import iron_god_lab_guest as guest
    monkeypatch.setattr(guest, "guest_check", lambda: None)
    archive = tmp_path/"source.zip"
    archive.write_bytes(b"fixture")
    dest = tmp_path/"new"
    with pytest.raises(ValueError, match="INPUT_DIGEST"):
        guest.install(archive, "0"*64, tmp_path, tmp_path/"lock", "", dest)
    assert not dest.exists()
