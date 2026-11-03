"""The openshift-admin host command: install-host.sh, the commands it installs and assemble-image.sh --install.

Podman, systemctl, loginctl, sudo and the account tools are replaced by fakes
that record their arguments, so the tests cover what the scripts ask for
without a container runtime. The shared (root) installer runs in a user
namespace where the test is root over private copies of /etc and /usr/local.
"""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from layersmith.openshift import host
from tests.test_api import client, run_pending_build  # noqa: F401 - fixture
from tests.test_openshift import OpenShiftBackend, create_and_build
from tests.test_splitting import assemble, download_all, split

BASH = shutil.which("bash")
pytestmark = pytest.mark.skipif(BASH is None, reason="needs bash")

FAKE_PODMAN = """#!/bin/bash
echo "podman $*" >> "$FAKE_LOG"
# A container is "running" from podman run until podman rm, like the real one.
state=${FAKE_LOG%/*}/running
case "$1 $2" in
  "container inspect") if [[ -e $state ]]; then echo running; else echo absent; exit 1; fi ;;
  "image exists" | "image inspect") [[ -z ${FAKE_NO_IMAGE:-} ]] ;;
  "unshare cat") echo "0 1000 1"; [[ -n ${FAKE_NO_SUBUID:-} ]] || echo "1 100000 65536" ;;
  "run -d" | "run --rm") touch "$state" ;;
  "rm -f") rm -f "$state" ;;
  *) exit 0 ;;
esac
"""
FAKE_SYSTEMCTL = """#!/bin/bash
echo "systemctl $*" >> "$FAKE_LOG"
[[ -z ${FAKE_NO_SYSTEMD:-} ]] || exit 1
# The service's ExecStart runs the container.
case "$*" in
  "--user restart openshift-admin.service" | "--user start openshift-admin.service" \\
  | "restart openshift-admin-container.service") touch "${FAKE_LOG%/*}/running" ;;
esac
exit 0
"""
FAKE_LOGINCTL = """#!/bin/bash
echo "loginctl $*" >> "$FAKE_LOG"
[[ $1 == show-user ]] && echo no
exit 0
"""
FAKE_ACCOUNTS = {
    "groupadd": '#!/bin/bash\necho "groupadd $*" >> "$FAKE_LOG"\necho "${@: -1}:x:990:" >> /etc/group\n',
    "usermod": '#!/bin/bash\necho "usermod $*" >> "$FAKE_LOG"\n',
    "visudo": '#!/bin/bash\necho "visudo $*" >> "$FAKE_LOG"\n',
}


def _fakes(bin_dir: Path, extra: dict | None = None):
    bin_dir.mkdir(exist_ok=True)
    for name, body in {"podman": FAKE_PODMAN, "systemctl": FAKE_SYSTEMCTL, "loginctl": FAKE_LOGINCTL,
                       **(extra or {})}.items():
        (bin_dir / name).write_text(body)
        (bin_dir / name).chmod(0o755)


@pytest.fixture
def fake_host(tmp_path):
    bin_dir, home = tmp_path / "fakebin", tmp_path / "home"
    _fakes(bin_dir)
    home.mkdir()
    log = tmp_path / "calls.log"
    env = {"HOME": str(home), "PATH": f"{bin_dir}:{home}/.local/bin:/usr/bin:/bin", "FAKE_LOG": str(log),
           "TERM": "dumb"}

    def run(argv, extra=None, **kw):
        return subprocess.run(argv, capture_output=True, text=True, env={**env, **(extra or {})}, timeout=60, **kw)

    def calls():
        return log.read_text().splitlines() if log.exists() else []

    return {"home": home, "run": run, "calls": calls, "log": log, "tmp": tmp_path}


def write_installer(tmp_path, image="localhost/openshift-admin:1.0.1"):
    path = tmp_path / host.INSTALLER
    path.write_text(host.installer(image, "openshift-admin-1.0.1.tar"))
    return path


