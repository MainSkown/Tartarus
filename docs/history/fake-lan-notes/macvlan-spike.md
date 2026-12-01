# Spike: a distinct MAC per fake host (macvlan on the guest bridge)

2026-12-01. Rig: [macvlan-rig.sh](macvlan-rig.sh), run in a throwaway container with no network
(`docker run --network none --cap-add NET_ADMIN --cap-add NET_RAW --cap-add SYS_ADMIN ... tartarus-cape`):
a bridge stands in for `tt-guest`, two network namespaces are isolated guests (`bridge link set ... isolated on`),
and each fake host is a `macvlan` (mode bridge) on the bridge with a /32 address and its own MAC.

| Question | Answer |
|---|---|
| Can the container create a macvlan on the bridge with the capabilities it has? | Yes, with `NET_ADMIN` alone under the default seccomp and AppArmor profiles. The MAC can be set and the interface comes up. |
| Does a guest learn each host's own MAC? | Yes, **if** `arp_ignore=1` is set on the bridge and on every macvlan. The gateway keeps the bridge's MAC. |
| What happens without `arp_ignore`? | ARP flux: the bridge and **every** macvlan answered the same request for one address (three replies, three MACs). |
| Does TCP to a listener bound to the macvlan's address work? | Yes. |
| Do replies carry the host's MAC? | Not by themselves: they leave through the bridge with the bridge's MAC as source. A rule `from <host> lookup <table>` and a route `<subnet> dev <macvlan> src <host>` in that table fixes it. |
| Does a second isolated guest see the first guest's traffic to the fake hosts? | No: 0 frames mentioning the first guest's or a fake host's MAC or address. |
| Does IPv6 chatter from the macvlans reach guests? | Yes, router solicitations with the macvlans' MACs reached the second guest until `disable_ipv6` was set on them; with it set, nothing in 20 s. |
| Does a host-originated ARP request with the host's own MAC make the guest learn it? | Yes (what the ARP announcer sends). |
| Which interface does Netfilter see for a guest's packet to a fake host? | **The macvlan** (`iifname "mv208"`), not the bridge. Every rule that matches on the bridge's name (`iifname != "tt-guest" return` in the input and forward chains, the notrack and TTL tables) no longer covers that traffic and must also match the host interfaces. |

Not answerable in the rig, to be proven on the real stack: that `/proc/sys` is writable for `net.*` sysctls from the
control service (the entrypoint makes it so, and `SYS_ADMIN` is dropped afterwards), the interplay with the
rooter's iptables rules, and `make verify-isolation` with the new interfaces.

`52:54:00` (QEMU's default) is not an IEEE-registered prefix at all (its locally-administered bit is set), and the
prefixes chosen for the fake hosts were looked up in the IEEE registry (`/usr/share/hwdata/oui.txt`).

## The implementation against a real kernel (same rig)

[macvlan-rig-reconcile.sh](macvlan-rig-reconcile.sh) runs the real `lan_firewall.reconcile` and the real ARP announcer
(the repository mounted into the throwaway container). Results, 2026-12-01: every `ip` and `sysctl` command is accepted by
iproute2; guest A's neighbor table shows the gateway with the bridge's MAC and each host with its own; the announcer's
requests make the guest keep each host's own MAC (`STALE`); a second reconcile changes nothing; a changed MAC recreates
only that interface; adding and dropping hosts adds and drops interfaces and rules; a reply from a host carries the host's
MAC as source; with no sessions every interface and rule of ours is gone and the bridge stays up. The nft rulesets (with
and without sessions) pass `nft -c` in the cape image.

## On the real stack (2026-12-01)

The first `make verify-isolation` found what the rig could not: nothing leaked, but a guest reached none of its own fake
hosts. The container's own egress table (`tartarus_egress`) accepted output only on the bridge, and a fake host now
answers on its `tt-fh*` interface; its replies are untracked (the notrack table), so `established` did not cover them
and the final `reject` ate every SYN-ACK. The rig had no egress table. `egress.py` now accepts `tt-fh*` too.

The sysctls (`arp_ignore`, `disable_ipv6`) are writable from the control service, a guest's `arp -a` shows each host
with its own MAC, and with the fix `make verify-isolation GUESTS="win10-no-def w10"` passes (57 checks), and fails with
`ISOLATION_NEGATIVE_PROOF=1` (22 failed checks).

One expectation of the proof changed. The fake hosts announce themselves to their guest every 20 s, so a guest that
holds a session may hold the ARP entries of its own preset whatever else it does; whether it does depends on when the
last announcement came. The proof no longer judges those entries in the invented, claimed and fake-address scenarios
(their TCP and ping probes still do).
