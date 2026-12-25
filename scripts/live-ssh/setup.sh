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
sudo install -d -m700 -o benchpeer -g benchpeer /home/benchpeer/.ssh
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
  -o UsePAM=yes -o AuthenticationMethods=publickey -o PasswordAuthentication=no
ssh livebox 'test "$(id -un)" = benchpeer'
sudo install -m755 scripts/live-ssh/workload.py /usr/local/bin/live-workload
chmod +x scripts/live-ssh/observe.py
