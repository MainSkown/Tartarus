# Tunnel routes and TLS interception

## Summary
Today a sample can only reach a simulated internet (INetSim) or, on the `internet` route, the analyst's own connection. This feature adds routes that send the guest's traffic through Tor, a user-supplied VPN, or an upstream SOCKS5/HTTP proxy, so a sample can reach its real C2 without exposing the analyst's address. It also adds a TLS-intercepting proxy on the gateway that decrypts what the sample sends and receives, so encrypted C2 traffic is readable in the report. Everything the guest sends is captured before it enters the tunnel, and the host and the analyst's network stay unreachable.

## Goals
- Let a sample talk to the real internet through Tor, a VPN or a proxy, with the analyst's own IP never seen by the C2.
- Show decrypted HTTP(S) requests and responses and TLS metadata in the report.
- Keep the guarantee that nothing from the guest reaches the host, the analyst's LAN, or another guest, on any route.
- Once this feature is complete, the direct `internet` route is deprecated as insecure: it shows the analyst's own address to the C2. Tunnel routes are the supported way to reach the real internet. `internet` is removed from the submit dialog and can only be turned on in Settings, after the user states that they understand the risk.

## Non-goals
- Tunnels the sample builds itself (its own embedded Tor, VPN or tunnelling protocol): these stay encrypted and appear as flows only.
- Decrypting non-TLS custom crypto at the gateway (capemon's API-level plaintext is the fallback).
- Several named VPN profiles chosen per analysis (one VPN configuration for now).
- Other tunnel kinds (Tailscale, I2P, chained tunnels).
- Making a tunnel route the default route.
- The fake local network, which is a separate spec ([fake-lan.md](fake-lan.md)); the two combine but do not depend on each other.

## Changes

### UI / frontend
- [ ] Route picker (`frontend/src/services/routes.ts` `BUILT_ROUTES`, `SubmitDialog.vue`): add Tor, VPN and Proxy. Routes that are not configured or not up are disabled with the reason.
- [ ] Route picker (`SubmitDialog.vue`): the `internet` route is removed from the dialog. It is not shown, not disabled and not mentioned there while the Settings switch below is off.
- [ ] Settings: an "Insecure routes" card with an "Allow direct internet route" switch, off by default. Turning it on opens a dialog that explains the risk (the C2 sees the analyst's own IP, and the sample's traffic leaves through the analyst's own connection) and requires the user to type "I understand the risk" before the switch can be turned on. The phrase is a message key, so the user types it in the current UI language, and the dialog shows the exact phrase to type. Turning it off needs no confirmation, but it clears the acknowledgement: turning it on again asks for the phrase again.
- [ ] Route picker (`SubmitDialog.vue`): once the switch is on, `internet` appears in the dialog with an "unsecure" label (message key) and a warning line at submit.
- [ ] Choosing a tunnel route shows a one-time confirmation line in the dialog: the sample will reach the real internet through the chosen tunnel.
- [ ] Submit dialog: a "Decrypt TLS" checkbox. On by default for `internet`, Tor, VPN and Proxy; unavailable (and hidden or disabled with a reason) for `inetsim`, `none` and `drop`.
- [ ] Settings: a "Tunnels" card with three parts.
  - Tor: on/off and status.
  - VPN: upload an OpenVPN or WireGuard file, name and status; the file contents are never shown again.
  - Proxy: type (SOCKS5 or HTTP), host, port, optional user and password; the password is never shown again.
- [ ] Network tab, HTTP sub-tab: full request and response viewer for decrypted traffic (headers, body as text or hex, size-capped), with the shared filter-on / filter-out action and the query bar.
- [ ] Network tab, TLS sub-tab (empty today): SNI, version, cipher, JA3/JA3S, certificate chain, and whether interception worked or was bypassed.
- [ ] Network tab, Flows: a marker "decrypted" or "not decrypted (reason)" per flow.
- [ ] Artifacts: files the sample downloads over intercepted connections appear as artifacts with their hashes.
- [ ] Report: a button to download the decrypted capture (HAR and the raw flow file), password-zipped like the other artifact downloads.
- [ ] All new strings through message keys.

### Backend / API
- [ ] `backend/app/schemas/settings.py`: `tor`, `vpn` and `socks5` (and the proxy type) become routes that can be built and chosen; settings validation extended.
- [ ] `AnalysisOptions`: add `decrypt_tls: bool | None`; the default is derived from the route; refused with `inetsim`, `none` and `drop`.
- [ ] Submit refuses a tunnel route that is not configured or whose tunnel is not up, with a precise message.
- [ ] The setting "allow direct internet route" is stored with the time and the locale of the acknowledgement. The phrase is checked in the frontend against the localised message; the API requires an explicit `acknowledged: true` on every enable and refuses the request without it. Disabling clears the stored acknowledgement, so it is never carried over to a later enable. Submit refuses the `internet` route while it is off, with a message that points to Settings, so the API cannot be used to skip the wall. The routes endpoint leaves `internet` out while it is off.
- [ ] Enabling and disabling the setting is written to the audit log.
- [ ] Tunnel settings endpoints: secrets (VPN file, proxy password) are write-only, stored encrypted at rest, and never returned by the API or written to logs.
- [ ] One encryption key for all stored secrets (the CA private key, the VPN file, the proxy password): a new `TARTARUS_SECRET_KEY` in `.env`, written by `make init-env` next to the existing passwords. The backend refuses to start tunnel features without it.
- [ ] New ingest source implementing the `Normalizer` protocol for the proxy's flow log: `http-request` events with request and response (bodies stored by reference, size-capped), `tls` events, and a decrypted/not-decrypted attribute on flows. Shared helpers reused, not copied.
- [ ] Field catalog (the single field-definition table) gets the new fields, so the query bar, autocomplete and Sigma pipeline see them.
- [ ] `backend/app/views/network.py`: HTTP and TLS views read the new events and drop the "not yet sourced" note for TLS when the source is present.
- [ ] Artifact creation from intercepted response bodies; HAR export endpoint.

### Guest network / infrastructure
- [ ] `cape/Dockerfile`: add Tor, OpenVPN, WireGuard tools and the intercepting proxy, run by `cape/supervisord.conf`. Update `THIRD_PARTY.md` and `docs/licenses.md`.
- [ ] `cape/templates/cape-conf.d/routing.conf` and the rooter: define the Tor, VPN and SOCKS5 routes for CAPE's per-task routing.
- [ ] Gateway interception: guest TCP traffic is redirected to the proxy's transparent port; the proxy detects TLS by the ClientHello on any port, intercepts it, and passes other traffic through logged. Failed interception (pinning, client certificates) is passed through untouched and flagged.
- [ ] The proxy's upstream connections must leave through the same route as the analysis (the tunnel or the chosen route), never through the container's own default route. Fail closed otherwise.
- [ ] One interception CA per installation: generated on first use by the backend and stored in the Tartarus database (Postgres), the private key encrypted. The backend hands it to the cape container when the stack starts over the internal control channel; the cape container keeps it in memory or on a tmpfs, not on a persistent volume. The key never reaches a guest, a report, an API response or a log.
- [ ] Guest image: a build step in the guest profile installs the CA's public certificate into the Windows trust store; the guest selftest checks that it is trusted. Existing guests must be rebuilt once.
- [ ] Firewall (`cape/guest_engine/firewall.py`): redirect rules for interception; `RESERVED_NETWORKS` and the gateway-only input rule stay on every route, including through a tunnel.
- [ ] `scripts/regenerate-ca.sh` and `make regenerate-ca`: generate a new interception CA, store it (encrypted) in the database, restart the interception, and put the new certificate into every registered guest (see Behavior details). It asks for confirmation, prints which guests it will touch and how long that takes, and refuses to run while an analysis is running.
- [ ] A leak test, extending `make verify-isolation` or next to it: with the tunnel down, no packet from the guest leaves through the host's own connection; with it up, only tunnel traffic leaves.

### Other
- [ ] Docs: `docs/guide/safety.md` (route table with `internet` marked deprecated, unsecure and off by default, new accepted risks), `docs/security.md` (CA key, tunnel clients, new audit files), `SECURITY.md`, `docs/specs/cape-integration.md`, `docs/guide/building-a-guest.md` and `docs/specs/guest-profiles.md` (CA step), `docs/features/tartarus-v1.md` (tunnel routes are no longer a non-goal).
- [ ] `docs/guide/backup-and-disk.md`: a `pg-data` backup now contains the encrypted CA key and tunnel secrets, so the `.env` copy is needed to restore them; losing it means regenerating the CA and rebuilding the guests.
- [ ] `CHANGELOG.md` entry.

## Behavior details
- The default route stays `inetsim`. Tunnel routes are chosen per analysis.
- The `internet` route is deprecated as unsecure from the moment this feature is complete. It is off by default, absent from the submit dialog, and only available after the user turns it on in Settings and confirms they understand the risk. Existing analyses that used it are unchanged.
- Interception is a per-analysis choice; with it off, TLS passes through untouched and the report shows the sample's real TLS fingerprint.
- Traffic is captured on the guest network before it enters the tunnel, so the pcap and flows show the sample's own destination addresses, not the tunnel's.
- DNS goes through the same route (for Tor, through its DNS port; for a VPN, through the VPN).
- A tunnel route can be combined with the fake local network ([fake-lan.md](fake-lan.md)): LAN traffic goes to the fake hosts, everything else through the tunnel.
- Regenerating the CA is a script (`make regenerate-ca`), not a Settings button. Until a guest has the new certificate it cannot intercept, and submit refuses "Decrypt TLS" for it with a message. Analyses already stored keep their decrypted data.
- The interception CA is shared by all analyses on an installation. Its public certificate goes into the guest image; its private key goes only from the database to the cape container.

## Edge cases
- Tunnel route chosen but not configured or not up → submit refused with the reason.
- Tunnel drops mid-analysis → guest traffic is dropped (never rerouted through the host), the analysis continues, and the report records when the tunnel was lost.
- Pinned certificate or client-certificate connection → passed through undecrypted, flagged "not decrypted (reason)".
- Sample uses its own Tor or VPN → flows only, marked not decrypted.
- Sample uses QUIC/HTTP3 over UDP → see Open questions.
- Very large response bodies → stored up to the cap; the viewer says the body was truncated and the real size.
- Multiple analyses at once on different routes → each analysis's traffic follows its own route (see Open questions on how).
- `make regenerate-ca` interrupted halfway → guests that already have the new certificate intercept, the others are refused for "Decrypt TLS"; running the script again finishes the rest.
- Guest image built before the CA step existed → interception is refused for that guest, with a message that it must be rebuilt.
- Intercepting proxy crashes mid-analysis → traffic that would have been intercepted is dropped, not passed through undecrypted.

## Acceptance criteria
- With route Tor, the exit IP that a test server sees from the guest is a Tor exit, not the analyst's address.
- With route VPN, the guest reaches the internet through the VPN and no traffic leaves through the host connection; taking the VPN down stops all guest traffic.
- A sample making an HTTPS request to a test server shows in the HTTP sub-tab with the decrypted request and response, and in the TLS sub-tab with SNI, JA3 and the certificate chain.
- A TLS connection on port 4443 is intercepted the same way.
- A pinned connection is shown as not decrypted, with a reason.
- A file the sample downloads over an intercepted connection appears as an artifact with its SHA256.
- The decrypted capture downloads as a password-zipped HAR.
- With "Decrypt TLS" off, the same traffic is not intercepted and the server sees the sample's own TLS handshake.
- `make verify-isolation` and the leak test pass on every route; the guest never reaches the host, the analyst's LAN or another guest, through a tunnel or not.
- With the Settings switch off, the submit dialog has no `internet` route and the API refuses it.
- The switch cannot be turned on without typing the phrase in the current UI language; changing the language changes the phrase to type.
- Turning the switch off and on again asks for the phrase again.
- Once on, the route appears in the submit dialog labelled "unsecure".
- Building a guest and installing packages on a fresh install work with the switch off.
- The CA private key appears in no guest, report, API response or log, and a copy of `pg-data` without `.env` does not reveal it or the VPN and proxy secrets.

## Decisions
- Tor, a user-supplied VPN config and an upstream SOCKS5/HTTP proxy are in; named VPN profiles and other tunnels are not.
- Decryption: an intercepting proxy on the gateway, plus capemon's API-level plaintext as the fallback for pinned or custom-crypto samples.
- Interception covers any TCP port, TLS recognised by the handshake; non-TLS passes through logged.
- "Decrypt TLS" is a submit-dialog checkbox, on by default for real-internet and tunnel routes.
- One CA per installation, baked into the guest image. The user chose this over a per-analysis CA pushed at start; the cost is that existing guests need a rebuild and the long-lived key must be protected.
- VPN and proxy credentials are uploaded in Settings, stored encrypted at rest, write-only through the API.
- The CA private key lives in the Tartarus database, encrypted, with the same `.env` key as the other secrets. It is included in `pg-data` backups, which is why the encryption is needed: backups are plain tar copies of the volume.
- The `internet` route is walled off in Settings behind a typed "I understand the risk" (localised) and shows as "unsecure" in the submit dialog once enabled.
- The acknowledgement does not expire while the switch stays on, but it is per enable: turning the switch off and on again needs the phrase again.
- The wall applies to analyses, where real malware is detonated. A fresh install, the guest build and package installation are not walled, because no malware runs there and they need internet access.
- The HTTP sub-tab, the TLS sub-tab, artifacts from downloaded payloads and a HAR export are all part of the feature.

## Open questions
- **Where the proxy's own outbound traffic goes.** The proxy terminates TLS inside the cape container, so its upstream connections carry the container's address, not the guest's, and CAPE's per-guest routing would not apply to them. It must be forced through the chosen route and fail closed. With several analyses on different routes, does that need one proxy per analysis, per-source policy routing, or a network namespace per analysis? Needs a spike (extreme tier in the delegation table).
- **TLS detection on any port.** Confirm the chosen proxy sniffs the ClientHello on arbitrary ports and falls back to raw TCP cleanly.
- **QUIC / HTTP3.** The proxy cannot decrypt UDP QUIC. Recommendation: drop UDP/443 when interception is on so clients fall back to TLS over TCP. Needs the user's decision.
- **Other trust stores.** The CA goes into the Windows store only. Java, Firefox, Python `certifi` and bundled stores will not trust it; accepted, or add steps for them?
- **Cheaper than a rebuild?** `make regenerate-ca` could install the new certificate into each existing guest and retake its clean snapshot, instead of a full rebuild (about 16 minutes per guest plus the ISO). Needs a spike on whether the guest-control channel can do that safely; if not, the script runs `scripts/build-guest.sh` per guest.
- **Key hand-off.** How exactly the backend gives the CA key to the cape container at start (control channel, what happens if the backend restarts while an analysis runs), and how `TARTARUS_SECRET_KEY` is rotated.
- **Tunnel status check.** Suggested: a "Test" button that shows the exit IP seen through the tunnel, run from the cape container. Not decided.
- **Report export.** Does the HTML/PDF export include the decrypted HTTP summary?
- **Size caps.** Max stored body size, max total capture size per analysis, retention.
- **Suricata** is not an ingest source yet (the Alerts and TLS tabs are empty today). Decide whether it runs on the pre-tunnel capture as part of this feature or stays a separate piece of work.
- **Wording.** Legal and operational text for the confirmation: the sample's traffic exits to the real internet, and a VPN provider or Tor exit operator may see it.
- **Audit scope.** Extend the audit file list in `docs/security.md` with the new container components before release.

## Relevant code
- Routes and settings: `backend/app/schemas/settings.py:7`, `frontend/src/services/routes.ts`, `frontend/src/components/SubmitDialog.vue`, the Settings page
- CAPE config and processes: `cape/templates/cape-conf.d/routing.conf`, `cape/conf/auxiliary.conf`, `cape/conf/routing.conf`, `cape/supervisord.conf`, `cape/Dockerfile`, `docker-compose.yml`
- Firewall and isolation: `cape/guest_engine/firewall.py` (`RESERVED_NETWORKS`), `cape/guest_engine/isolation.py`, `cape/libvirt/qemu-hook`, `scripts/verify-isolation.sh`
- Guest image: `guest/profiles/windows/profile.json` and `steps/`, `docs/guide/building-a-guest.md`, `docs/specs/guest-profiles.md`
- Ingest and views: `backend/app/ingest/` (`cape_network.py`, `capemon_rules.py`), `backend/app/views/network.py`, `frontend/src/components/tabs/NetworkTab.vue`, `NetworkTable.vue`
- Docs: `docs/specs/cape-integration.md` (lines 17-22, 286-287), `docs/guide/safety.md`, `docs/security.md`, `SECURITY.md`, `docs/features/tartarus-v1.md` (non-goals), `THIRD_PARTY.md`, `docs/licenses.md`
