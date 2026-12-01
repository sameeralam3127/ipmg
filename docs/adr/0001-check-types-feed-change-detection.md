# ADR 0001: Every check type must feed change detection

- **Status:** Accepted
- **Date:** 2026-12-01
- **Issue:** [#134](https://github.com/sameeralam3127/ipmg/issues/134)

## Context

IPMG exists to answer one question: what changed on your network since the
last scan? The README leads with it, and [COMPARISON.md](../COMPARISON.md)
says "Reach for IPMG when you look after a network and need to know
what moved since yesterday".

IPMG keeps adding check types: ICMP ping, TCP probes, reverse DNS, HTTP(S)
checks, port checks, MAC and vendor lookup, and SNMP. Until now, nothing
required a new check to feed change detection. The "Extension points"
section of [ARCHITECTURE.md](../ARCHITECTURE.md) told you to add changes in
`core/diff.py` for a check of something other than a host, but not for a
host check, and it wasn't a rule.

The gap is already real. `--scan-ports` results are stored in history
(`results.open_ports`), but `HostSnapshot` has no ports field. A port that
opens or closes between two scans is never reported. A check like that adds
output that history keeps but that `--compare`, `ipmg diff`, notifications
and the Changes page ignore. Each one moves IPMG away from a change detector
and toward a list of features.

## Decision

**Every check type must produce state that `core/diff.py` can compare
between two scans.** A check complies when it has all three of these:

1. **A snapshot.** A field on an existing snapshot type, or a snapshot type
   of its own (like `HostSnapshot`, `HttpSnapshot` and `SnmpSnapshot`), that
   the `Database` loads from history (`snapshot`, `http_snapshot`,
   `snmp_snapshot`) and `compare_snapshots` takes.
2. **Change types.** One or more `ChangeType` values, each with an entry in
   `_SEVERITY_BY_TYPE` and in `CHANGE_LABELS`.
3. **Tests.** At least one test for each change type, in
   `tests/test_diff.py` or the check's own test file (as
   `tests/test_httpcheck.py` and `tests/test_snmp_scan.py` do).

A check only reports differences in what both scans actually checked. A
scan run without the check's flag, or one that checked a different set of
things, must not make changes appear. `MAC_CHANGED` needs a MAC in both
scans, and HTTP and SNMP changes need the URL or device in both scans.

**Exempt:** a feature that changes nothing on the network for the next scan
to compare isn't a check. This covers actions (Wake-on-LAN), target
selection (discovery), gates over results (health policy), and figures
derived from history (availability and SLA). Exempt features don't need
change types. A new feature that claims the exemption must say which kind
it is.

## Audit of existing checks

From `core/diff.py` as of 4.3.0:

| Check | Where | Change types | Complies |
| --- | --- | --- | --- |
| ICMP ping | `core/ping.py` | `host_offline` (critical), `host_online` (info), `service_changed` ("Status changed", between two unreachable statuses, warning), `latency_changed` (info). Also `new_host` and `host_removed` (warning) | Yes |
| TCP probe (`--probe tcp`) | `core/portscan.py:tcp_probe` | Feeds the same host status, so the same changes | Yes |
| Reverse DNS (`--resolve`) | `utils/helpers.py` (`HostnameCache`) | `hostname_changed` (info). Also used to detect `ip_changed` (warning) | Yes |
| HTTP(S) checks (`--http-check`) | `core/httpcheck.py` | `http_failing` (critical), `http_status_changed` (warning), `http_recovered` (info) | Yes |
| MAC and vendor (`--mac`) | `core/neighbours.py` | `mac_changed` (warning). Also used to detect `ip_changed`. The vendor comes from the MAC, so it isn't compared separately | Yes |
| SNMP (`--snmp`) | `core/snmp/` | `device_rebooted`, `interface_down`, `snmp_failing` (warning). `interface_up`, `snmp_recovered` (info) | Yes |
| Port checks (`--scan-ports`) | `core/portscan.py:scan_ports` | `port_opened` (warning), `port_closed` (info), for ports both scans probed | Yes, since [#198](https://github.com/sameeralam3127/ipmg/issues/198) |
| Wake-on-LAN (`ipmg wake`) | `core/wake.py` | n/a: an action | Exempt |
| Discovery (`--discover`) | `core/discovery.py` | n/a: chooses targets | Exempt |
| Health policy (`--fail-on-down`, `--min-active`) | `core/health.py` | n/a: a pass/fail gate over results | Exempt |
| Availability and SLA | `core/availability.py` | n/a: figures derived from history that host checks already recorded | Exempt |

### SNMP, the worked example

SNMP ([#62](https://github.com/sameeralam3127/ipmg/issues/62), added in
[#130](https://github.com/sameeralam3127/ipmg/pull/130)) shows the rule
in full:

1. **Snapshot:** `SnmpSnapshot`, with its interfaces as
   `InterfaceSnapshot`s, loaded by `Database.snmp_snapshot` and passed to
   `compare_snapshots` as `baseline_snmp` and `current_snmp`.
2. **Change types:** `DEVICE_REBOOTED`, `INTERFACE_DOWN` and `SNMP_FAILING`
   are warnings. `INTERFACE_UP` and `SNMP_RECOVERED` are info. Each one has
   a severity and a label.
3. **Tests:** `tests/test_snmp_scan.py` covers each change, including the
   edge case that matters most.

It also keeps changes to things both scans saw. A device polled only once
has nothing to compare, and the same goes for an interface present in only
one poll or one that is switched off. The 32-bit `sysUpTime` counter wraps
to zero every 497 days, so a lower uptime after the wrap isn't reported as
a reboot (`UPTIME_WRAP_S`, tested by
`test_the_497_day_wrap_is_not_a_reboot`).

## Alternatives considered

- **No rule.** Leave it to each change. This is what produced the port
  checks gap: a check gets stored and shown, and nobody notices it never
  reaches `ipmg diff`. Every check like that weakens the one thing IPMG
  claims to do.
- **A rule for new checks only.** Easier, since nothing existing has to
  change. But it would leave port checks broken for good and make the audit
  table above pointless. One rule for every check, with a follow-up issue
  for each gap, costs one issue today.
- **Report changes in every stored column.** Compare whatever history
  holds, without a per-check design. This makes noise: a vendor string or
  a latency value changes all the time without meaning anything.
  Severities, thresholds and "both scans checked it" need a decision per
  check.

## Consequences

- Port checks needed `port_opened` and `port_closed` change types to
  comply. [#198](https://github.com/sameeralam3127/ipmg/issues/198) added
  them, so every check IPMG has today now complies.
- A new check costs more: a snapshot, change types and tests, not just a
  report column. That cost is the point. A check that can't say what
  changed should say why it's exempt.
- Feature requests and pull requests ask the question up front. The
  feature-request form and the pull request template have a "Feeds change
  detection" item, and [CONTRIBUTING.md](../../.github/CONTRIBUTING.md) and
  the "Extension points" in [ARCHITECTURE.md](../ARCHITECTURE.md) link
  here.
- Every change type reaches `--compare`, `ipmg diff`, notifications and the
  Changes page through `ScanDiff`, so a compliant check gets all of them
  without extra work.
