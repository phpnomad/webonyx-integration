#!/usr/bin/env bash
set -euo pipefail

pool=phpnomad-jit
network=phpnomad-jit0
acl=phpnomad-jit-egress
profile=phpnomad-jit
builder=phpnomad-jit-builder
base_alias=phpnomad-jit-base
ubuntu_image=ubuntu:e2c5bbb22cfdbde32bcee481457a443bd51ec8658b94275fed86bdeec756887e
runner_version=2.336.0
runner_sha256=04cf0be1aff4c3ec3554466c39124ca250e3effd8873bb7e8d68535aa9505d5d
php82_image=php@sha256:0e07cf900ec193da2ee3a8b145f8dc01f6c42b7b9e477fdb7c88e523483d93f7
php83_image=php@sha256:177529735599a8244b2c903522f029839dce1c2ac4be122fdc00ada4b45a20e4
composer_image=composer@sha256:4d71c3c2109c61d5415544264b59ad4087e4c5b7244481723664138fd36d5040
script_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
lock_path=/var/lib/phpnomad-jit/controller.lock

fail() {
  printf 'provisioning error: %s\n' "$1" >&2
  exit 1
}

docker pull "$composer_image" >/dev/null
docker run --rm --volume /var/lib:/host-var-lib "$composer_image" \
  sh -ec 'install -d -m 0755 /host-var-lib/phpnomad-jit; touch /host-var-lib/phpnomad-jit/controller.lock; chown "$1:$2" /host-var-lib/phpnomad-jit/controller.lock; chmod 0644 /host-var-lib/phpnomad-jit/controller.lock' \
  sh "$(id -u)" "$(id -g)"
exec 9<>"$lock_path"
flock -n 9 || fail "another controller or provisioner owns $lock_path"
printf 'provisioner %s\n' "$$" >&9

install_host_file() {
  source_file=$1
  target_directory=$2
  target_name=$3
  mode=$4
  docker run --rm \
    --volume "$script_dir:/source:ro" \
    --volume "$target_directory:/target" \
    "$composer_image" \
    sh -ec 'install -m "$1" "/source/$2" "/target/$3"' sh "$mode" "$source_file" "$target_name"
}

if ! lxc storage show "$pool" >/dev/null 2>&1; then
  timeout 30 lxc storage create "$pool" dir || true
  lxc storage show "$pool" >/dev/null
fi
lxc query "/1.0/storage-pools/$pool" | jq -e \
  --arg source "/var/snap/lxd/common/lxd/storage-pools/$pool" \
  '.driver == "dir" and .config == {source: $source}' >/dev/null || fail "storage pool $pool drifted"

if ! lxc network acl show "$acl" >/dev/null 2>&1; then
  timeout 30 lxc network acl create "$acl" || true
  lxc network acl show "$acl" >/dev/null
fi

for destination in \
  0.0.0.0/8 10.0.0.0/8 100.64.0.0/10 127.0.0.0/8 169.254.0.0/16 \
  172.16.0.0/12 192.0.0.0/24 192.0.2.0/24 192.168.0.0/16 \
  198.18.0.0/15 198.51.100.0/24 203.0.113.0/24 224.0.0.0/4 240.0.0.0/4; do
  if ! lxc network acl show "$acl" | grep -F "destination: $destination" >/dev/null; then
    lxc network acl rule add "$acl" egress action=reject state=enabled destination="$destination"
  fi
done
if ! lxc network acl show "$acl" | grep -F 'destination: 0.0.0.0/0' >/dev/null; then
  lxc network acl rule add "$acl" egress action=allow state=enabled destination=0.0.0.0/0
fi
for source in \
  0.0.0.0/8 10.0.0.0/8 100.64.0.0/10 127.0.0.0/8 169.254.0.0/16 \
  172.16.0.0/12 192.0.0.0/24 192.0.2.0/24 192.168.0.0/16 \
  198.18.0.0/15 198.51.100.0/24 203.0.113.0/24 224.0.0.0/4 240.0.0.0/4; do
  if ! lxc network acl show "$acl" | grep -F "source: $source" >/dev/null; then
    lxc network acl rule add "$acl" ingress action=reject state=enabled source="$source"
  fi
done
if ! lxc network acl show "$acl" | grep -F 'source: 0.0.0.0/0' >/dev/null; then
  lxc network acl rule add "$acl" ingress action=allow state=enabled source=0.0.0.0/0
fi
lxc query "/1.0/network-acls/$acl" | jq -e '
  def ranges: ["0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16", "172.16.0.0/12", "192.0.0.0/24", "192.0.2.0/24", "192.168.0.0/16", "198.18.0.0/15", "198.51.100.0/24", "203.0.113.0/24", "224.0.0.0/4", "240.0.0.0/4"];
  (.egress | sort_by(.destination)) ==
    (([ranges[] | {action: "reject", destination: ., state: "enabled"}] +
      [{action: "allow", destination: "0.0.0.0/0", state: "enabled"}]) | sort_by(.destination)) and
  (.ingress | sort_by(.source)) ==
    (([ranges[] | {action: "reject", source: ., state: "enabled"}] +
      [{action: "allow", source: "0.0.0.0/0", state: "enabled"}]) | sort_by(.source))
' >/dev/null || fail "network ACL $acl drifted"

if ! lxc network show "$network" >/dev/null 2>&1; then
  timeout 30 lxc network create "$network" \
    ipv4.address=10.243.0.1/24 \
    ipv4.nat=true \
    ipv6.address=none \
    security.acls="$acl" \
    security.acls.default.ingress.action=reject \
    security.acls.default.egress.action=reject || true
  lxc network show "$network" >/dev/null
