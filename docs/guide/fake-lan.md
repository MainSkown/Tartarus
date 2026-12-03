# The fake local network

A guest sees only its gateway. Malware that scans the local network, or tries to spread to other
machines, finds nothing there, so the report shows no lateral movement. The fake local network gives
the sample a few machines to find: emulated Windows and Linux hosts with real-looking services on
addresses in the guest's own network. Each attempt on them is logged, and the report shows what the
sample tried.

Read [safety](safety.md) first. The fake hosts are not real, and nothing the sample sends reaches a
real machine, but the sample still runs live malware in a guest.

## When to use it

- The sample scans the network, copies itself to other machines, or uses stolen credentials to log
  in to them (SMB, RDP, WinRM, SSH, LDAP, SQL).
- You want the report to show lateral movement: the Network tab, the Summary, the Sigma alerts and
  the ATT&CK matrix.

Leave it off for a sample that does nothing on the network, or when you want the run to be exactly
the one you ran before. With it off, an analysis is the same as it always was.

## Turn it on

1. Open **Submit** and choose a sample, as in [your first analysis](first-analysis.md).
2. Switch on **SIMULATE LOCAL NETWORK**. It is off by default.
3. Choose one of the presets in **Local network presets**. The preset's hosts are listed under its
   name, so you can see what the sample will find before you run it.
4. Submit as usual.

The switch works with the routes `NONE`, `DROP` and `INETSIM`. With the **INTERNET** route it is
disabled, with the reason written beside it: a simulated local network and the real internet do not
mix, so pick another route to use the fake network. The API refuses the same combination.

If the presets cannot be read, the switch says so and submitting waits. If the fake network is not
ready when you submit, the submission is refused with the reason (see Troubleshooting).

## The presets

A preset is a set of fake hosts. Its file lists each host's name, role, services and accounts.
Addresses are the same in every guest: the preset's offset in the guest subnet, by default
`192.168.150.200` to `.247`.

| Preset | Domain | Hosts |
|---|---|---|
| **Small office** (`small-office`) | `corp.local` | `dc01` (domain controller: SMB, LDAP, RDP, WinRM), `fs01` (file server: SMB, RDP, WinRM), `ws01` and `ws02` (workstations: SMB, RDP), `sql01` (SQL server: SMB, MSSQL, RDP, WinRM), `printer01` (printer: SSH) |
| **Flat home LAN** (`flat-home`) | `home.lan` | `nas` (SMB, SSH), `desktop` (workstation: SMB, RDP), `laptop` (workstation: SMB), `printer` (SSH) |
| **Legacy office** (`legacy-office`) | `legacy.local` | unpatched Windows 7 and Server 2008 R2 hosts: `dc` and `files` (SMB, RDP), `pc01` and `pc02` (SMB, RDP). Their SMB looks open to MS17-010 (see below) |
| **Domain with servers** (`domain-servers`) | `lab.internal` | `dc01` and `dc02` (domain controllers: LDAP, SMB, WinRM, RDP), `app01` (SMB, RDP, WinRM), `sql01` (MSSQL, SMB, RDP), `file01` (SMB, RDP), `web01` (RDP, WinRM), `jump01` (RDP, SSH) |

The names above are the short ones; each host's full name is its name with the domain, for example
`fs01.corp.local`. The files are in `guest/lan-presets/`.

**Accounts.** Every SMB host has a few well-known accounts with weak, well-known passwords. Windows'
file-sharing client signs its traffic with a key made from the password, so a host that accepts any
password breaks the session; a Windows sample gets a working session only with one of these accounts.
The passwords are in the preset files, not in this guide. A sample that logs in with the right password gets a session on the fake host; a sample
with a wrong one is refused, and its password hash is logged.

Ports are the services' usual ones: 445 (SMB), 3389 (RDP), 5985 (WinRM), 22 (SSH), 389 (LDAP) and
1433 (MSSQL), unless a preset says otherwise.

## What the fake hosts do