def test_installer_embeds_every_host_file_and_parses(tmp_path):
    text = host.installer("localhost/openshift-admin:1.0.1", "openshift-admin-1.0.1.tar")
    for placeholder in ("@COMMAND@", "@ENTER@", "@CONTAINER@", "@ENSURE_USER@", "@UNIT@", "@PERSONAL@",
                        "@IMAGE@", "@ARCHIVE@"):
        assert placeholder not in text
    assert text.count("@GROUP@") == 3  # the sudoers rule (twice) and the sed that fills it in
    assert "IMAGE=localhost/openshift-admin:1.0.1" in text and "--archive openshift-admin-1.0.1.tar" in text
    assert "/run/openshift-admin-ensure-user.lock" in text and "opencode" not in text
    subprocess.run([BASH, "-n", str(write_installer(tmp_path))], check=True)
    for name in ("openshift-admin", "openshift-admin-enter", "openshift-admin-container", "personal-install.sh",
                 "personal-openshift-admin"):
        subprocess.run([BASH, "-n", str(host.HOST_DIR / name)], check=True)


@pytest.mark.skipif(not shutil.which("shellcheck"), reason="shellcheck is not installed")
def test_host_scripts_pass_shellcheck(tmp_path):
    (tmp_path / "ensure-user").write_text(host.ensure_user())
    scripts = [str(write_installer(tmp_path)), str(tmp_path / "ensure-user")] + [
        str(host.HOST_DIR / n) for n in ("openshift-admin-enter", "openshift-admin-container",
                                         "personal-openshift-admin")]
    result = subprocess.run(["shellcheck", "-s", "bash", "-S", "warning", *scripts], capture_output=True, text=True)
    assert result.returncode == 0, result.stdout


# ------------------------------------------------------------ the shared container (as root)

def _userns_root() -> bool:
    return shutil.which("unshare") is not None and subprocess.run(
        ["unshare", "-rm", "true"], capture_output=True).returncode == 0


needs_userns = pytest.mark.skipif(not _userns_root(), reason="needs unprivileged user namespaces (unshare -rm)")


@pytest.fixture
def fake_root(tmp_path):
    """Run bash as root over private copies of /etc and /usr/local, with fake podman and account tools."""
    bin_dir, etc, usr_local = tmp_path / "fakebin", tmp_path / "etc", tmp_path / "usr-local"
    _fakes(bin_dir, FAKE_ACCOUNTS)
    subprocess.run(["cp", "-r", "/etc", str(etc)], capture_output=True)  # unreadable files are skipped
    for d in ("sudoers.d", "systemd/system"):
        (etc / d).mkdir(parents=True, exist_ok=True)
    with open(etc / "passwd", "a") as passwd:
        passwd.write(f"alice:x:4242:4242:Alice:{tmp_path}/home/alice:/bin/bash\n")
    with open(etc / "group", "a") as group:
        group.write("alice:x:4242:\n")
    (tmp_path / "home/alice").mkdir(parents=True)
    usr_local.mkdir()
    log = tmp_path / "calls.log"

    def run(script, env=None):
        wrapper = (f"mount --bind {etc} /etc && mount --bind {usr_local} /usr/local && {script}")
        return subprocess.run(["unshare", "-rm", BASH, "-c", wrapper], capture_output=True, text=True, timeout=60,
                              cwd=tmp_path, env={"PATH": f"{bin_dir}:/usr/bin:/bin", "FAKE_LOG": str(log),
                                                 "TERM": "dumb", **(env or {})})

    def calls():
        return log.read_text().splitlines() if log.exists() else []

    return {"run": run, "calls": calls, "log": log, "etc": etc, "usr": usr_local, "tmp": tmp_path}


