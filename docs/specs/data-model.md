# Data model

Tartarus stores data in three places:
- **PostgreSQL** (`tartarus` database) holds the metadata Tartarus owns.
- **OpenSearch** holds every event, one index per analysis.
- **The filesystem** (the CAPE storage volume and the Tartarus sample store) holds the
  artefacts.

CAPE's own PostgreSQL task database is a CAPE internal, and Tartarus never writes to it directly
(only through apiv2). There is no MongoDB: Tartarus doesn't use CAPE's Mongo-backed report
viewer, and the final report is ingested from the `report.json` file CAPE's `jsondump` module
writes to the shared storage volume. See [architecture](../architecture.md#compose-services).

## PostgreSQL (SQLAlchemy 2 models, Alembic migrations)

### `sample`
| Column | Type | Notes |
|---|---|---|
| `sha256` | text PK | |
| `sha1`, `md5` | text | |
| `size` | bigint | |
| `file_type` | text | From `file`/TrID (e.g. "PE32+ executable") |
| `original_name` | text | Name from the first submission |
| `stored_path` | text | Zipped with password `infected` at rest |
| `first_seen` | timestamptz | |

### `analysis`
| Column | Type | Notes |
|---|---|---|
| `id` | bigint PK (identity) | Shown in the UI as `#42` |
| `sample_sha256` | FK → sample | A sample can be analysed many times |
| `filename` | text | Name as submitted |
| `cape_task_id` | int, nullable | Set when submitted to CAPE |
| `kind` | enum | `run` (analysed in a guest; the default, so analyses from before imports read as `run`), `imported` (read from an uploaded file; records no `guest`) |
| `status` | enum | `queued`, `starting`, `running`, `processing`, `ingesting`, `done`, `failed`, `report_failed`, `cancelled` |
| `phase` | enum | `live`, `final` |
| `options` | jsonb | `{route, timeout, package, memory_dump, keep_memory_dump, interactive, guest}`. `guest` is the name of the guest the analysis runs on, written resolved when the analysis is queued (no migration: analyses from before guests have no `guest`, and the runner fails one that records none). The name is kept even after the guest is deleted |
| `score` | numeric(3,1), nullable | CAPE malscore 0–10 |
| `max_severity` | enum, nullable | `info`, `low`, `medium`, `high`, `critical` |
| `detected_families` | text[] | From CAPE detections and config extraction |
| `event_count` | bigint | Updated by the indexer |
| `disk_bytes` | bigint | Index size + artefacts. Recomputed after ingest and on demand |
| `error` | text, nullable | Shown on failure |
| `submitted_at`, `started_at`, `finished_at` | timestamptz | |

### Annotations
| Table | Columns |
|---|---|
| `tag` | `id`, `name` (unique, lowercase, `[a-z0-9._-]{1,40}` with at most one `:` between two parts (`tlp:amber`)), `created_at` |
| `tag_link` | `id`, `tag_id` FK, `analysis_id` FK (cascade), `target_type` enum(`analysis`,`process`,`event`), `target_ref` text (`""` for analysis, `pid` for process, `event.id` for event); unique(`tag_id`,`analysis_id`,`target_type`,`target_ref`) |
| `note` | `id`, `analysis_id` FK (cascade), `target_type`, `target_ref`, `body` text (plain text, ≤ 20 000 chars), `created_at`, `updated_at` |

Processes are identified by `pid` within an analysis. Windows reuses PIDs only rarely within one
short run; if reuse is detected, the process key becomes `pid@start_ts`.

### Rules, guest, jobs, settings
| Table | Columns |
|---|---|
| `sigma_rule` | `id` (the Sigma rule UUID), `title`, `level`, `status` (Sigma status), `path`, `content_sha256`, `enabled` bool (default true; the analyst's, kept across reloads), `validity` (`valid`, `invalid` or `unsupported`, a check-constrained text, so the GUI can tell a wrong rule from valid Sigma this engine cannot run), `error` text, `loaded_at`. The file owns every column but `enabled`; a rule whose file is gone is deleted |
| `job` | `id`, `type` enum(`guest_build`,`ingest`,`reingest`,`export_report`,`delete_analysis`), `analysis_id` nullable, `status` enum(`pending`,`running`,`paused`,`done`,`failed`,`interrupted`), `step` text, `progress` 0–100, `log` text (tail), `result` jsonb (a `paused` job holds `{"pause": {"instructions": ...}}`), `created_at`, `updated_at` |
| `setting` | `key` text PK, `value` jsonb: default route, default timeout, default interactive, default guest (a guest name, or null for the first ready guest), disk warn/block thresholds, timeline aggregation threshold |

**There is no guest table.** Guests live in the guest registry on the `guest-images` volume, one
`guest.json` per guest, owned by the guest control service and read through its API (see the
[backend spec](backend.md#guests) and [CAPE integration](cape-integration.md#several-guests)); the libvirt
domain and the CAPE registration are derived from it. Postgres holds only the guest's name, in an analysis's
`options` and in the `default_guest` setting, and the `guest_build` job that follows a build.

## OpenSearch

### Index layout
- **One index per analysis:** `tartarus-events-<analysis_id>`. Deleting an analysis drops its
  index, which is fast and frees disk immediately. Cross-analysis search is out of scope for v1.
  If it's added later, it can use an alias across these indices.
- Created from the index template `tartarus-events` (priority 100, pattern `tartarus-events-*`):
  1 shard, 0 replicas, `refresh_interval: 1s` while live and `30s` after ingest, and
  `best_compression` codec.
- `mappings.dynamic: false`. Only declared fields are indexed. Unknown source fields are kept in
  `_source` under `tartarus.raw` (not indexed) so they still show in the event detail.
- Keyword fields use a `lowercase` normalizer, so queries are case-insensitive. Windows paths
  and API names are case-insensitive.

### Event document (ECS + `tartarus.*` and `api.*` extensions)

Common fields on every document:

| Field | Type | Notes |
|---|---|---|
| `@timestamp` | date (ms) | Event time in UTC. capemon times are shifted by the report's calibrated guest clock offset ([time in a CAPE report](#time-in-a-cape-report)) |
| `event.id` | keyword | Deterministic: `sha1(analysis_id, source, source_file, record_index)` |
| `event.sequence` | long | Order within the analysis |
| `event.kind` | keyword | `event` or `alert` (detections) |
| `event.category` | keyword[] | ECS categories (`process`, `file`, `registry`, `network`, `malware`, `intrusion_detection`, …) |
| `event.type` | keyword[] | ECS types (`start`, `end`, `creation`, `deletion`, `change`, `access`, `connection`, `protocol`, `info`, `indicator`) |
| `event.action` | keyword | Specific action, e.g. `process-created`, `file-written`, `reg-value-set`, `dns-query`, `api-call`, `inject-thread` |
| `event.module` | keyword | `capemon`, `sysmon`, `suricata`, `volatility`, `cape`, `defender`, `lan-sim`, `sigma`, `yara`, `tartarus` |
| `event.dataset` | keyword | e.g. `capemon.api`, `sysmon.evtx`, `suricata.alert`, `cape.signature`, `defender.operational`, `volatility.malfind` |
| `event.severity` | integer | 0 info, 1 low, 2 medium, 3 high, 4 critical (alerts only) |
| `event.outcome` | keyword | `success` or `failure`, on action events (Defender); omitted otherwise |
| `tartarus.analysis_id` | long | |
| `tartarus.lane` | keyword | `process`, `file`, `registry`, `network`, `memory`, `api`. The timeline lane, which drives category colour |
| `tartarus.phase` | keyword | `live` or `final` (which phase produced it) |
| `tartarus.summary` | text + keyword | One-line human summary, e.g. `cmd.exe wrote C:\Users\…\a.ps1` |
| `tartarus.raw` | object, `enabled: false` | Original record, for the detail view |

Process context (on every event that has one):

| Field | Type |
|---|---|
| `process.pid`, `process.parent.pid`, `process.thread.id` | long |
| `process.name`, `process.parent.name` | keyword |
| `process.executable`, `process.command_line` | keyword + text subfield |
| `process.parent.executable`, `process.parent.command_line` | keyword + text subfield: the parent's path and command line, on `process-created` events only (Sigma `ParentImage`, `ParentCommandLine`) |
| `process.entity_id` | keyword (`<analysis>:<pid>@<start_ts>`) |
| `process.start` | date |
| `process.integrity_level` | keyword (custom) |
| `process.hash.sha256` | keyword: SHA-256 of the process image, lowercase; on Sysmon `process-created` events only, and only when the event's `Hashes` holds one. Sysmon arrives with the final report, so the live stream never has it |
| `tartarus.inject.target_pid` | long: the process an `inject-*` event acts on, when the call names it (lane `process`) |
| `tartarus.inject.target_name` | keyword: that process's image file name, when the run has seen it (lane `process`) |
| `tartarus.inject.target_executable`, `tartarus.inject.target_command_line` | keyword + text subfield: its path and command line, when the run has seen them (lane `process`) |

Category fields:

| Lane | Fields |
|---|---|
| file | `file.path` (keyword + text), `file.name`, `file.extension`, `file.size`, `file.hash.sha256`, `file.target_path` (rename/move) |
| registry | `registry.path`, `registry.hive`, `registry.key`, `registry.value`, `registry.data.type`, `registry.data.strings` |
| network | `source.ip`/`port`, `destination.ip`/`port`/`domain`, `network.transport`, `network.protocol`, `dns.question.name`, `dns.question.type`, `dns.answers.data`, `url.full`, `http.request.method`, `http.response.status_code`, `user_agent.original`, `tls.server.sni`, `tls.server.ja3s`, `tls.client.ja3` |
| api | `api.name` (keyword), `api.category` (capemon category: process, filesystem, registry, network, synchronisation, crypto, …), `api.status` (bool), `api.return_value` (keyword), `api.arguments` (`flat_object`: arbitrary argument names without mapping explosion), `api.repeated` (count when capemon collapsed repeats) |
| fake LAN | the `tartarus.lan.*` fields (below), on every event that involves a host of the fake local network, besides the network and file fields of the lane the event is in |
| memory | `tartarus.memory.plugin` (Volatility plugin), `tartarus.memory.address`, `tartarus.memory.protection`, `tartarus.memory.dump_ref` (artefact id, unset: v1 does not extract regions), `tartarus.memory.note` (what the plugin says about the region) |

Fake local network (analyses run with a `lan_preset`; every field is on events of lane `network`):

| Field | Type | Notes |
|---|---|---|
| `tartarus.lan.simulated` | boolean | `true` on every event that involves a fake host: every `network-connection` to it, whichever source saw it (the `cape-network` flow, Sysmon EID 3, capemon's `connect`), and every `lan-sim` event. Alias `lan` |
| `tartarus.lan.host` | keyword | The fake host's FQDN (`fs01.corp.local`); not on derived events, which name their hosts in `related.hosts` |
| `tartarus.lan.role` | keyword | The role the preset gives the host (`domain-controller`, `file-server`, ...); absent when the preset does not list the address |
| `tartarus.lan.service` | keyword | `smb`, `rdp`, `winrm`, `ssh`, `ldap` or `mssql`; a list on a fan-out |
| `tartarus.lan.preset` | keyword | The preset id the analysis ran with |
| `tartarus.lan.share` | keyword | The SMB share as the sample wrote the name (`ADMIN$`) |
| `tartarus.lan.count` | long | Distinct hosts a derived event stands for; events an aggregate stands for |
| `tartarus.lan.mechanism` | keyword | `ntlm`, `basic`, `password`, `publickey`, `sql` or `ldap-simple` |
| `tartarus.lan.credential` | keyword | The secret as the sample sent it (a password, a key fingerprint, or a NetNTLM hash). **Untrusted, sample-supplied** |
| `tartarus.lan.request` | keyword | The share operation (`tree-connect`, `write`, ...) or the protocol request (`svcctl CreateService`) |
| `tartarus.lan.detail` | keyword + text subfield | The request's argument as the sample sent it. **Untrusted, sample-supplied** |

`user.name`, `user.domain`, `file.*`, `source.*`, `destination.*`, `network.*`, `event.outcome` and `related.*`
are the existing catalog fields. Every string that comes from the sample is cleaned of control and format
characters and cut at a cap before it reaches an event, and must still be escaped by whatever renders it.

Detections (`event.kind: alert`, lane = the lane of the triggering event, drawn on the
detections track):

| Field | Notes |
|---|---|
| `rule.id`, `rule.name`, `rule.description`, `rule.ruleset` | ruleset ∈ `sigma`, `cape`, `yara`, `suricata`, `defender`, `volatility` |
| `rule.reference` | URLs |
| `threat.technique.id` / `.name`, `threat.tactic.name` | ATT&CK mapping (Sigma tags `attack.t1055` → `T1055`) |
| `related.events` | `event.id`s that triggered it |
| `related.hash`, `related.ip`, `related.hosts` | Pivots |
| `tartarus.detection.match` | What matched, as `field: value` pieces, for the detail view (CAPE: the signature's data; Sigma: the triggering event's matching values, see [Sigma field mapping](#sigma-field-mapping)) |
| `tartarus.detection.repeated` | long: how many repeats of this detection the 60 s suppression window swallowed |

### Mapping from sources

The **source** lane lists the input; the **ECS action** and **ECS lane** columns are what it
becomes in the event document.

| Source | Source lane | ECS action | ECS lane |
|---|---|---|---|
| capemon `CreateProcessInternalW`, `NtCreateUserProcess` | api | `process-created` (also emitted as a derived process event) | process |
| capemon `NtTerminateProcess` | api | `process-terminated` (derived) | process |
| capemon `NtWriteFile`, `NtCreateFile`, `NtDeleteFile`, `MoveFileWithProgressW` | api | `file-*` (derived) | file |
| capemon `RegSetValueExW`, `NtSetValueKey`, `RegCreateKeyExW`, `RegDeleteValueW` | api | `reg-*` (derived) | registry |
| capemon `connect`, `InternetOpenUrlW`, `WinHttpSendRequest`, `getaddrinfo`, `DnsQuery_*` | api | `net-*` (derived) | network |
| capemon `NtWriteVirtualMemory` (cross-process), `NtCreateThreadEx`/`CreateRemoteThread` (remote), `NtQueueApcThread`, `NtMapViewOfSection` (remote) | api | `inject-*` (derived) | process |
| Any other capemon call | api | `api-call` | api |
| Sysmon EID 1 / 5 | n/a | `process-created` / `process-terminated` | process |
| Sysmon EID 3 / 22 | n/a | `network-connection` / `dns-query` | network |
| Sysmon EID 7 | n/a | `image-loaded` | process |
| Sysmon EID 8 / 10 | n/a | `create-remote-thread` / `process-access` | process |
| Sysmon EID 11 / 23 / 26 | n/a | `file-created` / `file-deleted` | file |
| Sysmon EID 12 / 13 / 14 | n/a | `reg-key-created`, `reg-key-deleted` or `reg-value-deleted` (by `EventType`) / `reg-value-set` / `reg-rename` | registry |
| Sysmon EID 19 / 20 / 21 (WMI filter, consumer, binding) | n/a | `wmi-filter` / `wmi-consumer` / `wmi-binding` | process |
| Sysmon EID 4 / 16 (the service's own state and configuration) | n/a | dropped | |
| ETW (DNS, network, WMI, AMSI) | n/a | not mapped: ETW was dropped in M8, see the [M8 plan](../history/m8-event-sources.md) | n/a |
| Suricata flow, http, dns, tls | n/a | `flow` / `http-request` / `dns-query` / `tls-handshake` | network |
| Suricata alert | n/a | detection, `rule.ruleset: suricata` | network |
| CAPE signature | n/a | detection, `rule.ruleset: cape` | lane of the referenced call, or `process` |
| Defender 1116 (malware detected), 1117/1118/1119 (action taken, failed), from the host export `aux/defender.xml` | n/a | detection `malware-detected`, `rule.ruleset: defender`; actions `malware-quarantined`, `malware-removed`, `malware-action-failed` | file |
| YARA hit (file, memory or payload) | n/a | detection, `rule.ruleset: yara` | file or memory |
| Volatility3 findings (malfind, hollowprocesses), from `memory/` | n/a | `memory-finding`, and a detection `injection-detected` / `hollowing-detected`, `rule.ruleset: volatility` | memory |
| Fake-LAN daemon log `lansim/events.jsonl`: `login-attempt`, `share-access`, `file-write`, `service-request`, `aggregate` | n/a | `lan-login-attempt`, `lan-share-access`, `lan-file-write`, `lan-service-request`, `lan-aggregate`; derived `lan-sweep`, `lan-fan-out`, `lan-credential-spray` | network |

The Sysmon rows are final-phase sources, except process creation and termination (EID 1, 5): the guest's Sysmon
log is exported at the end of the run to `sysmon/sysmon.xml`, so every other Sysmon event arrives with the final
report, never in the live stream (decided 2026-10-17). The two process events are also followed during the run
(decided 2026-12-01, see "Live process events" under Sysmon), so the live process tree shows processes capemon does
not monitor. Which Sysmon events are kept, and how, is [`sysmon`](#sysmon-sysmonsysmonxml).

"Derived" means the raw API call stays in the `api` lane, and the backend also emits a
higher-level event in the semantic lane. That derived event links back through
`related.events`. This way the process, file, registry and network views work from capemon
alone, without Sysmon.

#### capemon derivation rules (as built)

Written from the real report (`behavior.processes[].calls[]`) and implemented in
`backend/app/ingest/capemon_rules.py`; the arguments marked (spec) are not in the sample report
yet and follow capemon's argument names, so they need a second real report to confirm.

Every call yields one `api-call` event (lane `api`, `event.dataset: capemon.api`). A call that
matches a row yields one more event (dataset `capemon.derived`), placed directly after it, whose
`related.events` holds the `api-call` event id. Both carry the owning process; the derived event
shares the call as `tartarus.raw`. A rule that finds its argument missing or unusable derives
nothing and never raises. "Ok" means the call's `status` is true.

| Calls | Derives | Condition | Fields from the call |
|---|---|---|---|
| `NtCreateUserProcess`, `CreateProcessInternalW` | `process-created` | Ok, `ProcessId` > 0, and no earlier call (by timestamp, then call id) created the same pid | `process` is the **child** (pid `ProcessId`, `parent.pid` the caller, `command_line` from `CommandLine`, executable and start from the child's own process record, else `ImagePathName`/`ApplicationName`); `parent.name`, `parent.executable` and `parent.command_line` are the calling process's own, each left out when the report does not carry it |
| `NtTerminateProcess` | `process-terminated` | Ok and `ProcessHandle` is the current-process pseudo handle (`0xffffffff`); handle `0` (ending the other threads) and real handles derive nothing | owning process |
| `NtWriteFile` | `file-written` | Ok and `HandleName` is a filesystem path (`C:\`, `\??\`, or a UNC `\\server\`); `\Device\ConDrv`, pipes and other devices derive nothing | `file.path` = `HandleName` |
| `NtCreateFile` | `file-created` | Ok and `ExistedBefore` = `no` | `file.path` = `FileName` |
| `NtDeleteFile` (spec) | `file-deleted` | Ok and `FileName` is a filesystem path | `file.path` = `FileName` |
| `MoveFileWithProgressW` (spec) | `file-moved` | Ok and both `ExistingFileName` and `NewFileName` are filesystem paths | `file.path`, `file.target_path` |
| `RegCreateKeyExA/W` | `reg-key-created` | Ok and `Disposition` = `1` (a new key; 2 is an existing key being opened) | `registry.*` from `FullName` |
| `RegSetValueExA/W`, `NtSetValueKey` | `reg-value-set` | Ok and a path in `FullName` (else `ObjectAttributes`) | `registry.*` from the path, `ValueName`, the pretty `Type`, `Buffer` as `registry.data.strings` |
| `RegDeleteValueA/W`, `NtDeleteValueKey` (spec) | `reg-value-deleted` | Ok and a registry path | as above |
| `RegDeleteKeyA/W`, `RegDeleteKeyExA/W`, `NtDeleteKey` (spec) | `reg-key-deleted` | Ok and a registry path | `registry.*` |
| `getaddrinfo`, `GetAddrInfoW`, `GetAddrInfoExW` | `dns-query` | `NodeName` present (an attempt counts, ok or not) | `dns.question.name` = `NodeName` |
| `DnsQuery_A/W/UTF8` (spec) | `dns-query` | `Name` present | `dns.question.name` = `Name` |
| `connect`, `WSAConnect` (spec) | `network-connection` | `ip` present (an attempt counts) | `destination.ip` = `ip`, `destination.port` = `port` |
| `InternetOpenUrlA/W` (spec) | `http-request` | `URL` present | `url.full` |
| `NtWriteVirtualMemory`, `WriteProcessMemory` (spec) | `inject-write-memory` | Ok and the call targets another process (below) | owning process; the summary names the target pid; `tartarus.inject.target_pid` when the call carries a pid, and `target_name`, `target_executable`, `target_command_line` of the process that held that pid at the call's time (below) |
| `NtCreateThreadEx`, `NtCreateThread`, `CreateRemoteThread(Ex)` (spec) | `inject-thread` | Ok and another process | as above |
| `NtMapViewOfSection` (spec) | `inject-map-section` | Ok and another process | as above |
| `NtQueueApcThread(Ex)`, `QueueUserAPC` (spec) | `inject-apc` | Ok and `ProcessId` names another process | as above |

*Another process*: the target pid (`ProcessId`, else `ProcessIdentifier`) differs from the
caller's; with no pid in the call, `ProcessHandle` is neither `0` nor the current-process pseudo
handle. Handles are not resolved to pids.

*Process context of the target*: the derivation keeps every process it has seen, in the order seen.
`target_*` come from the process that held the pid at the call's time: the latest one that started
at or before the call, else the first seen when the call precedes them all (a log can open a moment
after the first write into a suspended child). A pid the run has not seen (a process capemon never
logged) gets only `target_pid`; a missing field is left out, never empty and never guessed. A
reused pid therefore names different processes at different times. The `process-created` parent
needs no lookup: it is the process that made the call, so its identity is the caller's by
construction, whatever the pid's history.

Choices that differ from the mapping table above:
- Network actions are `dns-query`, `network-connection` and `http-request`, the Sigma-facing names
  already used for Sysmon, not a capemon-only `net-*` family.
- `WinHttpSendRequest` is not derived: the call carries no URL (capemon logs headers and data),
  so HTTP for it comes from the CAPE network records.
- Calls with no row (`NtClose`, `EventUnregister`, `LdrGetDllHandle`, `NtQueryValueKey`, `NtOpenFile`,
  `NtAllocateVirtualMemory`, ...) stay `api-call` only.

Event fields on every capemon event:
- `@timestamp` is the call's `timestamp` plus the report's guest clock offset (below), so it is UTC.
  A call whose timestamp cannot be read takes the analysis start, which is already UTC and is not
  shifted. `process.start` and the `entity_id` built from it use the same shifted `first_seen`, so an
  `entity_id` carries the calibration: it changes if the clock offset does (live to final, see below).
- `event.sequence` numbers the events in emission order: calls sorted by timestamp, then call id,
  then report order; a derived event directly follows its call.
- `api.arguments` maps each argument name to its `value` (the first of a repeated name); the
  pretty form stays in `tartarus.raw`. `event.category` of an `api-call` follows the call category
  (`filesystem` is `file`, `registry`, `network`, `process` and `threading` are `process`, anything
  else is `host`).
- `event.severity` is 0 on every capemon event; only detections carry a higher level.
- `event.id` is `sha1(analysis_id, "capemon", "processes/<pid>", call position in that process)`; a
  derived event uses the file `processes/<pid>#derived`, so the two never collide. The id is per
  process (not one running number over the whole report) so the live collector, which reads each
  process's log as it grows, can compute the same id before it knows how long the other processes'
  logs will be. The live path matches the report path exactly except where CAPE merged consecutive
  identical calls (and renumbered the rest), which the live parser does not do.
- The parent and injection-target fields are filled by the same derivation code (`DerivationRun`) in
  both paths, so a live document equals the final one for the same calls (tested on a scripted run
  with a creation, injections into a known, an unknown and a reused pid, fed in every batch size).
  One exception: live resolves a target from the process logs opened so far, so an injection read
  before the target's log has opened carries only `target_pid`; the final ingest, authoritative,
  fills the rest. A `process-created` event waits for the child's log (above) but an injection does
  not, since its target may never log.

### CAPE report normalisers (as built)

`cape-network` and `cape-signatures` read the same `report.json` as capemon
(`backend/app/ingest/{cape_network,cape_signatures,attribution,clock}.py`). Every event they emit has
`event.module: cape`, `phase: final`, and a deterministic id from `(analysis, source, list name,
position in the list)`.

#### Time in a CAPE report

True UTC is the CAPE host's: `info.started`/`ended` and the epoch floats of `network.*`. capemon's
call timestamps and `behavior.processes[].first_seen` come from the guest monitor's clock, which is
behind the host's by two things, both measured per analysis in `app/ingest/clock.py`, never assumed:

- **The host's UTC offset** (2 hours in summer, 1 in winter in Warsaw): `info.started - earliest
  process first_seen`, rounded to the nearest 15 minutes (the raw gap is the true offset minus the 13
  to 33 seconds between machine start and the first process).
- **A skew of seconds**: CAPE sets the guest's clock to the task's creation time (`Date set to:` in
  `analysis.log`, `task.clock`), not to the moment it is set, so the guest runs 4.4 to 7.1 s behind
  the host (eight real analyses). The skew is **constant within a run** (7.143 to 7.147 s over the 12
  processes and 140 s of an interactive run; the first and last process agree to 4 ms) and differs
  between runs, so one number per analysis is exact.

The exact anchor is the host's own record of a process registering: ResultServer logs
`Task N: Process PID (parent P): name, path ...` in the task's `cuckoo.log` with a millisecond host
time, and logs it before it writes the process's first bytes (`BsonStore.handle`). `registration time
- first_seen` of the same process is the whole offset, skew included.

- `host_registrations(log_text)` reads those lines into `{pid: host time}` (first registration of a
  pid wins; any other line, garbage and a missing or unreadable file give nothing, never an error).
  The ingester reads `<task folder>/cuckoo.log`, two levels above `reports/report.json`, into
  `IngestContext.host_registrations`.
- `guest_clock_offset(report, registrations)` uses the earliest process the log knows:
  `registered_at - first_seen`, added to every capemon timestamp and process start. The anchor is
  used only when it agrees with the rounded offset to within 5 minutes (`ANCHOR_TOLERANCE`), which
  rejects a pid reused for another process or a log in another zone; otherwise, and when the log has
  no process of the report, the offset is the rounded one (the previous behaviour).
- A report that cannot be calibrated (no readable `info.started`, no process, a gap beyond 14 hours)
  has offset 0; the helper never raises.
- **No monitored process** (a sample Defender removed before it ran): `analysis_clock_offset(report, context)`,
  which the Sysmon and Defender normalisers call, reads the offset off the guest's own log instead. The newest
  `TimeCreated` of `sysmon/sysmon.xml` (else of `aux/defender.xml`) was written seconds before the analysis ended, so
  `info.ended - newest`, rounded to 15 minutes, is the hour-level offset (12:34:49 against an end of 14:35:11 gives
  2:00:21, so 2:00; the few seconds of skew stay unknown). Zero without `info.ended`, without a record with a time,
  or beyond 14 hours. A report with a monitored process never takes this path.
- `IngestContext.started_at` is `info.started` read as UTC (`analysis_started(report)`); the caller
  builds the context with it.
- **Live uses the rounded offset only.** CAPE's per-task `cuckoo.log` is opened buffered and never
  flushed (`lib/cuckoo/core/log.py`, `TaskHandler`): its lines reach the disk 8 KiB at a time or when
  the task ends, so there is nothing to read when the first process record arrives. The collector's
  context has no registrations; live events sit the skew (5 to 7 s) earlier than the final index's,
  and so do their `process.entity_id`s. The final ingest rebuilds the index and is authoritative. The
  live and report paths are the same code and give identical events whenever both are given the same
  registrations (tested on the real task 45 files).
- Result on the eight real analyses (the sample's own `getaddrinfo` against the pcap's DNS record of
  the same name): 4.4 to 7.1 s apart with the rounded offset, 11 to 51 ms with the anchor (the packet
  leaves the guest a few milliseconds after the call). Events of different sources can be ordered
  against each other at that precision.

#### `cape-network`

| Record | Event | Time |
|---|---|---|
| `dns[]` | `dns-query`: `dns.question.name/type`, `dns.answers.data` (every answer's `data`), `network.protocol: dns`, answers that are IP addresses also in `related.ip` | `first_seen` (epoch, UTC) |
| `tcp[]`, `udp[]` | `network-connection`: `source.ip/port`, `destination.ip/port`, `network.transport` | `context.started_at` plus the relative `time` (below) |
| `http[]` | `http-request`: `http.request.method`, `url.full` (`uri`), `user_agent.original`, `destination.domain` (`host`) and `port`, `network.protocol: http` | `first_seen` when present, else the `dns[]` record for the same host, else the analysis start |

- A DNS answer's address is not `destination.ip`: that is the resolver. It goes to `related.ip`.
- `domains` and `hosts` add no events: `hosts` was empty, and `domains[].ip` disagrees with the `dns[]`
  answers for the same name in the fixture, so its provenance is unclear.
- A record missing its essential field (`request`, `dst`, both `host` and `uri`) is skipped; a flow
  with an unreadable `time` takes the analysis start.
- **Relative flow time.** `tcp`/`udp` carry only `time`, seconds since the first packet of the pcap, and
  the pcap's start is not in the report. The base is `info.started`: it is the only absolute instant the
  report gives for the whole run, and a flow can then never be placed before the analysis or (on all
  four real reports) after it. On those reports the pcap actually starts 1.7 to 3.2 seconds after
  `info.started`, estimated by pairing the sample's DNS lookup with its UDP/53 flow, so flows sit up to
  about 3 seconds early. The pairing is not reliable in general (CAPE reuses source ports, so some
  queries have no UDP flow), which is why it is not used.
- **Attribution.** `process.*` is added only on an exact match against the capemon-derived events of the
  same report: a `dns-query` whose name equals (case-insensitive, trailing dot ignored) a
  `getaddrinfo`/`DnsQuery` event's name, a flow whose destination ip and port equal a `connect` event's,
  an `http-request` whose `url.full` equals an `InternetOpenUrl` event's. If two different processes
  match, or none does, nothing is attributed. The capemon event is listed in `related.events`. Residual
  risk: capemon only sees monitored processes, so a flow by an unmonitored process to an endpoint the
  sample also contacted would be attributed to the sample.
- **Windows' own traffic** (`app/ingest/windows_traffic.py`, rule in its docstring). The capture names no process, so an
  idle Windows alone filled it with 400 to 700 flows in 5 minutes. Sysmon's EID 3 names the owner of each source port
  and EID 22 the names a process looked up. A flow is left out as `windows-background` only when its owner is outside
  the sample's tree, runs a program the baseline saw connecting, looked up no name that is new to the baseline (a name
  the sample also looked up does not count: Defender resolves those again) and connects to an address a baseline name
  resolved to. A `dns[]` or `http[]` record is left out when its name is in the baseline and the sample did not look it
  up. Flows of CAPE's tooling (Sysmon checking certificates) are `cape-tooling`. Anything uncertain is kept: no Sysmon
  log, a flow Sysmon did not log, a pid two processes had. Both are counted in `summary.hidden_events`.
  The guest's DNS client sends every process's queries, so the port 53 flows of the sample's lookups are left out too;
  the lookups themselves stay as `dns-query` events.
- **Baseline** (`app/data/windows_background.json`). The programs and names of a 5-minute interactive run nobody used,
  one per Windows build (analyses 214 on 10.0.26200 and 215 on 10.0.19041, `inetsim` route, 2027-01-01), generated by
  `scripts/build-windows-baseline.py`. Image paths leave out the account and version folders. On the `internet` route
  Windows may contact names INetSim never led it to; those stay visible until a baseline holds them.
- **Coupling.** The network normaliser runs `CapemonNormalizer` through its public `normalise` and
  reads the derived events it needs: no shared state and no required order between normalisers, at the
  price of deriving capemon events twice per ingest.

#### `cape-signatures`

One `event.kind: alert` event (`event.action: signature-matched`, `event.dataset: cape.signature`,
`event.category: malware`) per entry of `signatures`; an entry without a name is skipped.

- `rule.name`, `rule.description`, `rule.ruleset: cape`, `rule.reference` (when the signature has
  references); `event.severity` is the shared `severity_level` of CAPE's 1-3 scale.
- `threat.technique.id` is the list of ids from every `ttps` entry of the same signature name, in report
  order, deduplicated. One alert per signature, not per id, so a signature stays one row in the
  Detections view. A `ttps` entry naming no signature is dropped.
- `related.events`: each `data` entry `{"type": "call", "pid", "cid"}` becomes the id of the capemon
  `api-call` event of call `cid` of process `pid`, computed by `capemon.api_event_id`, the function
  that names that event. A reference naming no call, or a malformed one, is dropped.
- Time and lane follow the earliest referenced call (by its calibrated timestamp): the alert happens
  then, in the call's semantic lane (`filesystem` to `file`, `registry`, `network`, `process` and
  `threading` to `process`; `capemon.call_lane`). The raw `api` lane is not used. With no resolvable
  call the alert happens at `info.ended` and is in lane `process`.
- `tartarus.detection.match` is the non-call `data` entries as `key: value` pieces (structured values as
  compact JSON), identical pieces once, joined by `; `, cut to 300 characters with an ellipsis.

#### `sysmon` (`sysmon/sysmon.xml`)

Reads the log the guest exports (`backend/app/ingest/sysmon*.py`), not `report.json["sysmon"]`: one
streaming parse per pass, never the whole log in memory. `event.module: sysmon`, `event.dataset: sysmon.evtx`,
`phase: final`. `EventData` is read by `Data/@Name` (case-insensitively: EID 8 writes `SourceProcessGuid`, EID 10
`SourceProcessGUID`), never by position. A missing `analysis_dir`, file or unreadable file is no events, no error.

- **Mapping.** The Sysmon rows of the [table above](#mapping-from-sources). EID 12 maps by `EventType`:
  `CreateKey` is `reg-key-created`, `DeleteKey` `reg-key-deleted`, `DeleteValue` `reg-value-deleted`: the names
  the Sigma registry categories already use. EID 7 puts the loaded image in `file.*` (`file.path`, `file.hash.sha256`;
  the catalog has no `dll.*`). EID 8 and 10 name the target in `tartarus.inject.target_pid/_name/_executable`, so a
  Sigma `create_remote_thread` rule reads EID 8 like a capemon `inject-thread`. EID 3 keeps Sysmon's source and
  destination as logged: for an inbound connection (`Initiated` false) the source is the remote end. EID 13's
  `Details` is `registry.data.strings` verbatim (`DWORD (0x00000001)`, what Sigma rules match), with the type
  read from its prefix. `User` is `user.name`/`user.domain`. The WMI events name no process. EID 1 also puts the
  SHA256 of `Hashes` (written in uppercase) in `process.hash.sha256`, lowercased, and leaves the field out without one.
  A zip analysis reads its entry file's hash from it: the earliest EID 1 whose `Image` is `%TEMP%\<entry>` gives
  `summary.sample.entry_sha256`; an entry that is not run as a process of its own (a dll, bat or js) has none, so it
  stays `null`.
- **Time.** `UtcTime` (not `TimeCreated`, the log write time) on the guest clock, except EID 3 and 22, which take
  `TimeCreated`: they are built from ETW timestamps that do not follow the clock step CAPE makes at the start of a
  run (the M8 real run saw a DNS query two minutes before the sample started; the write time is 1 to 2 s late).
  Plus `analysis_clock_offset(report, context)`: the offset capemon's times get (`guest_clock_offset`), or, when
  capemon monitored no process, the one read off the log (see below). Output is oldest first whatever the file's order (the
  kept events are buffered and sorted); the event id follows the record's position in the file, so a noise rule
  changing does not renumber the survivors.
- **Before the run.** The guest resumes on its snapshot's clock and CAPE sets the time about two seconds later, so a
  monitored Explorer's first records are as old as the snapshot (13 days in analysis 212, whose 3-minute timeline
  spanned 320 hours). A record earlier than the analysis start and logged before the run's first record (by
  `EventRecordID`) is dropped as `before-the-run`. An early time logged later is kept: the sample set the clock back.
- **Process identity.** `process.*` comes from the event; `process.entity_id` is built by the same
  `process_fields` as capemon's, from the same `first_seen` start when the pid and image name are one capemon
  monitored, so a Sysmon and a capemon event of one process share an entity id (and `process.start` is then
  capemon's). A child capemon does not list but a monitored process's `CreateProcessInternalW` or
  `NtCreateUserProcess` call names takes capemon's bare id (no start), as its `process-created` event does; a
  process capemon knows nothing about takes its EID 1 time as start.
- **Noise.** Windows background is 85 to 99% of a log, so only the sample's events are kept
  (`app/ingest/sysmon_noise.py`, rule in its docstring; reasons are counted on `SysmonNormalizer.dropped`):
  1. the acting process is in the sample's tree: a capemon-monitored process (pid + image name), a service the
     sample registered (below), or any descendant of either by `ParentProcessGuid`; or it names such a process as the
     **target** (EID 8, 10) and the actor
     is not CAPE's tooling; or it names no (identifiable) process, as the WMI events;
  2. dropped `cape-tooling`: the agent (`pythonw.exe`), `inject-*.exe` and the executables under
     `C:\<6 to 10 chars>\bin|dll|data|lib|modules|CAPE` the injector is renamed to, `PPLinject*`, `wevtutil.exe`, Sysmon's
     binaries, and a process started by one of those. The injector acting on the sample is CAPE injecting its
     monitor, not an injection by the sample;
  3. dropped `monitor-artefact`: inside a sample process, the monitor's own files (anything under the analyzer
     directory, `C:\<pid>.ini`);
  4. dropped `windows-background`: everything else; `sysmon-service` (EID 4, 16) and `unmapped-event` (any other id)
     are counted apart.
  A process the log never saw start is matched by pid alone (a reused pid is kept).
- **Services** (`app/ingest/sysmon_services.py`). capemon cannot load into `services.exe` (a protected process), so
  a service the sample installs runs unmonitored. A process counts as the sample's when `services.exe` started it with
  the command line a monitored process passed as `BinaryPathName` to a successful `CreateService` or
  `ChangeServiceConfig` call (compared without case, with `%COMSPEC%`, `%SystemRoot%` and `%windir%` expanded).
  Windows' shared `svchost.exe` is never taken, so a service that is a DLL in it stays unseen, as does one
  registered by writing the registry directly. Scheduled tasks and WMI process creation are not covered.
  When capemon monitored no process at all (`behavior.processes` empty or absent: Defender removed the sample before
  it ran, or the monitor never attached) the tree is seeded from Sysmon's own EID 1 instead: the processes whose
  image file name is the sample's (`target.file.name`; CAPE runs it as `%TEMP%\<name>`) or whose command line
  contains it (a dll opened by rundll32, a document by its viewer, a script by its interpreter; CAPE's tooling is
  never a seed), and their descendants. Everything else is dropped (`cape-tooling` or `windows-background`), so a
  sample that never ran leaves no Sysmon event and one that ran while capemon was blind is still seen. Only a report
  that names no sample keeps everything but the tooling.
- **Live process events** (`app/ingest/live_sysmon.py`). During the run the `event_logs` auxiliary appends each new
  EID 1 and 5 record to `live/sysmon.xml` (see [CAPE integration](cape-integration.md#event-logs-module)), and the live
  collector runs the same normaliser over that file on every poll, with a report built from what capemon has logged so
  far (its processes and the calls the rules above need: process creation and service registration). The noise rules
  are therefore the final ingest's, and a record judged background before capemon had logged its parent is judged
  again on the next poll. The events are `phase: live`; the final ingest replaces them with its own. Only
  these two event types are live: network, file, registry and the rest still come with the final report.
- **Foreign actors.** The rule that keeps an EID 8 or 10 naming a sample process as its target keeps the event, whose
  `process` is the actor, a process outside the sample (Windows' shell, its updaters, an antivirus). The event is
  evidence of who touched the sample; the actor is not a process the sample started, so a process whose only events are
  `process-access` or `create-remote-thread` (`ACTIONS_OF_FOREIGN_ACTORS`) is left out of the process tree and of the
  report's tree. Its detail (`/processes/{pid}`) stays, for the link from the event.
- **Duplicates with capemon** are not removed here. Both sources emit `process-created`, `network-connection`,
  `dns-query`, `file-created`, `file-deleted` and registry events for one action; tell them apart by
  `event.module` (`sysmon` or `capemon`), and pair them by `process.entity_id`.

#### `defender` (host-collected export)

Reads `aux/defender.xml`: the Defender Operational events that the host-side auxiliary module exports
after the run (S4 spike, `docs/history/m8-spikes/S4-findings.md`). Final phase, `event.module: defender`,
`event.dataset: defender.operational`, `event.category: [malware, file]`, lane `file`.

- Only 1116 (malware detected) and 1117, 1118, 1119 (action taken, failed) are events. Every other id
  (5007 configuration changes, 2001 update failures, ...) is dropped.
- 1116 is an alert (`event.kind: alert`) when its scope is `sample` or `dropped`, and a plain event when it is `other`
  (Windows or the guest's own business, as seen on an adopted guest: a policy value Defender flags on every
  run), `event.action: malware-detected`, severity from Severity ID (5 to 4, 4 to 3, 2 to 2,
  1 to 1, else 2). 1117 is an event with `malware-quarantined` (Action ID 2), `malware-removed` (3) or
  `malware-action-taken` (any other id), `event.outcome: success`. 1118 and 1119 are
  `malware-action-failed` with `event.outcome: failure`, severity 3, and `error.code` and `error.message`.
- Records are read by their numeric ids and Detection ID, never by the localised `*Name` values. A closing
  event links to the 1116 with the same Detection ID through `related.events`; one with no such 1116 links
  nothing.
- `tartarus.defender.scope` follows the path. `tooling` (CAPE's own helpers under
  `C:\<8 characters>\bin|dll|lib|data\`) is not an event: it is counted on the normaliser. `sample` (under
  `\Temp\<task id>\`, or the moved copy in `%TEMP%`). `dropped` (written by a process the sample started;
  `process.*` is set). `other` (Windows background, kept as an event).
- `@timestamp` is SystemTime plus the calibrated guest clock offset (`analysis_clock_offset`, which reads it off the
  export itself when capemon monitored no process). A record that predates the run (the snapshot's clock) is placed at
  the analysis start with `tartarus.defender.clock: snapshot`; one inside the run keeps its real time, so a blocked
  sample's 1117 is not clamped to its 1116.
- `rule.reference` (the FWLink) and `rule.description` (the category) are set on 1116 only.
- The same classification (`app/ingest/defender_export.py`) gives the analysis `defender` verdict
  (`app/ingest/defender_verdict.py`), so the summary and the events cannot disagree.

Fields this source adds to the catalog: `event.outcome`, `user.name`, `user.domain`, `error.code`,
`error.message`, `tartarus.defender.{detection_id, scope, action_id, category_id, state,
status_code, clock}`.

#### `volatility` (`memory/`)

Reads the folder the memory step leaves in the analysis directory (`backend/app/ingest/volatility*.py`):
`memory/run.json` (`{volatility, dump_bytes, pids, plugins: {<plugin>: {rows, seconds, error}}, symbols}`) and one
`<plugin>.json` per plugin that worked, each the JSON array Volatility3 prints with `-r json` (S3 spike,
`docs/history/m8-spikes/S3-findings.md`). No `memory/run.json` is no memory step: no events, no error. A plugin
entry with an `error`, a missing file, a file that is not a JSON array, or a row that is not an object naming a
`PID` is skipped; the rest is used. At most 5000 rows per plugin are read, the overflow counted.
Final phase, `event.module: volatility`, `event.dataset: volatility.<plugin>` (`volatility.malfind`), lane `memory`.

- **What is a finding.** Every kept row of `windows.malware.malfind` is an event `memory-finding`
  (`event.category: [malware, process]`, severity 0) and also raises a detection (below). A kept row of
  `windows.malware.hollowprocesses` is not: the rows of one pid are one finding, at the position of the pid's first row.
  `windows.pslist` and `windows.cmdline` are context only: they fill `process.name` and `process.command_line`
  and are never events (capemon and Sysmon own the process events).
- **Fields.** `tartarus.memory.plugin` (the full plugin name), `.address` (hex string of `Start VPN`; for
  hollowprocesses, which has no column, the first `0x...` in its note), `.protection` (malfind), `.note`
  (malfind's `Notes`, hollowprocesses' sentence), never `.dump_ref`. `tartarus.raw` is the whole row, whose
  `Hexdump` is the first 64 bytes of the region. Summary: `malfind found an executable private region in
  notepad.exe (pid 2184) at 0x1e3eba60000, RWX, MZ header`; `hollowprocesses found 2 problems in PING.EXE (pid 6304)
  at 0x140000000: <note>; <note>`.
- **Process.** `process.entity_id` is built by capemon's own `process_fields` from the report's
  `behavior.processes`, so a finding and the process's capemon events share an entity id (a reused pid resolves
  to the last process, which is the one the dump shows). `process.name` and `process.command_line` fall back to
  pslist and cmdline, then the plugin's own `Process` column. A pid the report has no process for still yields the
  finding, with a start-less id (`<analysis>:<pid>`).
- **Time.** A finding has no time (the dump is taken after the run): every event is at `info.ended`, or at
  `info.started` (the context's start) when the report has no end.
- **Detections.** One alert per finding, `event.kind: alert`, `rule.ruleset: volatility`, `rule.id`
  `volatility.malfind` or `volatility.hollowprocesses`, same lane, dataset, process and `tartarus.memory.*`,
  `related.events` the finding's id, `tartarus.detection.match` the address, protection and note, `event.action`
  `injection-detected` / `hollowing-detected`. `threat.technique.id` is `T1055` (Process Injection) for malfind and
  `T1055.012` (Process Hollowing) for hollowprocesses. Severity: malfind with the `MZ header` note (an executable
  private region holding a PE image) **high** (3), any other kept malfind row **medium** (2), hollowprocesses
  **high** (3): it needs a PEB base that disagrees with the mapped image or a missing VAD, which a running process
  of a normal sample does not show. The notes hollowprocesses gives one process are one finding and one alert: the notes
  are joined with `; ` in row order, identical notes kept once, and the address is the first note's.
- **Noise.** One rule (`app/ingest/volatility_noise.py`, counted on `VolatilityNormalizer.dropped` as
  `monitor-page`; the others are `malformed-row` and `row-cap`): the capemon monitor keeps RWX pages in every
  process it watches (8 of the 10 malfind rows of the sample's processes in S3, at the same three addresses in every
  process and run), and the first eight bytes of each page, read as a little-endian qword, are the page's own
  start address. A row with that self-pointer is dropped; a row that cannot be judged is kept, and no address is
  matched, so a real region that lands on a known monitor address survives. Rows of processes outside the run are
  not filtered here: the producer runs the plugins with `--pid` of the run's processes (without it the same dump has
  12 more malfind rows, Defender and OneDrive). The rule rests on one guest and 4 runs.

Fields this source adds to the catalog: `tartarus.memory.note`; `rule.ruleset` gains `volatility`.

#### `lan-sim` (`lansim/events.jsonl`)

Reads the fake-LAN daemon's log from the analysis folder (`backend/app/ingest/lan_sim*.py`, the log's
schema is `lan-sim/SCHEMA.md`) and, for the derived events, the report. `event.module: lan-sim`, lane
`network`, `phase: final`. Without `context.lan_hosts` (no preset, or its hosts could not be looked up)
it yields nothing. The hosts, by address, come from the control service's preset list at final ingest.

The log is **untrusted**: every string came from malware. It is read with a 64 KiB line cap and a 16 MiB
file cap, every string is cleaned and cut again (control, format, line-separator and private-use
characters removed, a final `…` on a cut), and a line that is truncated, not JSON, of an unknown type,
or with a wrong-typed field is skipped alone. A missing file, or no folder, is no events.

| Record | Event | Fields |
|---|---|---|
| `login-attempt` | `lan-login-attempt`: category `network`, `authentication`, type `start`, `event.outcome` `success` or `failure` | `user.name`, `user.domain`, `tartarus.lan.mechanism`, `tartarus.lan.credential` |
| `share-access` | `lan-share-access`: category `network`, `file`; type `creation` (create), `deletion` (delete), `change` (rename, write) else `access` | `tartarus.lan.share`, `tartarus.lan.request` (the operation), `file.path`/`name`/`extension`; a rename's `<old> -> <new>` is `file.path` and `file.target_path` |
| `file-write` | `lan-file-write`: category `network`, `file`, type `change` | `file.path`, `file.size`, `file.hash.sha256`, `tartarus.lan.share`; a truncated stored copy is said in the summary |
| `service-request` | `lan-service-request`: category `network`, type `protocol` | `tartarus.lan.request` (the name), `tartarus.lan.detail` |
| `aggregate` | `lan-aggregate`: one event with the counts, so a flood the daemon stopped logging is not lost; placed at `first_time`; category `network`, type `info` | `tartarus.lan.count`, `user.name` (the distinct users, a list), `tartarus.lan.credential` (the distinct secrets, a list); `by_type` is in `tartarus.raw` and the summary |
| `connection` | none: the pcap's flow is the row | |
| `session-end` | none: kept on `LanSimNormalizer.session_end` (`log_truncated`, the counters) for the summary | |

Every event also has `source.ip/port`, `destination.ip/port` and `destination.domain` (the FQDN),
`network.transport: tcp`, `network.protocol` (the service), and `tartarus.lan.simulated`, `.host`, `.service`,
and `.role` and `.preset` from the preset. The id is `sha1(analysis, "lan-sim", "events", line number)`, so
a skipped line moves no other id. No event has `process.command_line`: no process is involved in a request.

- **Attribution.** `process.*` only when exactly one process explains the event's `(destination ip, port)`: a capemon
  `connect` or a kept Sysmon network connection (EID 3), the only record of an unmonitored service. The first such
  event is listed in `related.events`. None, or two processes, no process.
- **Flows are not repeated.** The flows to fake hosts are the connection events the other sources already produce
  (`cape-network`'s flows, Sysmon's, capemon's; same count with and without the log), flagged with `tartarus.lan.simulated`, `.host`, `.role`, `.preset`; `lan-sim` events
  enrich them and are not rows of the Network tab.
- **Derived events** (the Sigma matcher is single-event): `lan-sweep` (one process, >= 5 distinct fake hosts on
  one port within 30 s), `lan-fan-out` (one process, >= 4 hosts over >= 2 services within 5 min) and
  `lan-credential-spray` (one process, >= 3 hosts with login attempts under one user name, compared without
  case, within 5 min). The numbers are `SWEEP`, `FAN_OUT` and `CREDENTIAL_SPRAY` in `app/ingest/lan_derived.py`,
  the only place to change them. A window opens at the earliest unused contact, takes everything within the
  window, and when it meets the rule it is one event and uses its contacts, so a long scan is one event
  per window and not one per host. Contacts are capemon's `connect` calls and, for endpoints capemon did not
  see, the pcap's `tcp[]` flows (no process; their time is the flow's relative time, up to a few seconds
  early); `dead_hosts` has no time and is not read. Sweeps and fan-outs need only the report, so they exist
  without the log. Each event has `event.kind: event`, `event.dataset: lan-sim.derived`, `tartarus.lan.count`
  (distinct hosts), `related.hosts` (FQDNs), `related.ip`, `related.events` (the contacts' events, at most 50),
  the process when attributable, `destination.port` (sweep) or `user.name` (spray), and the time of its first contact.

**`summary.lan`** (`app/analyses/lan_summary.py`, shape in `lan_models.py`) lists per host, as `attacks`, each known attack it saw by name with its stages (`check`, `probe`, `exploit`, in that order). It is built once, by the final ingest, from the
events it just built (the flagged `cape-network` flows and the `lan-sim` log events; the derived sweeps restate contacts
and are not read). It is absent from the stored summary of a run that did not ask for a preset, so its section is hidden.
With a preset it is always there: `hosts: []` when the sample did nothing on the LAN, and also (with the lookup warning in
`summary.warnings`) when the preset's hosts could not be looked up.

```json
{"preset": {"id": "small-office", "name": "Small office"},
 "hosts": [{"fqdn": "fs01.corp.local", "address": "192.168.150.201", "role": "file-server",
            "services": [{"service": "smb", "port": 445, "attempts": 5,
                          "first": "2026-11-23T12:00:20Z", "last": "2026-11-23T12:00:40Z"}],
            "credentials": [{"user": "Administrator", "domain": "CORP", "mechanism": "ntlm",
                             "count": 3, "success": true, "secret_as_sent": "Winter2026!"}],
            "credentials_more": 0,
            "files": [{"path": "\\evil.exe", "share": "ADMIN$", "size": 61440, "sha256": "ab..."}],
            "files_more": 0, "first": "2026-11-23T12:00:20Z", "last": "2026-11-23T12:00:40Z"}],
 "totals": {"hosts": 1, "attempts": 5, "credentials": 1, "files": 1}, "truncated": false}
```

- A host is listed when any such event touched it, ordered by first contact. A service is a (name, port) of it; `service`
  is `null` for a port the host does not serve (a scan that connected to a closed port), `port` is `null` for a flood
  aggregate whose service the preset does not list.
- **An attempt** is a `lan-login-attempt`, a `lan-share-access`, a `lan-service-request`, or a connection flow (a flagged
  `cape-network` row) to the host and port, plus, for a `lan-aggregate`, each event it stands for (`tartarus.lan.count`).
  A `lan-file-write` is not an attempt. One contact can be both a flow and a logged event, and counts as both.
- A credential is a distinct (user, domain, mechanism); `count` is the logged attempts, `success` whether any succeeded,
  `secret_as_sent` the first secret the sample sent with it: the sample's, not ours. An aggregate adds each user it names
  (count 0) unless that user is already there, and its first secret as an entry with an empty `user`.
- Files are the `lan-file-write` events in time order, 100 per host; `files_more` and `credentials_more` count the rest
  (credentials are capped at 100 per host too). `totals` count everything, listed or not.
- `truncated` is the daemon's `log_truncated` of its `session-end` record, for the whole session. Every string is cleaned and
  cut again (256 characters, 1024 for a path) whatever the normaliser did.

Fields this source adds to the catalog: `tartarus.lan.{simulated, host, role, service, preset, share, count,
mechanism, credential, request, detail}`.

### Sigma field mapping
Sigma rules are converted with pySigma's **ECS Windows pipeline**, so `Image` →
`process.executable`, `CommandLine` → `process.command_line`, `TargetFilename` → `file.path`,
`TargetObject` → `registry.path`, `DestinationIp` → `destination.ip`, `QueryName` →
`dns.question.name`, and so on. Each event's Sigma `logsource` category comes from its
`event.action`:

| `event.action` | Sigma `logsource.category` |
|---|---|
| `process-created` | `process_creation` |
| `file-created` | `file_event` |
| `reg-*` | `registry_set` / `registry_add` / `registry_delete` |
| `network-connection` | `network_connection` |
| `dns-query` | `dns_query` |
| `image-loaded` | `image_load` |
| `create-remote-thread` / `inject-thread` | `create_remote_thread` |
| `process-access` | `process_access` |
| `lan-login-attempt` | `lan_authentication` |
| `lan-share-access` | `lan_share_access` |
| `lan-file-write` | `lan_file_write` |
| `lan-service-request` | `lan_service_request` |
| `lan-sweep` / `lan-fan-out` / `lan-credential-spray` | `lan_sweep` / `lan_fan_out` / `lan_credential_spray` |

`lan-aggregate` has no category: it stands for events the daemon stopped logging, so no rule can say
what it did. The `lan_*` categories are Tartarus's own (Sigma defines none for a fake host's log); a
rule uses `product: windows` like any other, because it describes what a Windows guest did. A derived
event has a category of its own because its fields differ (a sweep has a port, a spray a user name, a
fan-out neither) and a rule that named no action would otherwise match all three. Each category's table
is in `app/rules/mapping.py`; a name a category does not list is not mapped there:

| Category | Sigma field names |
|---|---|
| `network_connection` | the Sysmon names above, and `LanSimulated` (`tartarus.lan.simulated`), `LanHost` (`tartarus.lan.host`): every connection to a fake host carries them, whether the pcap, Sysmon or capemon saw it (`EventFactory` flags them in one place); a Sysmon and a capemon event of one connection share a process entity id, so the rule raises one alert for both |
| `lan_authentication` | `User` (`user.name`), `Domain` (`user.domain`), `Mechanism` (`tartarus.lan.mechanism`), `Outcome` (`event.outcome`: `success` or `failure`), and the common ones below |
| `lan_share_access` | `Share` (`tartarus.lan.share`), `Path` (`file.path`, share-relative), `RequestName` (`tartarus.lan.request`, the operation), and the common ones |
| `lan_file_write` | `Share`, `Path`, and the common ones (its own category: a `share-access` write to the same file would match a rule meant for the stored copy) |
| `lan_service_request` | `RequestName` (`tartarus.lan.request`), `Detail` (`tartarus.lan.detail`), and the common ones |
| `lan_sweep` | `DestinationPort` (`destination.port`) and the derived ones below |
| `lan_fan_out` | the derived ones |
| `lan_credential_spray` | `User` (`user.name`) and the derived ones |

Common names of the log's categories: `LanSimulated`, `LanHost`, `LanRole`, `LanService`, `Image`
(`process.executable`, when one process could be attributed), `ProcessId`, `DestinationIp`/`Port`/`Hostname`,
`SourceIp`/`Port`. Derived names: `LanSimulated`, `LanService`, `Count` (`tartarus.lan.count`, distinct
hosts), `Image`, `ProcessId`; a derived event names no host. No event carries `CommandLine`, so it is not
mapped. `tartarus.lan.credential` is not mapped either: a rule has no business matching on a secret.
The rules of this feature are in `rules/sigma/tartarus/` (`lan_*.yml`, see its README); a derived event's
rule holds no threshold, which stays in `app/ingest/lan_derived.py`.

A Sigma alert's `event.id` is derived from the analysis, the rule and the triggering event
(`related.events[0]`), so the live collector and the final ingest give the same alert the same
id; the final one replaces the live one in the index. `tartarus.phase` says which wrote it.

A Sigma alert's `tartarus.detection.match` names what matched in the triggering event: for every leaf
of the rule's condition that held, positively, a piece `<catalog field>: <the event's value>`, in
condition order. For a field holding a list (`registry.data.strings`) it is the element or elements
that matched; an `or` lists only the branches that held and a `1 of selection*` the selections that
held; a leaf under a `not` is never listed (it held because something was absent or different), nor
a `null` leaf, while an `exists: true` leaf shows its value. Each value is cut to 120 characters
with an ellipsis; identical pieces appear once, joined by `; `, cut to 300 characters like a CAPE
signature's. A rule that matched but yields no piece shows its condition text instead. The pieces
are computed only for an event that matched, by an explainer compiled beside the rule's predicate
(`app/rules/explain.py`) from the same value tests.

## Filesystem artefacts

| Artefact | Location | Exposed as |
|---|---|---|
| Sample | Tartarus sample store: the `tartarus_sample-store` Docker volume, mounted at `/data/samples` in `backend`, holding `<sha256>.zip` | Download |
| Dropped files, payloads, procdumps, memory dump, PCAP, screenshots, report.json | CAPE storage volume `analyses/<task>/…` | `artifact` entries computed from report.json, downloaded as password-protected zips |

Deleting an analysis removes: the CAPE task (apiv2 delete), the OpenSearch index, its
PostgreSQL rows (cascading to tags and notes), and the sample, but only if no other analysis
references it.