- **Log every attempt.** Each connection, login attempt, share access, file write and service request
  is written to the analysis's log, with the time, the host, the service and the sample's addresses.
- **Answer just enough.** A host opens the port, accepts a login with its account, and lists its
  shares, so the sample goes on to the next step.
- **Keep files in memory.** A file the sample writes to a fake share is kept for the length of the run,
  up to 16 MiB per file and 64 MiB in all. What is beyond the cap is not kept, and the log says so. The
  file is never written to disk as a file and never run. Its bytes are also in the
  [capture](#the-capture), up to the capture's caps.
- **Fill the guest's neighbor table.** While a session is open, each fake host sends the guest an ARP
  request every 20 seconds. Windows answers it and remembers the host, so `arp -a` in the guest lists the
  preset's hosts as dynamic entries, as on a real LAN, before the sample asks for anyone. A sample that reads
  the table to choose its targets finds them. The requests go to the guest's own MAC address, never to the
  broadcast address, so another guest never sees them. If the control service restarts during a run, the
  requests stop until the next run's session opens.
- **Cap the flood.** A scan that makes thousands of attempts is logged up to a limit, then counted. The
  report says when the log was cut short.

## The capture

Everything the sample and the fake hosts send each other is saved as `capture.pcap`, under **Artifacts** >
**FAKE LAN CAPTURE**, on every route. It is the only packet record on `NONE` and `DROP`.

- **Size.** Up to 256 KiB per connection and 8 MiB per run, first come, first kept: a noisy scan or a large
  file transfer can fill it or be cut.
- **Headers.** The bytes and their order are real; the IP and TCP headers are reconstructed, so there are no
  handshakes, retransmissions or unanswered connects. The report has those.
- **Encryption.** SSH is kept as it went over the wire, encrypted. RDP after its TLS upgrade is kept
  decrypted, without the TLS handshake.
- **Secrets.** It holds whatever the sample sent, including passwords and hashes, and the files it wrote to
  a share. Treat it like the other artifacts: it downloads as a zip with the password `infected`.

## Exploits: MS17-010 (EternalBlue)

Worms such as WannaCry spread over SMBv1. The **Legacy office** hosts speak enough of it to be attacked;
the hosts of the other presets refuse SMBv1.

A legacy host goes through these steps, and each one is an event, a Sigma alert (T1046 for the check and the
probe, T1210 for the exploit) and a line under **ATTACKS SEEN** in the Summary:

| Step | What the sample does | What the host answers |
|---|---|---|
| Vulnerability check | `PeekNamedPipe` on file id 0 | As an unpatched Windows does |
| DoublePulsar probe | Asks whether the backdoor is installed | Not installed |
| Exploit attempt | Sends the EternalBlue message sequence | Never that it worked |

So the attack always stops at the exploit: the fake host is not infected, the payload is never sent to it,
and nothing the sample sends is run. The conversations are in the [capture](#the-capture). A message the
sample starts and never finishes, like the exploit's "grooming" packets, is in it only if the sample closes
the connection.

There is no SMBv1 file sharing: `net use` over SMBv1 does not work against these hosts.

**WannaCry.** Only the worm component spreads, not the encryptor. It stops if its kill-switch domain
resolves and answers. INetSim answers every name, so the guests' DNS refuses the kill-switch names with
NXDOMAIN on every route (see [safety](safety.md#names-the-guests-cannot-resolve)). Any route works for the
worm; `INETSIM` also records a PCAP, and `NONE` and `DROP` do not, so `capture.pcap` is the record of what
a sample sent.

## What the fake hosts never do

- **Never run what the sample sends.** A service that the sample asks to create or start is logged,
  and nothing starts.
- **Never give a shell.** A remote login, over WinRM or RDP, never offers a command line.
- **Never reach a real machine.** The guest cannot reach your network or another guest, with or without
  the fake network (see [safety](safety.md)).

## What appears in the report

- **Network tab.** A hosts list entry marked **FAKE LAN HOST** for each fake host the sample reached,
  and the flows to those hosts. The badge has a filter action, so you can keep only, or hide, the
  traffic to the fake network.
- **Summary, LATERAL MOVEMENT.** Per fake host: the services the sample touched, the number of attempts (a
  connection counts once, however many of CAPE's sources saw it; a login on a port counts for that login, not
  again for its connection), when the first and the last attempt happened, the credentials it tried and the files it wrote. The
  section shows only when the fake network was on. When the sample did nothing on it, the section says so.
- **Events.** Login attempts, share accesses, file writes and service requests appear in the **network**
  lane. Sweeps and fan-outs (one process reaching many hosts) and credential spraying (one user name tried
  on many hosts) appear as events of their own.
- **Sigma alerts and ATT&CK.** Eighteen rules in `rules/sigma/tartarus/` tag these events. A successful login over
  SMB, RDP, WinRM or SSH is the matching Remote Services technique (T1021.001, .002, .004, .006); the fake SSH accepts
  any password, and SMBv1 logins are not recorded. A connection alone is tagged Lateral Movement with no technique.
  The others: access to `ADMIN$` or `C$` (T1021.002), an executable written there (T1570), a service created over SMB
  (T1569.002, T1543.003), the MS17-010 check and DoublePulsar probe (T1046) and the exploit (T1210), credential
  spraying (T1110), sweeps and fan-outs (T1046). Only alerts with a technique show in the ATT&CK matrix.
- **Exported report.** The HTML and PDF reports have a **Lateral movement** section, with the same
  information as the Summary.

The credentials and file names in these sections are what the sample sent, escaped on display, and none
of them is Tartarus's.

## Limits

- **No `wmiexec`.** It needs DCOM on port 135, which the fake hosts do not serve.
- **No `sc.exe` against a fake host.** It needs an authenticated, sealed RPC session, which the fake
  hosts refuse. The attempt is logged; the service is not created.
- **Single-label names do not resolve.** `\\FS01\C$` finds nothing by name; use `\\fs01.corp.local\C$`
  or the IP address. Guests have no DNS suffix, so the sample must use the full name.
- **NetBIOS and LLMNR are not answered.** A name that a sample asks for by broadcast gets no reply.
- **Every host has its own MAC.** Each fake host is a network interface of its own with its own MAC
  address, from the block of a real vendor that suits its role (a printer from a printer maker, a file server
  from a server maker). It never changes for a host, and a preset can set it with `mac`; see
  [adding a preset](../contributing/adding-a-lan-preset.md). The gateway is the exception: its MAC is still
  the bridge's random QEMU one, `52:54:00:…`, which a sample can read in the guest's neighbor table.
- **One TTL.** Every fake host replies with TTL 128, a Windows system's. A sample that fingerprints that
  can tell the hosts from real machines of other kinds.
- **Final report only.** The fake network's events appear when the analysis finishes, not in the live
  feed while it runs.
- **Routes.** The fake network works with `NONE`, `DROP` and `INETSIM`. The `INTERNET` route is refused.

## Troubleshooting

**"The fake local network is not ready: ..."** when you submit. The reason is written after the colon.
The control service answers this at `GET /lan/health`, on the internal control network only; the
submission refusal carries the same reason. If the reason is that the fake-host container "runs in an old
network namespace", the `cape` container was recreated alone. Run `docker compose up -d` from the
repository folder, which recreates the fake-host container in the new namespace.

**"The fake local network could not start: ..."** on the analysis. The analysis did not run, and nothing
was submitted to CAPE, so you lose no run. Fix the reason it gives and submit again.

**"The local network presets could not be loaded"** in the submit dialog. The control service did not
answer. Check that the stack is running (`make up`), then reopen the dialog.

**The Network tab shows no fake hosts** on an analysis you expected to reach them. Check that the
switch was on when you submitted: the Summary's LATERAL MOVEMENT section names the preset only when the
fake network was on. An analysis run without a preset has no fake hosts.

For anything else, see [troubleshooting](troubleshooting.md).
