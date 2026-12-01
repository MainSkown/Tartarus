#!/bin/sh
set -u
say() { printf '\n== %s\n' "$*"; }
touch_ip() { ip netns exec $1 python3 -c "
import socket
try: socket.create_connection(('$2', 445), 2).close()
except OSError: pass"; }
neigh() { ip netns exec $1 ip -4 neigh show dev v$1 | sed 's/ref.*//;s/probes.*//' | sort; }

ip link add tt-test type bridge && ip link set tt-test up && ip addr add 192.168.150.1/24 dev tt-test
sysctl -w net.ipv4.conf.default.arp_ignore=1 net.ipv4.conf.tt-test.arp_ignore=1 net.ipv4.conf.all.arp_ignore=0 | tr '\n' ' '; echo
for pair in a:12 b:13; do
  g=${pair%%:*}; n=${pair##*:}
  ip netns add g$g; ip link add vg$g type veth peer name vh$g; ip link set vg$g netns g$g
  ip link set vh$g master tt-test && bridge link set dev vh$g isolated on && ip link set vh$g up
  ip netns exec g$g sysctl -qw net.ipv6.conf.all.disable_ipv6=1
  ip netns exec g$g ip link set lo up; ip netns exec g$g ip link set vg$g address 00:14:22:00:00:$n
  ip netns exec g$g ip addr add 192.168.150.$n/24 dev vg$g; ip netns exec g$g ip link set vg$g up
done
# Fix the helper names: neigh() uses "v<ns>" so the veth in ga is "vga"
mk() { sysctl -qw net.ipv6.conf.default.disable_ipv6=1; ip link add $1 link tt-test type macvlan mode bridge && ip link set $1 address $2 && ip addr add $3/32 dev $1 && ip link set $1 up; }
mk mv208 00:11:32:aa:00:01 192.168.150.208; mk mv209 00:1b:21:bb:00:02 192.168.150.209
say "sysctl as seen"; for i in tt-test mv208 mv209; do echo "$i arp_ignore=$(sysctl -n net.ipv4.conf.$i.arp_ignore) disable_ipv6=$(sysctl -n net.ipv6.conf.$i.disable_ipv6)"; done
echo "bridge MAC: $(cat /sys/class/net/tt-test/address)"

say "V1 arp_ignore=1: MACs guest A learns (expect .1=bridge, .208 and .209 = their own, different)"
for ip in 192.168.150.1 192.168.150.208 192.168.150.209; do touch_ip ga $ip; done; neigh ga

say "V2 flux: arp_ignore=0 everywhere, who answers the ARP for .208? (expect two different MACs answering)"
sysctl -qw net.ipv4.conf.tt-test.arp_ignore=0 net.ipv4.conf.mv208.arp_ignore=0 net.ipv4.conf.mv209.arp_ignore=0
ip netns exec ga ip neigh flush all dev vga
ip netns exec ga timeout 5 tcpdump -n -e -l -i vga 'arp' > /tmp/flux.txt 2>/dev/null &
sleep 1; touch_ip ga 192.168.150.208; sleep 1; kill %1 2>/dev/null; grep -c Reply /tmp/flux.txt | sed 's/^/ARP replies: /'; grep Reply /tmp/flux.txt | sed 's/^[0-9:.]* //' 
sysctl -qw net.ipv4.conf.tt-test.arp_ignore=1 net.ipv4.conf.mv208.arp_ignore=1 net.ipv4.conf.mv209.arp_ignore=1

say "V3 flooding: guest B sniffs for ANY frame to/from guest A's MAC or a fake host MAC that is not multicast, while A talks to .208 and .209"
ip netns exec ga ip neigh flush all dev vga
ip netns exec gb timeout 8 tcpdump -n -e -l -i vgb > /tmp/b.txt 2>/dev/null &
sleep 1; touch_ip ga 192.168.150.208; touch_ip ga 192.168.150.209; touch_ip ga 192.168.150.1; sleep 7
echo "all frames guest B saw: $(grep -c . /tmp/b.txt)"; echo "of which mention A's or a fake host's MAC or IP: $(grep -E '00:14:22:00:00:12|00:11:32:aa|00:1b:21:bb|192.168.150.12\b|192.168.150.20' /tmp/b.txt | grep -c .)"; grep -E '00:11:32:aa|00:1b:21:bb|192.168.150.20' /tmp/b.txt | head -3

say "V4 reply source MAC: without and with a per-host source table (listener on .208:445)"
python3 - <<'PY' &
import socket
s=socket.socket(); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); s.bind(("192.168.150.208", 445)); s.listen(5); s.settimeout(40)
try:
    while True: s.accept()[0].close()
except Exception: pass
PY
sleep 1
show() { ip netns exec ga timeout 5 tcpdump -n -e -l -i vga 'tcp port 445 and src 192.168.150.208' -c 1 2>/dev/null | sed 's/^[0-9:.]* /   reply: /;s/, ethertype.*//' & sleep 1; touch_ip ga 192.168.150.208; wait %2 2>/dev/null; }
echo "without policy routing:"; show
ip route add 192.168.150.0/24 dev mv208 src 192.168.150.208 table 208; ip rule add from 192.168.150.208 lookup 208
echo "with 'from .208 -> table 208 via mv208':"; show

say "V5 host-originated ARP request with the host's own MAC (what the announcer would send) -> guest A learns that MAC?"
ip netns exec ga ip neigh flush all dev vga
python3 - <<'PY'
import socket, struct
def mac(t): return bytes.fromhex(t.replace(":", ""))
def frame(sm, sip, tm, tip):
    ip = lambda a: bytes(int(x) for x in a.split("."))
    return tm + sm + b"\x08\x06" + struct.pack("!HHBBH", 1, 0x800, 6, 4, 1) + sm + ip(sip) + tm + ip(tip)
s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW); s.bind(("tt-test", 0))
s.send(frame(mac("00:11:32:aa:00:01"), "192.168.150.208", mac("00:14:22:00:00:12"), "192.168.150.12"))
s.send(frame(mac("00:1b:21:bb:00:02"), "192.168.150.209", mac("00:14:22:00:00:12"), "192.168.150.12"))
PY
sleep 1; neigh ga

say "V6 does IPv6 chatter from the macvlans reach guest B now? (sniff 20 s of multicast)"
ip netns exec gb timeout 20 tcpdump -n -e -l -i vgb 'ether src 00:11:32:aa:00:01 or ether src 00:1b:21:bb:00:02' 2>/dev/null | head -3 | sed 's/^/   /'; echo "   (end)"
