#!/usr/bin/env bash
# Run one headless game process inside an unpacked Everest root filesystem.
#
# The runtime image is unpacked once into a directory (FINDER_ROOTFS, by
# default sim/rootfs) and entered through an unprivileged user namespace:
# binds for mods/boot/bridge are set up in a private mount namespace, then the
# game runs chrooted with its own /proc, /dev, /tmp and /Mods. Apart from
# creating empty mount point directories, nothing is written to the root
# filesystem, no user save directory or network is exposed.
#
# The command line mirrors the subset of `docker run` used by worker.sh and
# stock.py, so both share one sandbox:
#
#   sandbox.sh [--mount type=bind,src=SRC,dst=DST[,readonly]]... [-e K=V]... -- ARGS...
#
# ARGS are the entry point arguments (the image entry point is always used).
set -euo pipefail
cd "$(dirname "$0")/.."
root="$PWD/sim"
rootfs="${FINDER_ROOTFS:-$root/rootfs}"
[[ -d $rootfs ]] || { echo "sandbox: missing root filesystem $rootfs (set FINDER_ROOTFS)" >&2; exit 2; }
rootfs="$(realpath "$rootfs")"
[[ -x $rootfs/home/ubuntu/celeste/Celeste ]] || { echo "sandbox: $rootfs is not an Everest root filesystem" >&2; exit 2; }

src=(); dst=(); ro=()
envs=()
while (($#)); do
  case $1 in
    --mount)
      spec="$2"; shift 2
      s="" d="" r=0
      IFS=, read -ra fields <<<"$spec"
      for field in "${fields[@]}"; do
        case $field in
          type=bind) ;;
          src=*) s="${field#src=}" ;;
          dst=*) d="${field#dst=}" ;;
          readonly) r=1 ;;
          *) echo "sandbox: unsupported mount option '$field' in '$spec'" >&2; exit 2 ;;
        esac
      done
      [[ -n $s && -n $d ]] || { echo "sandbox: bad mount '$spec'" >&2; exit 2; }
      src+=("$(realpath "$s")"); dst+=("$d"); ro+=("$r")
      ;;
    -e)
      envs+=("$2"); shift 2
      ;;
    --)
      shift; break
      ;;
    *)
      echo "sandbox: unexpected argument '$1'" >&2; exit 2
      ;;
  esac
done

# Every bind target must exist under the root filesystem. Mount points live on
# the rootfs itself only because a bind cannot create its target; /tmp and /dev
# are fresh tmpfs instances inside the sandbox, so the game sees only what is
# listed here.
for i in "${!src[@]}"; do
  case ${dst[$i]} in /tmp/*|/dev/*|/home/ubuntu/celeste/Mods/*) continue ;; esac  # fresh tmpfs, created inside the sandbox
  target="$rootfs${dst[$i]}"
  if [[ -d ${src[$i]} ]]; then
    mkdir -p "$target"
  else
    mkdir -p "$(dirname "$target")"
    touch "$target"
  fi
done
mkdir -p "$rootfs/bridge" "$rootfs/verify"

export F_ROOTFS="$rootfs" F_N="${#src[@]}"
for i in "${!src[@]}"; do
  export "F_SRC_$i=${src[$i]}" "F_DST_$i=${dst[$i]}" "F_RO_$i=${ro[$i]}"
done
for i in "${!envs[@]}"; do export "F_ENV_$i=${envs[$i]}"; done
export F_NENV="${#envs[@]}"

exec unshare --user --map-root-user --mount --pid --fork --kill-child --net --mount-proc="$rootfs/proc" \
  bash -c '
set -euo pipefail
R=$F_ROOTFS

# Private /tmp and /dev, mirroring what a container runtime provides.
mount -t tmpfs tmpfs "$R/tmp"
mkdir -p "$R/tmp/finder/Saves"
mount -t tmpfs tmpfs "$R/dev"
for dev in null zero full random urandom tty; do
  [[ -e /dev/$dev ]] || continue
  touch "$R/dev/$dev"
  mount --bind "/dev/$dev" "$R/dev/$dev"
done
mkdir -p "$R/dev/shm"
mount -t tmpfs tmpfs "$R/dev/shm"

# Mods are a fresh tmpfs too: only the zips mounted below are visible, so a
# worker run and an independent stock replay cannot see each others mods or
# leave placeholder files in the unpacked image.
mkdir -p "$R/home/ubuntu/celeste/Mods"
mount -t tmpfs tmpfs "$R/home/ubuntu/celeste/Mods"
# Everest deletes and recreates log.txt at startup, so that one file lives on
# the rootfs, but the rotated log history and crash logs stay in this run.
mkdir -p "$R/home/ubuntu/celeste/LogHistory" "$R/root/.local"
mount -t tmpfs tmpfs "$R/home/ubuntu/celeste/LogHistory"
mount -t tmpfs tmpfs "$R/root/.local"
ln -sfn /proc/self/fd "$R/dev/fd"
ln -sfn /proc/self/fd/0 "$R/dev/stdin"
ln -sfn /proc/self/fd/1 "$R/dev/stdout"
ln -sfn /proc/self/fd/2 "$R/dev/stderr"

# Bind mounts, in the order given; readonly ones are remounted read-only.
for ((i=0; i<F_N; i++)); do
  s="F_SRC_$i"; d="F_DST_$i"; r="F_RO_$i"
  s=${!s}; d=${!d}; r=${!r}
  # /tmp is a fresh tmpfs here, so its mount points are created again inside
  # the sandbox (the host-side pass only covers the rootfs itself).
  if [[ -d $s ]]; then mkdir -p "$R$d"; else mkdir -p "$(dirname "$R$d")"; touch "$R$d"; fi
  mount --bind "$s" "$R$d"
  if [[ $r == 1 ]]; then mount -o remount,bind,ro "$R$d"; fi
done

# Container environment: the image config plus the caller overrides.
args=(/usr/bin/env -i PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
      HOME=/root LD_LIBRARY_PATH=/home/ubuntu/celeste/lib64-linux)
for ((i=0; i<F_NENV; i++)); do
  v="F_ENV_$i"; args+=("${!v}")
done
args+=(/bin/bash -c "cd /home/ubuntu/celeste && exec ./Celeste \"\$@\"" celeste "$@")
exec chroot "$R" "${args[@]}"
' sandbox "$@"