@needs_userns
def test_shared_install_sets_up_the_command_service_sudo_rule_and_group(fake_root):
    installer = write_installer(fake_root["tmp"])
    (fake_root["tmp"] / "openshift-admin-1.0.1.tar").write_bytes(b"")
    result = fake_root["run"](f"bash {installer} --archive openshift-admin-1.0.1.tar --users 'alice bob'")
    assert result.returncode == 0, result.stdout + result.stderr
    calls = fake_root["calls"]()
    assert "podman load -i openshift-admin-1.0.1.tar" in calls
    assert "groupadd -r openshift-admin" in calls and "usermod -aG openshift-admin alice" in calls
    assert "systemctl enable openshift-admin-container.service" in calls
    assert "systemctl restart openshift-admin-container.service" in calls
    usr, etc = fake_root["usr"], fake_root["etc"]
    command = usr / "bin/openshift-admin"
    assert command.read_text().rstrip("\n") == (host.HOST_DIR / "openshift-admin").read_text().rstrip("\n")
    assert os.access(command, os.X_OK) and os.readlink(usr / "bin/openshift_admin") == "openshift-admin"
    libexec = usr / "libexec/openshift-admin-container"
    assert (libexec / "ensure-user").read_text().rstrip("\n") == host.ensure_user()
    assert os.access(libexec / "openshift-admin-enter", os.X_OK) and os.access(libexec / "openshift-admin-container", os.X_OK)
    sudoers = etc / "sudoers.d/openshift-admin-container"
    assert sudoers.stat().st_mode & 0o777 == 0o440
    assert ("%openshift-admin ALL=(root) NOPASSWD: /usr/local/libexec/openshift-admin-container/openshift-admin-enter"
            in sudoers.read_text())
    conf = (etc / "openshift-admin-container/container.conf").read_text()
    assert "IMAGE=localhost/openshift-admin:1.0.1" in conf and "MOUNTS=/home" in conf and "NETWORK=host" in conf
    assert (etc / "openshift-admin-container/env").exists()
    assert "Done." in result.stdout


@needs_userns
def test_shared_update_follows_the_image_and_keeps_the_settings(fake_root):
    assert fake_root["run"](f"bash {write_installer(fake_root['tmp'])}").returncode == 0
    conf = fake_root["etc"] / "openshift-admin-container/container.conf"
    conf.write_text(conf.read_text().replace("NETWORK=host", "NETWORK=bridge"))
    (fake_root["etc"] / "openshift-admin-container/env").write_text("HTTPS_PROXY=http://proxy.example:3128\n")
    result = fake_root["run"](f"bash {write_installer(fake_root['tmp'], 'localhost/openshift-admin:1.0.2')}")
    assert result.returncode == 0, result.stderr
    text = conf.read_text()
    assert "IMAGE=localhost/openshift-admin:1.0.2" in text and "NETWORK=bridge" in text
    assert "proxy.example" in (fake_root["etc"] / "openshift-admin-container/env").read_text()


@needs_userns
def test_shared_install_needs_root_and_suggests_personal(fake_host):
    result = fake_host["run"]([BASH, str(write_installer(fake_host["tmp"]))])
    assert result.returncode == 1 and "run as root" in result.stderr and "--personal" in result.stderr


@needs_userns
def test_enter_runs_ensure_user_then_a_shell_as_the_caller(fake_root):
    assert fake_root["run"](f"bash {write_installer(fake_root['tmp'])} --no-start").returncode == 0
    (fake_root["tmp"] / "running").touch()
    enter = "/usr/local/libexec/openshift-admin-container/openshift-admin-enter"
    home = f"{fake_root['tmp']}/home/alice"
    conf = fake_root["etc"] / "openshift-admin-container/container.conf"
    conf.write_text(conf.read_text().replace("MOUNTS=/home", f"MOUNTS={fake_root['tmp']}/home"))
    fake_root["log"].unlink()
    result = fake_root["run"](f"cd {home} && {enter} oc get pods -n 'my ns' </dev/null", {"SUDO_UID": "4242"})
    assert result.returncode == 0, result.stderr
    calls = [c for c in fake_root["calls"]() if c.startswith("podman exec")]
    assert calls[0] == f"podman exec -i --user 0 openshift-admin /bin/bash -s -- alice 4242 4242 {home} 4242:alice"
    assert calls[1] == (f"podman exec -i --user 4242 --workdir {home} -e HOME={home} -e USER=alice -e LOGNAME=alice "
                        "-e TERM=dumb openshift-admin /bin/bash -lc \"$@\" openshift-admin oc get pods -n my ns")
    # Only sudo's SUDO_UID is trusted; root and a missing SUDO_UID are refused.
    assert "not directly" in fake_root["run"](enter).stderr
    assert "not as root" in fake_root["run"](enter, {"SUDO_UID": "0"}).stderr
    # A home outside MOUNTS is refused rather than silently missing.
    conf.write_text(conf.read_text().replace(f"MOUNTS={fake_root['tmp']}/home", "MOUNTS=/srv"))
    assert "is not shared" in fake_root["run"](enter, {"SUDO_UID": "4242"}).stderr


