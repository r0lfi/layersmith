#!/bin/bash
# install-host.sh - the shared OpenShift Admin Toolkit container on this host (run as root).
#
#   sudo bash install-host.sh --archive @ARCHIVE@ --users "alice bob"
#
# Loads the image into root's container storage (no subuid/subgid needed for
# anyone) and sets up one container that is always running, which every member
# of the openshift-admin group enters as themselves by typing openshift-admin:
#
#   /usr/local/bin/openshift-admin, openshift_admin    the command users type
#   /usr/local/libexec/openshift-admin-container/      openshift-admin-enter (via sudo), openshift-admin-container, ensure-user
#   /etc/sudoers.d/openshift-admin-container           members of the group may run openshift-admin-enter, nothing else
#   /etc/openshift-admin-container/container.conf      image, runtime, shared directories, network
#   /etc/openshift-admin-container/env                 optional VAR=value lines for the container (HTTPS_PROXY ...)
#   openshift-admin-container.service                  keeps the container running (enabled, started)
#
# Each user is themselves in the container, with their own home, ~/.kube and
# oc login tokens. For a new version run the same again with the new archive:
# the container is recreated on it, settings and everyone's homes are kept.
#
# Options:
#   --archive FILE     load the image from this archive first
#   --image REF        the image to run (default @IMAGE@)
#   --runtime NAME     podman or docker (default: podman if installed, else docker)
#   --mounts "DIRS"    directories shared with the container at the same path (default /home)
#   --group NAME       who may use openshift-admin (default openshift-admin; created if missing)
#   --users "A B"      add these users to the group
#   --no-start         install, but do not (re)start the container
#   --uninstall        remove what this script installed (settings, the group and the image are kept)
#   --personal         instead: a container for your user only, rootless, no sudo (needs subuid/subgid)
set -euo pipefail

IMAGE=@IMAGE@
ARCHIVE=
RUNTIME=
MOUNTS=
GROUP=openshift-admin
USERS=
START=1
UNINSTALL=0
PERSONAL=0
ARGS=("$@")

die() { echo "install-host.sh: $*" >&2; exit 1; }
usage() { sed -n '2,/^set -euo/{/^set -euo/d;s/^# \{0,1\}//;p}' "$0"; exit "${1:-0}"; }

while (($#)); do
  case $1 in
    --archive) ARCHIVE=${2:?--archive needs a file}; shift 2 ;;
    --image) IMAGE=${2:?--image needs an image reference}; shift 2 ;;
    --runtime) RUNTIME=${2:?}; shift 2 ;;
    --mounts) MOUNTS=${2:?}; shift 2 ;;
    --group) GROUP=${2:?}; shift 2 ;;
    --users) USERS=${2:-}; shift 2 ;;
    --no-start) START=0; shift ;;
    --uninstall) UNINSTALL=1; shift ;;
    --personal) PERSONAL=1; shift ;;
    -h | --help) usage 0 ;;
    *) echo "install-host.sh: unknown option $1" >&2; usage 64 ;;
  esac
done

if ((PERSONAL)); then
  IFS= read -r -d '' PERSONAL_INSTALL <<'LAYERSMITH_PERSONAL_INSTALL' || true
@PERSONAL@
LAYERSMITH_PERSONAL_INSTALL
  personal=()
  for arg in "${ARGS[@]}"; do [[ $arg == --personal ]] || personal+=("$arg"); done
  exec bash -c "$PERSONAL_INSTALL" install-host.sh "${personal[@]}"
fi

[[ $(id -u) == 0 ]] || die "run as root (sudo bash install-host.sh ...); for a container for your user only: --personal"
command -v systemctl >/dev/null || die "systemd is required"
[[ $GROUP =~ ^[A-Za-z_][A-Za-z0-9._-]*$ ]] || die "invalid group name: $GROUP"

CONF_DIR=/etc/openshift-admin-container
CONF=$CONF_DIR/container.conf
LIBEXEC=/usr/local/libexec/openshift-admin-container
UNIT=/etc/systemd/system/openshift-admin-container.service
SUDOERS=/etc/sudoers.d/openshift-admin-container

if ((UNINSTALL)); then
  systemctl disable --now openshift-admin-container.service 2>/dev/null || true
  rm -f "$UNIT" "$SUDOERS" /usr/local/bin/openshift-admin /usr/local/bin/openshift_admin
  rm -rf "$LIBEXEC"
  systemctl daemon-reload
  echo "Removed. Kept: $CONF_DIR, the $GROUP group, the image and everyone's home."
  exit 0
fi

if [[ -z $RUNTIME ]]; then
  if command -v podman >/dev/null; then RUNTIME=podman
  elif command -v docker >/dev/null; then RUNTIME=docker
  else die "neither podman nor docker is installed"
  fi
fi
[[ $RUNTIME == podman || $RUNTIME == docker ]] || die "--runtime must be podman or docker"
RUNTIME_PATH=$(command -v "$RUNTIME") || die "$RUNTIME is not installed"

if [[ -n $ARCHIVE ]]; then
  [[ -r $ARCHIVE ]] || die "cannot read $ARCHIVE"
  if [[ -r $ARCHIVE.sha256 ]]; then
    (cd "$(dirname "$ARCHIVE")" && sha256sum -c "$(basename "$ARCHIVE").sha256") || die "checksum mismatch: $ARCHIVE"
  fi
  echo "--> loading $ARCHIVE"
  "$RUNTIME" load -i "$ARCHIVE" || die "$RUNTIME load failed"
