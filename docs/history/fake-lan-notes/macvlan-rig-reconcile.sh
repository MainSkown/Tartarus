#!/bin/sh
# The real lan_firewall.reconcile against a real kernel: bridge "tt-guest", two isolated guest netns.
set -u
say() { printf '\n== %s\n' "$*"; }
export PYTHONPATH=/cape/bin:/cape
touch_ip() { ip netns exec $1 python3 -c "
import socket
try: socket.create_connection(('$2', 445), 2).close()
except OSError: pass"; }
neigh() { ip netns exec $1 ip -4 neigh show dev v$1 | sed 's/ref.*//;s/probes.*//' | sort; }
reconcile() { python3 - "$@" <<'PY'
import sys
from guest_engine.lan_firewall import LanSession, LanTarget, reconcile
from guest_engine.media import run_command
macs = {"192.168.150.200": "00:14:22:aa:00:01", "192.168.150.201": "00:21:9b:aa:00:02", "192.168.150.202": "00:1b:a9:aa:00:03"}
which = sys.argv[1:]
sessions = []
if which and which[0] != "none":
    targets = tuple(LanTarget(a, (445,), macs[a] if a not in {"192.168.150.200"} or "newmac" not in which else "00:1c:23:aa:00:77") for a in which if a.startswith("192."))
    sessions = [LanSession("task-1", "192.168.150.12", targets)]
reconcile(run_command, sessions, "192.168.150.0/24", "tt-guest")
print("reconcile ok:", [t.address for s in sessions for t in s.targets] or "no sessions")
PY
}

ip link add tt-guest type bridge && ip link set tt-guest up && ip addr add 192.168.150.1/24 dev tt-guest
for pair in a:12 b:13; do
  g=${pair%%:*}; n=${pair##*:}
  ip netns add g$g; ip link add vg$g type veth peer name vh$g; ip link set vg$g netns g$g
  ip link set vh$g master tt-guest && bridge link set dev vh$g isolated on && ip link set vh$g up
  ip netns exec g$g sysctl -qw net.ipv6.conf.all.disable_ipv6=1
  ip netns exec g$g ip link set lo up; ip netns exec g$g ip link set vg$g address 00:14:22:00:00:$n
  ip netns exec g$g ip addr add 192.168.150.$n/24 dev vg$g; ip netns exec g$g ip link set vg$g up
done
say "R1 reconcile for hosts .200 and .201"
reconcile 192.168.150.200 192.168.150.201 2>&1 | tail -3
ip -br link show type macvlan; ip -4 -br addr show | grep tt-fh; ip -4 rule show | grep -E '77[0-9]{2}'; ip route show table 7700; ip route show table 7701
echo "sysctl: bridge arp_ignore=$(sysctl -n net.ipv4.conf.tt-guest.arp_ignore) tt-fh00 arp_ignore=$(sysctl -n net.ipv4.conf.tt-fh00.arp_ignore) disable_ipv6=$(sysctl -n net.ipv6.conf.tt-fh00.disable_ipv6)"

say "R2 guest A: neighbor table after touching .1 .200 .201 (expect gateway=bridge MAC, hosts=own MACs)"
for ip in 192.168.150.1 192.168.150.200 192.168.150.201; do touch_ip ga $ip; done; neigh ga; echo "bridge MAC: $(cat /sys/class/net/tt-guest/address)"

say "R3 the real announcer (lan_arp) from the host MACs after flushing the guest's table"
ip netns exec ga ip neigh flush all dev vga
python3 - <<'PY'
import sys
sys.path[:0] = ["/cape/bin", "/cape"]
import lan_arp
guest_mac = open("/sys/class/net/tt-guest/address").read()  # not used: the pulse reads /proc/net/arp
pulse = lan_arp.ArpPulse(guest_address="192.168.150.12", hosts=[("192.168.150.200", "00:14:22:aa:00:01"), ("192.168.150.201", "00:21:9b:aa:00:02")], bridge="tt-guest")
print("announce() sent:", pulse.announce(), "(0 would mean the guest's MAC is unknown to the kernel)")
pulse.stop()
PY
sleep 1; neigh ga

say "R4 reconcile again with nothing changed: no error, same interfaces"
reconcile 192.168.150.200 192.168.150.201 2>&1 | tail -1; ip -br link show type macvlan | wc -l

say "R5 .200 gets a new MAC: only that interface is recreated"
reconcile 192.168.150.200 192.168.150.201 newmac 2>&1 | tail -1; ip -br link show type macvlan | awk '{print $1, $3}'

say "R6 add .202, drop .200: interfaces follow"
reconcile 192.168.150.201 192.168.150.202 2>&1 | tail -1; ip -br link show type macvlan | awk '{print $1, $3}'; ip -4 rule show | grep -E '77[0-9]{2}' | sed 's/^/   /'

say "R7 TCP to a listener on .201:445 from guest A, with source MAC of the reply"
python3 - <<'PY' &
import socket
s=socket.socket(); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); s.bind(("192.168.150.201", 445)); s.listen(5); s.settimeout(30)
try:
    while True: s.accept()[0].close()
except Exception: pass
PY
sleep 1
ip netns exec ga timeout 5 tcpdump -n -e -l -i vga 'tcp port 445 and src 192.168.150.201' -c 1 2>/dev/null | sed 's/^[0-9:.]* /   reply: /;s/, ethertype.*//' &
sleep 1; touch_ip ga 192.168.150.201; wait %2 2>/dev/null; sleep 1
echo "   hostile guest B asking for .201 (no firewall in this rig, so this only shows the MAC it would learn):"; touch_ip gb 192.168.150.201; neigh gb | grep 201

say "R8 reconcile with no sessions: everything of ours is gone, the bridge is untouched"
reconcile none 2>&1 | tail -1; echo "macvlans left: $(ip -br link show type macvlan | wc -l); our rules left: $(ip -4 rule show | grep -c -E '77[0-9]{2}'); bridge up: $(ip -br link show tt-guest | awk '{print $2}')"