@needs_userns
def test_container_runs_without_capabilities_with_homes_and_host_ca(fake_root):
    assert fake_root["run"](f"bash {write_installer(fake_root['tmp'])} --no-start").returncode == 0
    result = fake_root["run"]("/usr/local/libexec/openshift-admin-container/openshift-admin-container command")
    assert result.returncode == 0, result.stderr
    command = result.stdout
    for part in ("--cap-drop ALL", "--security-opt no-new-privileges", "--security-opt label=disable", "--init",
                 "--network host", "-v /home:/home:rslave", "localhost/openshift-admin:1.0.1 sleep infinity"):
        assert part in command
    assert "docker.sock" not in command and "--privileged" not in command


@needs_userns
def test_shared_uninstall_keeps_settings(fake_root):
    installer = write_installer(fake_root["tmp"])
    assert fake_root["run"](f"bash {installer} --no-start").returncode == 0
    result = fake_root["run"](f"bash {installer} --uninstall")
    assert result.returncode == 0, result.stderr
    assert not (fake_root["usr"] / "bin/openshift-admin").exists()
    assert not (fake_root["etc"] / "sudoers.d/openshift-admin-container").exists()
    assert (fake_root["etc"] / "openshift-admin-container/container.conf").exists()


# ------------------------------------------------------------ --personal (rootless, one user)

def test_personal_install_loads_tags_and_starts_the_user_service(fake_host):
    installer = write_installer(fake_host["tmp"])
    (fake_host["tmp"] / "openshift-admin-1.0.1.tar").write_bytes(b"")
    result = fake_host["run"]([BASH, str(installer), "--personal", "--archive", "openshift-admin-1.0.1.tar"],
                              cwd=fake_host["tmp"])
    assert result.returncode == 0, result.stderr
    calls = fake_host["calls"]()
    assert "podman load -i openshift-admin-1.0.1.tar" in calls
    assert "podman tag localhost/openshift-admin:1.0.1 localhost/openshift-admin:current" in calls
    assert "systemctl --user restart openshift-admin.service" in calls
    home = fake_host["home"]
    command = home / ".local/bin/openshift-admin"
    assert command.read_text().rstrip("\n") == (host.HOST_DIR / "personal-openshift-admin").read_text().rstrip("\n")
    assert os.readlink(home / ".local/bin/openshift_admin") == "openshift-admin"
    unit = home / ".config/systemd/user/openshift-admin.service"
    assert unit.read_text().rstrip("\n") == (host.HOST_DIR / "personal-openshift-admin.service").read_text().rstrip("\n")


def test_personal_without_a_subuid_range_explains_instead_of_failing_in_podman_load(fake_host):
    installer = write_installer(fake_host["tmp"])
    (fake_host["tmp"] / "openshift-admin-1.0.1.tar").write_bytes(b"")
    result = fake_host["run"]([BASH, str(installer), "--personal", "--archive", "openshift-admin-1.0.1.tar"],
                              {"FAKE_NO_SUBUID": "1"}, cwd=fake_host["tmp"])
    assert result.returncode == 1 and "no subuid/subgid range" in result.stderr
    assert "sudo bash install-host.sh" in result.stderr
    assert not any(c.startswith("podman load") for c in fake_host["calls"]())


