"""The openshift-admin command on the host: an always-running container you enter by name.

install-host.sh is one self-contained script: every host file is inside it,
served on the build page, in the air-gap bundle and run by
`assemble-image.sh --install`. Nothing has to be in the image, so it works
with any OpenShift Admin Toolkit image.

By default it sets up one shared container for the host (as root, like the
opencode Shared Terminal): the image lives once in root's storage, no user
needs subuid/subgid ranges, and every member of the openshift-admin group
enters it as themselves with their own home and ~/.kube. `--personal` instead
installs a rootless container for the calling user only.
"""

import shlex
from pathlib import Path

HOST_DIR = Path(__file__).with_name("host")
INSTALLER = "install-host.sh"
COMMAND = "openshift-admin"
CURRENT = "localhost/openshift-admin:current"
#: opencode's ensure-user, which this shares: the same passwd/group upkeep inside a container.
ENSURE_USER = Path(__file__).parent.parent / "opencode" / "assets" / "libexec" / "ensure-user"


def _asset(name: str) -> str:
    return (HOST_DIR / name).read_text(encoding="utf-8").rstrip("\n")


def ensure_user() -> str:
    text = ENSURE_USER.read_text(encoding="utf-8").rstrip("\n")
    return (text.replace("shared opencode container", "shared OpenShift Admin container")
            .replace("host's opencode-enter", "host's openshift-admin-enter")
            .replace("/run/opencode-ensure-user.lock", "/run/openshift-admin-ensure-user.lock")
            .replace(".opencode-new", ".openshift-admin-new")
            .replace(":opencode user:", ":openshift-admin user:"))


def personal_installer(image_ref: str, archive: str = "<archive>.tar") -> str:
    """The rootless, one-user installer (install-host.sh --personal)."""
    return (_asset("personal-install.sh")
            .replace("@COMMAND@", _asset("personal-openshift-admin"))
            .replace("@UNIT@", _asset("personal-openshift-admin.service"))
            .replace("IMAGE=@IMAGE@", f"IMAGE={shlex.quote(image_ref)}")
            .replace("@IMAGE@", image_ref)
            .replace("@ARCHIVE@", archive)) + "\n"


def installer(image_ref: str, archive: str = "<archive>.tar") -> str:
    """install-host.sh for one image, with every host file embedded."""
    text = _asset(INSTALLER)
    for key, value in (("@PERSONAL@", personal_installer(image_ref, archive).rstrip("\n")),
                       ("@COMMAND@", _asset(COMMAND)),
                       ("@ENTER@", _asset("openshift-admin-enter")),
                       ("@CONTAINER@", _asset("openshift-admin-container")),
                       ("@ENSURE_USER@", ensure_user()),
                       ("@UNIT@", _asset("openshift-admin-container.service")),
                       ("@SUDOERS@", _asset("sudoers"))):
        text = text.replace(key, value)
    return (text.replace("IMAGE=@IMAGE@", f"IMAGE={shlex.quote(image_ref)}", 1)
            .replace("@IMAGE@", image_ref)
            .replace("@ARCHIVE@", archive)) + "\n"
