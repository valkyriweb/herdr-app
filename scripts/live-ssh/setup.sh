#!/usr/bin/env bash
# Disposable GitHub VM only. Neither end of the veth has an external route in the peer namespace.
set -euo pipefail
[[ ${GITHUB_ACTIONS:-} == true && ${RUNNER_ENVIRONMENT:-} == github-hosted ]]
sudo ip netns add benchbox
sudo ip link add benchlink type veth peer name peer0 netns benchbox
sudo ip addr add 192.0.2.1/30 dev benchlink
sudo ip link set benchlink up
ns=(sudo ip netns exec benchbox)
"${ns[@]}" ip link set lo up
"${ns[@]}" ip addr add 192.0.2.2/30 dev peer0
"${ns[@]}" ip link set peer0 up
sudo ethtool -K benchlink tso off gso off gro off
"${ns[@]}" ethtool -K peer0 tso off gso off gro off
sudo tc qdisc replace dev benchlink root netem delay 80ms
"${ns[@]}" tc qdisc replace dev peer0 root netem delay 80ms
ping -c 3 192.0.2.2 | tee results/ping.txt

sudo useradd --create-home --shell /bin/bash benchpeer
sudo install -d /run/sshd
# Do not inherit the runner's runtime directory or rely on a login manager.
# With private XDG paths hc starts directly inside the network namespace.
sudo install -d -m700 -o benchpeer -g benchpeer /home/benchpeer/{.ssh,run,state,config}
mkdir -p ~/.ssh
chmod 700 ~/.ssh
ssh-keygen -q -t ed25519 -N '' -f ~/.ssh/live-bench
ssh-keygen -q -t ed25519 -N '' -f "$RUNNER_TEMP/live-host"
sudo install -m600 -o benchpeer -g benchpeer ~/.ssh/live-bench.pub /home/benchpeer/.ssh/authorized_keys
awk '{print "192.0.2.2", $1, $2}' "$RUNNER_TEMP/live-host.pub" > ~/.ssh/live-known
cat >> ~/.ssh/config <<'EOF'

Host livebox
  HostName 192.0.2.2
  User benchpeer
  IdentityFile ~/.ssh/live-bench
  IdentitiesOnly yes
  UserKnownHostsFile ~/.ssh/live-known
  StrictHostKeyChecking yes
  BatchMode yes
  Compression no
EOF
chmod 600 ~/.ssh/config
"${ns[@]}" /usr/sbin/sshd -f /dev/null -h "$RUNNER_TEMP/live-host" \
  -o ListenAddress=192.0.2.2 -o PidFile=/run/live-sshd.pid -o AllowUsers=benchpeer \
  -o 'SetEnv=XDG_RUNTIME_DIR=/home/benchpeer/run XDG_STATE_HOME=/home/benchpeer/state XDG_CONFIG_HOME=/home/benchpeer/config' \
  -o UsePAM=yes -o AuthenticationMethods=publickey -o PasswordAuthentication=no
ssh livebox 'set -eu
  test "$(id -un)" = benchpeer
  test "$HOME" = /home/benchpeer
  test "$XDG_RUNTIME_DIR" = "$HOME/run"
  test "$XDG_STATE_HOME" = "$HOME/state"
  mkdir -m 700 "$XDG_RUNTIME_DIR/herdr-core" "$XDG_STATE_HOME/herdr-core"
  test -w "$XDG_CONFIG_HOME"'
sudo install -m755 scripts/live-ssh/workload.py /usr/local/bin/live-workload
chmod +x scripts/live-ssh/observe.py