def test_personal_command_runs_a_shell_or_one_command(fake_host):
    command = str(host.HOST_DIR / "personal-openshift-admin")
    (fake_host["tmp"] / "running").touch()
    assert fake_host["run"]([BASH, command, "oc", "get", "pods"], stdin=subprocess.DEVNULL).returncode == 0
    execs = [c for c in fake_host["calls"]() if c.startswith("podman exec")]
    assert execs[0] == 'podman exec -i -e TERM=dumb openshift-admin /bin/bash -lc "$@" personal-openshift-admin oc get pods'


# ------------------------------------------------------------ build page and assemble-image.sh

@pytest.fixture
def os_client(client):  # noqa: F811
    client.state["build_service"].backend = OpenShiftBackend()
    return client


def _small_export(client, build_id, size=2_500_000):
    import hashlib

    from layersmith.models import Build

    client.state["settings"].split_part_bytes = 1_000_000
    with client.state["session_factory"]() as session:
        build = session.get(Build, build_id)
        data = os.urandom(size)
        Path(build.export_path).write_bytes(data)
        build.export_size, build.export_sha256 = size, hashlib.sha256(data).hexdigest()
        session.commit()


def test_build_page_offers_install_host_sh(os_client):
    _, build_id = create_and_build(os_client)
    shift = os_client.get(f"/api/builds/{build_id}").json()["openshift"]
    assert shift["commands"]["install"] == ('sudo bash install-host.sh --archive openshift-admin-1.0.0.tar '
                                            '--users "alice bob"')
    assert shift["commands"]["install_personal"] == "bash install-host.sh --personal --archive openshift-admin-1.0.0.tar"
    assert "install-host.sh" in {f["name"] for f in shift["downloads"]}
    response = os_client.get(f"/api/builds/{build_id}/openshift/files/install-host.sh")
    assert response.status_code == 200 and "IMAGE=localhost/openshift-admin:1.0.0" in response.text
    readme = os_client.get(f"/api/builds/{build_id}/openshift/files/README.md").text
    assert "sudo bash install-host.sh --archive openshift-admin-1.0.0.tar" in readme and "openshift_admin" in readme


def test_split_download_all_brings_the_installer_readme_and_manifest(os_client):
    _, build_id = create_and_build(os_client)
    _small_export(os_client, build_id)
    status = split(os_client, build_id)
    names = [f["name"] for f in status["files"]]
    assert status["host_install"] == "openshift-admin"
    assert {"install-host.sh", "README.md", "openshift-admin.ini", "assemble-image.sh"} <= set(names)
    kit = os_client.get(f"/api/builds/{build_id}/split/install-host.sh")
    assert kit.status_code == 200 and "openshift-admin-container" in kit.text
    size = next(f["size"] for f in status["files"] if f["name"] == "install-host.sh")
    assert size == len(kit.content)
    listed = os_client.get(f"/api/builds/{build_id}/files").json()["files"]
    assert "install-host.sh" in {f["name"] for f in listed if f["group"] == "Split archive"}
    script = os_client.get(f"/api/builds/{build_id}/split/download-all.sh").text
    assert "/split/install-host.sh" in script and "/split/README.md" in script