fi
"$RUNTIME" image inspect "$IMAGE" >/dev/null 2>&1 || die "image $IMAGE is not loaded (use --archive FILE)"

install -d -m 0755 "$LIBEXEC" "$CONF_DIR" /usr/local/bin
put() {  # put MODE PATH: write stdin to PATH atomically
  cat >"$2.new" && chmod "$1" "$2.new" && mv -f -- "$2.new" "$2"
}
put 0755 /usr/local/bin/openshift-admin <<'LAYERSMITH_OPENSHIFT_ADMIN'
@COMMAND@
LAYERSMITH_OPENSHIFT_ADMIN
ln -sfn openshift-admin /usr/local/bin/openshift_admin
put 0755 "$LIBEXEC/openshift-admin-enter" <<'LAYERSMITH_OPENSHIFT_ADMIN_ENTER'
@ENTER@
LAYERSMITH_OPENSHIFT_ADMIN_ENTER
put 0755 "$LIBEXEC/openshift-admin-container" <<'LAYERSMITH_OPENSHIFT_ADMIN_CONTAINER'
@CONTAINER@
LAYERSMITH_OPENSHIFT_ADMIN_CONTAINER
put 0644 "$LIBEXEC/ensure-user" <<'LAYERSMITH_OPENSHIFT_ADMIN_ENSURE_USER'
@ENSURE_USER@
LAYERSMITH_OPENSHIFT_ADMIN_ENSURE_USER
put 0644 "$UNIT" <<'LAYERSMITH_OPENSHIFT_ADMIN_UNIT'
@UNIT@
LAYERSMITH_OPENSHIFT_ADMIN_UNIT
echo "--> installed /usr/local/bin/openshift-admin (and openshift_admin), $LIBEXEC and $UNIT"

if [[ -e $CONF ]]; then
  # Keep the administrator's settings; follow the image (and anything given on the command line).
  sed -i "s|^IMAGE=.*|IMAGE=$(printf '%q' "$IMAGE")|" "$CONF"
  [[ -n $MOUNTS ]] && sed -i "s|^MOUNTS=.*|MOUNTS=$(printf '%q' "$MOUNTS")|" "$CONF"
  sed -i "s|^RUNTIME=.*|RUNTIME=$(printf '%q' "$RUNTIME_PATH")|" "$CONF"
  echo "--> updated $CONF (image $IMAGE)"
else
  cat >"$CONF" <<EOF
# Shared OpenShift Admin container. Read by openshift-admin-enter and openshift-admin-container (bash syntax).
# After a change: systemctl restart openshift-admin-container  (open shells end)

# Container runtime and image.
RUNTIME=$(printf '%q' "$RUNTIME_PATH")
IMAGE=$(printf '%q' "$IMAGE")
NAME=openshift-admin

# Directories shared with the container, at the same path. Users must have their
# home inside one of them (space separated).
MOUNTS=$(printf '%q' "${MOUNTS:-/home}")

# host: the container uses the host's network, DNS and routes, so clusters are
# reached exactly as from the host. Any other value is passed to --network.
NETWORK=host

# auto: trust the host's CA bundle (clusters with internal certificates). no: the image's own.
HOST_CA=auto

# Anything else for the runtime, for example limits:
#EXTRA_ARGS=(--memory 8g --pids-limit 4096)
EXTRA_ARGS=()
EOF
  chmod 0644 "$CONF"
  echo "--> wrote $CONF"
fi
if [[ ! -e $CONF_DIR/env ]]; then
  cat >"$CONF_DIR/env" <<'EOF'
# Environment for the shared container, one VAR=value per line (no quotes).
# After a change: systemctl restart openshift-admin-container
#HTTPS_PROXY=http://proxy.example.com:3128
#NO_PROXY=.example.com,10.0.0.0/8
#OPENSHIFT_ADMIN_PROD_PATTERN=prod|prd
EOF
  chmod 0644 "$CONF_DIR/env"
fi

if ! getent group "$GROUP" >/dev/null; then
  groupadd -r "$GROUP"
  echo "--> created group $GROUP"
fi
for user in $USERS; do
  usermod -aG "$GROUP" "$user"
  echo "--> added $user to $GROUP"
done

sudoers=$(mktemp)
trap 'rm -f "$sudoers"' EXIT
sed "s/@GROUP@/$GROUP/g" >"$sudoers" <<'LAYERSMITH_OPENSHIFT_ADMIN_SUDOERS'
@SUDOERS@
LAYERSMITH_OPENSHIFT_ADMIN_SUDOERS
visudo -cf "$sudoers" >/dev/null || die "the sudoers rule did not validate"
install -m 0440 "$sudoers" "$SUDOERS"

systemctl daemon-reload
systemctl enable openshift-admin-container.service >/dev/null
if ((START)); then
  systemctl restart openshift-admin-container.service
  for _ in $(seq 60); do
    [[ $("$RUNTIME" container inspect --format '{{.State.Status}}' openshift-admin 2>/dev/null) == running ]] && break
    sleep 1
  done
  "$LIBEXEC/openshift-admin-container" status
  [[ $("$RUNTIME" container inspect --format '{{.State.Status}}' openshift-admin 2>/dev/null) == running ]] \
    || die "the container did not start; see: journalctl -u openshift-admin-container"
fi

cat <<EOF

Done. Next:
  1. Give people access:  usermod -aG $GROUP <user>   (they log in again afterwards)
  2. As a user:           openshift-admin              (or: openshift-admin oc get nodes)
Proxy or production pattern: $CONF_DIR/env · Status: $LIBEXEC/openshift-admin-container status
EOF