fi
lxc query "/1.0/networks/$network" | jq -e --arg acl "$acl" '
  .type == "bridge" and .managed == true and .config == {
    "ipv4.address": "10.243.0.1/24",
    "ipv4.nat": "true",
    "ipv6.address": "none",
    "security.acls": $acl,
    "security.acls.default.egress.action": "reject",
    "security.acls.default.ingress.action": "reject"
  }
' >/dev/null || fail "network $network drifted"

if ! lxc profile show "$profile" >/dev/null 2>&1; then
  timeout 30 lxc profile create "$profile" || true
  lxc profile show "$profile" >/dev/null
fi
lxc profile set "$profile" limits.cpu=2 limits.memory=4GiB
if ! lxc profile device show "$profile" | grep -F 'root:' >/dev/null; then
  lxc profile device add "$profile" root disk path=/ pool="$pool" size=24GiB
fi
if ! lxc profile device show "$profile" | grep -F 'eth0:' >/dev/null; then
  lxc profile device add "$profile" eth0 nic name=eth0 network="$network" \
    security.port_isolation=true security.ipv4_filtering=true security.mac_filtering=true
fi
lxc query "/1.0/profiles/$profile" | jq -e --arg pool "$pool" --arg network "$network" '
  .config == {"limits.cpu": "2", "limits.memory": "4GiB"} and .devices == {
    "eth0": {
      "name": "eth0",
      "network": $network,
      "security.ipv4_filtering": "true",
      "security.mac_filtering": "true",
      "security.port_isolation": "true",
      "type": "nic"
    },
    "root": {"path": "/", "pool": $pool, "size": "24GiB", "type": "disk"}
  }
' >/dev/null || fail "profile $profile drifted or contains a host mount"

install_host_file phpnomad-jit-firewall /usr/local/sbin phpnomad-jit-firewall 0755
install_host_file phpnomad-jit-firewall.service /etc/systemd/system phpnomad-jit-firewall.service 0644
install_host_file docker-phpnomad-jit-firewall.conf /etc/systemd/system/docker.service.d phpnomad-jit-firewall.conf 0644
docker run --rm --privileged --pid host --volume /:/host "$composer_image" \
  chroot /host /usr/bin/nsenter --target 1 --mount --pid -- /usr/bin/systemctl daemon-reload
docker run --rm --privileged --pid host --volume /:/host "$composer_image" \
  chroot /host /usr/bin/nsenter --target 1 --mount --pid -- \
  /usr/bin/systemctl enable --now phpnomad-jit-firewall.service

if lxc image alias list --format json | jq -e --arg alias "$base_alias" \
  'any(.[]; .name == $alias and .type == "virtual-machine")' >/dev/null; then
  fingerprint=$(lxc image alias list --format json | jq -r --arg alias "$base_alias" '.[] | select(.name == $alias) | .target')
  lxc query "/1.0/images/$fingerprint" | jq -e \
    --arg runner "$runner_version" --arg runner_sha "$runner_sha256" \
    --arg composer "$composer_image" --arg php82 "$php82_image" --arg php83 "$php83_image" '
      .type == "virtual-machine" and .public == false and
      .properties["phpnomad.runner-version"] == $runner and
      .properties["phpnomad.runner-sha256"] == $runner_sha and
      .properties["phpnomad.composer-image"] == $composer and
      .properties["phpnomad.php82-image"] == $php82 and
      .properties["phpnomad.php83-image"] == $php83
    ' >/dev/null || fail "base image $base_alias drifted"
  exit 0
fi

lxc init "$ubuntu_image" "$builder" --vm --profile "$profile"
trap 'lxc delete --force "$builder" >/dev/null 2>&1 || true' EXIT
lxc start "$builder"
for _attempt in $(seq 1 60); do
  if lxc exec "$builder" -- true >/dev/null 2>&1; then
    break
  fi
  sleep 2
done
lxc exec "$builder" -- true
lxc exec "$builder" -- cloud-init status --wait
lxc exec "$builder" -- apt-get update
lxc exec "$builder" -- env DEBIAN_FRONTEND=noninteractive apt-get install -y ca-certificates curl docker.io git jq
lxc exec "$builder" -- useradd --create-home --shell /bin/bash runner
lxc exec "$builder" -- usermod -aG docker runner
lxc exec "$builder" -- install -d -o runner -g runner /opt/actions-runner
lxc exec "$builder" -- curl --fail --location --retry 3 \
  --output /tmp/actions-runner.tar.gz \
  "https://github.com/actions/runner/releases/download/v${runner_version}/actions-runner-linux-x64-${runner_version}.tar.gz"
lxc exec "$builder" -- sh -c "printf '%s  %s\n' '$runner_sha256' /tmp/actions-runner.tar.gz | sha256sum --check --strict"
lxc exec "$builder" -- tar --extract --gzip --file /tmp/actions-runner.tar.gz --directory /opt/actions-runner
lxc exec "$builder" -- chown -R runner:runner /opt/actions-runner
lxc exec "$builder" -- rm /tmp/actions-runner.tar.gz
lxc exec "$builder" -- docker pull "$composer_image"
lxc exec "$builder" -- docker pull "$php82_image"
lxc exec "$builder" -- docker pull "$php83_image"
lxc exec "$builder" -- docker image inspect "$composer_image" "$php82_image" "$php83_image" >/dev/null
lxc stop "$builder" --timeout 120
lxc publish "$builder" --alias "$base_alias" --public=false \
  --property "phpnomad.runner-version=$runner_version" \
  --property "phpnomad.runner-sha256=$runner_sha256" \
  --property "phpnomad.composer-image=$composer_image" \
  --property "phpnomad.php82-image=$php82_image" \
  --property "phpnomad.php83-image=$php83_image"
lxc delete "$builder"
trap - EXIT