def test_assemble_install_runs_the_shared_installer_with_sudo(os_client, fake_host):
    _, build_id = create_and_build(os_client)
    _small_export(os_client, build_id)
    directory = download_all(os_client, build_id, split(os_client, build_id), fake_host["tmp"] / "transfer")
    help_text = assemble(directory, "--help").stdout
    assert "--install" in help_text and "--users" in help_text and "--personal" in help_text
    fake_sudo = fake_host["tmp"] / "fakebin" / "sudo"
    fake_sudo.write_text('#!/bin/bash\n{ printf "sudo [%s] [%s] <installer>" "$1" "$2"; shift 3; '
                         'printf " %s" "$@"; echo; } >> "$FAKE_LOG"\n')
    fake_sudo.chmod(0o755)
    env = {**os.environ, "HOME": str(fake_host["home"]), "FAKE_LOG": str(fake_host["log"]),
           "PATH": f"{fake_host['tmp']}/fakebin:/usr/bin:/bin"}
    result = assemble(directory, "--install", "--users", "alice bob", env=env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert fake_host["calls"]() == [
        f"sudo [bash] [-c] <installer> install-host.sh --archive {directory}/openshift-admin-1.0.0.tar "
        "--image localhost/openshift-admin:1.0.0 --users alice bob"]
    # --personal runs the same installer as the caller, without sudo.
    fake_host["log"].unlink()
    result = assemble(directory, "--install", "--personal", env=env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert not any(c.startswith("sudo") for c in fake_host["calls"]())
    assert "podman tag localhost/openshift-admin:1.0.0 localhost/openshift-admin:current" in fake_host["calls"]()
    assert (fake_host["home"] / ".local/bin/openshift-admin").exists()
    # Without --install it only restores, and says how to install.
    assert "assemble-image.sh --install (sudo)" in assemble(directory, env=env).stdout


def test_other_split_archives_have_no_install_and_no_kit(client, tmp_path):  # noqa: F811
    from tests.test_splitting import make_ready_build

    build_id = make_ready_build(client, 10)
    status = split(client, build_id)
    assert "install-host.sh" not in {f["name"] for f in status["files"]}
    directory = download_all(client, build_id, status, tmp_path / "transfer")
    assert "--install" not in assemble(directory, "--help").stdout
    assert assemble(directory, "--install").returncode == 1


# ------------------------------------------------------------ opencode: assemble-image.sh --install

def test_opencode_assemble_install_runs_the_installer_as_root(client, fake_host):  # noqa: F811
    from tests.test_opencode import OpencodeBackend
    from tests.test_opencode import create_and_build as create_opencode

    client.state["build_service"].backend = OpencodeBackend()
    _, build_id = create_opencode(client)
    _small_export(client, build_id)
    status = split(client, build_id)
    assert {"install-host.sh", "README.md", "opencode.json"} <= {f["name"] for f in status["files"]}
    directory = download_all(client, build_id, status, fake_host["tmp"] / "transfer")
    help_text = assemble(directory, "--help").stdout
    assert "--install" in help_text and "--users" in help_text and "--personal" not in help_text
    fake_sudo = fake_host["tmp"] / "fakebin" / "sudo"
    fake_sudo.write_text('#!/bin/bash\n{ printf "sudo [%s] [%s] <installer>" "$1" "$2"; shift 3; '
                         'printf " %s" "$@"; echo; } >> "$FAKE_LOG"\n')
    fake_sudo.chmod(0o755)
    env = {**os.environ, "HOME": str(fake_host["home"]), "FAKE_LOG": str(fake_host["log"]),
           "PATH": f"{fake_host['tmp']}/fakebin:/usr/bin:/bin"}
    result = assemble(directory, "--install", "--users", "alice bob", env=env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert fake_host["calls"]() == [f"sudo [bash] [-c] <installer> install-host.sh --archive "
                                    f"{directory}/opencode-1.0.0.tar --image localhost/opencode:1.0.0 --users alice bob"]
    script = (directory / "assemble-image.sh").read_text()
    assert "/etc/sudoers.d/opencode-container" in script and "openshift-admin" not in script
    # The embedded installer is the real one: run without root, it stops at its own root check.
    fake_sudo.write_text('#!/bin/bash\nexec "$@"\n')
    failed = assemble(directory, "--install", env=env)
    assert failed.returncode == 7 and "run as root" in failed.stderr
    assert "assemble-image.sh --install (sudo)" in assemble(directory, env=env).stdout
