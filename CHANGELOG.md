# Changelog

All notable changes to Tartarus are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[Semantic Versioning](https://semver.org/spec/v2.0.0.html). The working record of how each
milestone was built is in [docs/history](docs/history/README.md).

## [Unreleased]

### Added

- A simulated local network for an analysis, off by default. The Submit dialog's **SIMULATE LOCAL NETWORK** switch
  picks a preset (small office, flat home LAN or domain with servers): fake hosts on the guest's own network that
  answer SMB, RDP, WinRM, SSH, LDAP and MSSQL. Every connection, login attempt, share access, file write and service
  request is logged, and nothing the sample sends is run. The guest reaches only the chosen preset's hosts and ports,
  and the switch is refused with the `internet` route. Presets are JSON files in `guest/lan-presets/`; see
  [adding a preset](docs/contributing/adding-a-lan-preset.md).
- Lateral movement in the results: a **FAKE LAN HOST** badge and filter in the Network tab, a Lateral movement section
  in the Summary and in the HTML and PDF reports, `summary.lan` in the analysis summary, derived sweep, fan-out and
  credential-spray events, and Sigma rules tagged to ATT&CK (T1021 for successful remote logins and admin shares,
  T1570, T1569.002, T1543.003, T1110 and T1046); a connection alone carries the Lateral Movement tactic and no technique.
- A **Legacy office** preset whose hosts look open to MS17-010: they speak enough SMBv1 to be checked and attacked,
  never report that the exploit worked, and run nothing. The vulnerability check, the DoublePulsar probe and the
  exploit attempt are events with three Sigma rules (T1046 for the check and the probe, T1210 for the exploit), a line
  in the Lateral movement section and the exported report.
- Each fake host has its own MAC address: a network interface of its own on the guest bridge, from the block of a real
  vendor that suits its role, instead of the bridge's MAC for all. A preset host may set `mac`. The guest firewall's
  input and forward chains and its notrack and TTL tables cover the hosts' interfaces (`tt-fh*`), and nothing that
  arrives on one is forwarded, and the container's own egress table lets the hosts' replies out on them. The gateway
  still has the bridge's QEMU MAC. `make verify-isolation` no longer judges the ARP entries of a guest's own preset in
  its invented-address, claimed-address and fake-address checks: the announcements may or may not have arrived.
- The fake hosts fill the guest's neighbor table: while a session is open each one sends the guest an ARP request every
  20 seconds, so `arp -a` lists them as a real LAN's would. Before, the table held only the gateway until the sample
  contacted a host, and a sample that reads it to pick targets found none.
- Guests show an internet connection instead of "No Internet": INetSim answers Windows' connectivity probes
  (`/connecttest.txt`, `/ncsi.txt` and `dns.msftncsi.com`) as Microsoft's servers do. A guest still reaches only the gateway.
- Kill-switch domains return NXDOMAIN: the guests' DNS is now a `dnsmasq` in front of INetSim that refuses the names in
  `guest/dns/blocked-names.txt` (WannaCry's two, to start) on every route. Before, INetSim resolved them and a worm that
  stops when they resolve never ran its payload. INetSim's own DNS moved to port 5353, which guests cannot reach.
- A raw capture of every conversation with the fake hosts, on every route, as a download under Artifacts. The
  fake LAN's shared tmpfs grows from 64 MiB to 128 MiB to hold it.
- `GET /api/lan-presets` lists the presets, and `POST /api/analyses` takes `lan_preset` in its options.
- Known limits of the fake local network: no `wmiexec` and no `sc.exe` against the fake hosts; single-label names do
  not resolve; NetBIOS and LLMNR are not answered; the fake hosts share one MAC address and answer with TTL 128; the
  events are read at the final ingest only, so they are not in the live feed. `make verify-isolation` does not yet
  prove the isolation of the fake network on a real guest.

- Submission of a password-protected zip from the Submit dialog: the archive password (prefilled with
  `infected`), a pick of the file to run from the zip's list, and the zip unpacked inside the guest
  only. `POST /api/analyses/archive-members` lists a zip's files without extracting them, and
  `POST /api/analyses` takes `archive_password` and `archive_entry`.
- A pinned 7-Zip console build in the `cape` image, so CAPE's `zip` package can open AES-encrypted
  zips in the guest. Before this, every AES zip failed in the guest; ZipCrypto zips already worked.
- The analysis header and the exported report show, for a zip, the archive and the file that ran with
  their SHA256s. The file's hash comes from Sysmon's process-creation event, which now carries
  `process.hash.sha256` (queryable in the event search); it is "not recorded" for an entry that runs
  through another program, such as a DLL or a script.

### Fixed

- The Network tab, the IOCs and the timeline no longer fill with what Windows sends by itself (updates, telemetry,
  Defender, OneDrive). Two 5-minute runs of an idle Windows 10 and 11 give a baseline, and a captured connection is left
  out when Sysmon shows that a Windows program outside the sample's process tree made it to a Windows address. The
  Summary's hidden-events count includes them. Re-ingest an older analysis to apply it.
- The timeline of an interactive run no longer starts days before the run. The guest resumes on its snapshot's clock, and
  what Explorer logged in the two seconds before the time was set stretched a 3-minute run to 320 hours. Re-ingest an
  older analysis to correct it.
- An interactive run no longer shows a Notepad nobody opened. CAPE starts a hidden one as a decoy, and it was reported as
  the sample's because an interactive run monitors Explorer, its faked parent. Interactive runs now go without the decoy.
- A service the sample installs is now part of the analysis. Its processes and connections were dropped as Windows
  background, so a worm that spreads from its service was missing from the process tree and its fake-LAN events named
  no process. The analysis also no longer ends early while only that service is running: once the sample starts a
  service, the run lasts to its timeout.
- The process tree no longer lists processes the sample did not start. Windows' shell, its updaters and similar
  processes that only opened a handle on a sample process (the Sysmon events stay) were shown as part of the sample.
- The live view now shows the processes capemon does not monitor, such as what a service the sample installed starts.
  They used to appear only after the run, because Sysmon was exported once at the end; the host now follows Sysmon's
  process creations and terminations (not its other events) while the run lasts.
- The process tree no longer shows a process as having no parent when Sysmon stamped its first image load or
  registry write before its creation.
- Defender's verdict no longer says "clean" when Defender removed the file run out of a zip submission.
- The safety guide no longer says every route records a PCAP: `NONE` and `DROP` record none.

- A Windows 10 guest no longer ends its build or clone with an open `WinStore.App` window in the clean
  snapshot. The snapshot step now lets the guest idle first and runs the quiet pass after it, and the
  quiet pass looks again after each round and closes what opened in the meantime. Five clones of the
  same Windows 10 guest all reached `ready` with a clean self-test.

### Security

- The fake local network's container, `lan-sim`, shares the `cape` network namespace with no capability beyond binding a
  low port, a read-only root filesystem, no secret and no connection of its own on any route. The
  [accepted risks](docs/security.md#accepted-risks) list what a compromised daemon could still do.
- The content security policy no longer allows inline `<style>` elements: `style-src` is `'self'` and only
  `style` attributes stay allowed (`style-src-attr`). The one inline element the app made, Cytoscape's
  container rule in the process graph, is now a stylesheet of its own. A browser test records policy
  violations on every route and every analysis tab.

The fixes from the [2026-11-12 hardening review](docs/history/security-audit-2026-11-12.md):

- The `cape` container is no longer privileged. It runs with a fixed capability and device list, so no
  host device but KVM's and the tun and vhost nodes exists in it. No program in it holds `SYS_ADMIN`
  (the entrypoint drops it before starting any), `MKNOD` or `SYS_PTRACE`, and the ISO scan reads Windows
  media without mounting it. The bridge port flag
  that keeps guests apart is set by the qemu hook; existing guests are migrated when `cape` starts.
- The `cape` user, which parses what a sample sends back, may only read from libvirt. A root broker
  reverts a registered guest to its recorded snapshot, powers it off and dumps its memory for CAPE.
- Programs in the `cape` container may open only the connections they need: the `cape` user reaches the
  CAPE database and nothing else, and cannot ask Docker's resolver for a name.
- The guest firewall owns its default-deny: only a running guest's own address is forwarded, the gateway
  accepts only the ports that listen on it, and the bridge carries nothing between guest ports.
- `GUEST_BLOCKED_ADDRESSES` in `.env` blocks extra addresses for guests, such as the host's public one.
- A clone takes its firmware from a pristine copy kept with the source's clean snapshot, not from the
  source's live file.
- The QEMU version and its tarball hash are pinned by Tartarus, and `make check-qemu-age` flags an aged
  or outdated pin.
- QEMU moves from 9.2.4, whose series has ended, to 11.1.3. libvirt 12.9.0 is built from a pinned source
  tarball in place of Ubuntu's 10.0, which cannot revert a snapshot or save memory on QEMU 11; the age
  check covers its pin too. Existing guests keep their snapshots: one taken on QEMU 9.2.4 restores on the
  new pair.
- Every group a program in the `cape` image runs with has a reserved gid, so none matches a host device group.
- The guest account password is no longer part of `GET /api/guests` or `GET /api/guests/{name}`. The guest
  card fetches it from `GET /api/guests/{name}/password` when you press reveal or copy, and forgets it when
  you hide it. An adopted guest's giveaway note no longer quotes it either.
- CAPE moves to commit `a85b36f` (138 commits on), which takes the advisories in its Python packages from
  389 to 18. The `cape` container migrates an existing CAPE database to the new schema when it starts;
  the migration has no way back, so keep a dump if you may return to an older image.

### Changed

- CAPE's callback to the backend is off; the backend learns that a task finished from its 2-second
  status poll. `scripts/verify-guest.sh` no longer checks the callback.
- CAPE's VirusTotal and whois lookups are off. CAPE's defaults had them on, sending sample hashes and
  URLs to third parties.
- After updating, rebuild and recreate the `cape` container (`make up`): the service has new network
  aliases, capabilities and devices.

## [1.0.0] - 2026-10-26

First release: a local malware-analysis workbench for one analyst on a Linux host with KVM and
Docker. CAPEv2 detonates a file in a Windows guest; Tartarus shows the run live, keeps every
analysis in its own index and reports on it.

### Added

- Licence credit for what Tartarus shows from other projects: a Sigma rule's author on the detection
  (Detections detail, HTML and PDF reports), and MITRE's ATT&CK copyright notice on the About card
  and in the report footer.
- Submission of a file from the Submit dialog, a queue of analyses, and a cancel for a queued or
  running analysis (M1a, M7).
- Analysis pages for a finished run: an overview with score, highest severity and ATT&CK ids; a
  process tree and graph; network, artifacts, registry and file views; and a detections view with
  ATT&CK ids (M1b).
- Live view of a running analysis over a WebSocket: process and event stream, live detections,
  and an interactive guest desktop through Guacamole (M2).
- `+60s` on an interactive run to extend the analyst's deadline by a minute, up to CAPE's
  1200-second limit, and an END RUN button (M7).
- A KQL-like query bar over the events, with field aliases, validation errors with suggestions,
  autocomplete, quick-filter chips and a filter-on and filter-out action; an Events table with
  facets; and a Timeline tab (M3).
- Sigma rules evaluated live in the event stream and again at final ingest, with a shipped
  ruleset, a Rules page and per-rule enable and disable (M4).
- Tags with a `name:value` form (for example `tlp:amber`) and plain-text notes on a process, an
  event or the analysis itself (M5).
- Exports: STIX 2.1, MISP and CSV indicators of compromise, and an HTML and a PDF report, both
  produced as background jobs (M5).
- A guest wizard: build a Windows guest unattended from a user-supplied ISO, clone a ready guest
  with its own name and password, run its self-test, and delete it. Up to five guests; a failed
  guest does not count towards that limit (M6, M7).
- Build steps that can be resumed, retried or restarted from the build page, and a cancel for a
  build in progress (M6, M7).
- Sysmon events, with a tighter Sysmon configuration in the guest (M8).
- Defender's verdict for an analysis on a Defender-on guest: what Defender logged and whether it
  removed the sample or a process (M8).
- A memory option on the Submit dialog: a full memory dump of the guest, analysed offline with
  Volatility3 into memory findings. The dump is deleted after the analysis unless kept (M8).
- Import of a PCAP capture and of a memory image as analyses with no guest run (M9).
- A Search page across the events of every analysis, and an IOC pivot from an indicator to every
  analysis that saw it (M9).
- Parallel analyses: two analyses on two ready guests run at the same time. Builds, clones,
  deletes and registration still wait for every analysis to finish (M9).
- Interface text in an English catalogue, checked by lint so a new string cannot be left out of it
  (M7b).
- Proofs on real guests: a Windows 10 22H2 guest and an English-language Windows ISO were built,
  cloned, resumed, restarted and paused, and a manual Defender pause was walked through (M10).
- A CI pipeline on GitHub Actions: lint, types, the unit suites of the backend, the CAPE container
  and the frontend, the integration suite, and a compose smoke test. The real-guest checks stay
  manual, because hosted runners have no nested KVM (M11).
- Contributor and user documentation under `docs/` (M11).

### Changed

- Failed guests no longer count towards the five-guest cap, and a failed guest never blocks a new
  build (M6 decision, M7).
- The CAPE container's `finish-run` program was removed (M7).
- A resumed guest build waits for an earlier apply and reboot to finish instead of applying on top
  of it (M7).
- Every base image is pinned to a digest, and nginx to a concrete version (M11).
- ETW was dropped from v1 (M8). Sysmon and Defender are the event sources built instead.

### Security

These are the findings of the v1 review, each fixed and tested before the release. The accepted
risks that remain, and why they stay, are in [docs/security.md](docs/security.md).

- **Guest network:** a Tartarus-owned nftables ruleset sits ahead of CAPE's rules. A guest reaches
  only its gateway; internal and private networks are rejected on every route, a spoofed address is
  dropped at the bridge port, and guests cannot reach each other. `make verify-isolation` proves
  each rule from inside two real guests.
- **Host and Origin checks:** the backend and nginx refuse a foreign `Host` (421) and a foreign
  `Origin` on writes and WebSockets (403). Every response carries `nosniff`, frame and referrer
  headers, and nginx sends a Content-Security-Policy.
- **Secrets:** `make init-env` generates a mode-600 `.env` with random secrets; compose refuses to
  start without them, and preflight rejects placeholders and short tokens. Each CAPE program starts
  with only the secrets it reads.
- **CAPE container:** the `cape` user is out of the host's disk group, `tcpdump` runs on a file
  capability instead of `sudo`, the CAPE tree is root-owned, and CAPE's web UI answers only `/apiv2`
  with `DEBUG` off.
- **Hostile data:** report, PCAP and JSON input is size- and depth-bounded; out-of-range live BSON
  values are corrupt records rather than crashes; uploads are refused by `Content-Length` before the
  body is read; guest names are validated before they reach the control service; the event-log
  export from a guest is size- and time-bounded and refuses redirects.
- **Pinned images:** base images are pinned by digest, and a test fails on an unpinned `FROM`,
  `COPY --from` or compose image. Dependabot watches uv, npm, docker and actions.
- Dependencies: pillow, certifi and pypdf were moved to fixed versions for their audited advisories.

### Known issues

- **Windows 10 end-to-end limits:** `make e2e` fails two checks on a Windows 10 guest: the process
  panel selects the first process rather than the expected one, and the Sigma alert check expects its
  match on a capemon event where the Windows 10 run produces it from Sysmon (follow-up L2).
- The self-test failed once, on one of three Windows 10 clones, because an open `WinStore.App`
  window was still up after `quiet-desktop`. A settle-and-recheck is planned (follow-up L1).
- `GET /api/guests` returns the guest account's password, shown with reveal and copy on the guest
  card. A reveal endpoint is planned (follow-up L3).
- The Content-Security-Policy keeps `style-src 'unsafe-inline'`, because Quasar uses inline style
  attributes. Narrowing it is planned (follow-up L4).
- The M11 follow-ups are in [docs/history/m11-followups.md](docs/history/m11-followups.md).
