from ipmg.core.diff import (
    ChangeType,
    DiffOptions,
    HostSnapshot,
    ScanRef,
    Severity,
    compare_snapshots,
)


def snap(ip, status="Active", latency=1.0, hostname=""):
    return HostSnapshot(ip=ip, status=status, latency=latency, hostname=hostname)


def types(diff):
    return {change.type for change in diff.changes}


def only(diff, change_type):
    matches = diff.of_type(change_type)
    assert len(matches) == 1, f"expected exactly one {change_type}, got {matches}"
    return matches[0]


def test_detects_new_and_removed_hosts():
    diff = compare_snapshots([snap("10.0.0.1")], [snap("10.0.0.1"), snap("10.0.0.2")])

    assert only(diff, ChangeType.NEW_HOST).ip == "10.0.0.2"
    assert diff.baseline_hosts == 1
    assert diff.current_hosts == 2
    assert diff.compared_hosts == 1

    reverse = compare_snapshots([snap("10.0.0.1"), snap("10.0.0.2")], [snap("10.0.0.1")])
    assert only(reverse, ChangeType.HOST_REMOVED).ip == "10.0.0.2"


def test_detects_offline_and_recovered_hosts():
    diff = compare_snapshots(
        [snap("10.0.0.1"), snap("10.0.0.2", status="Timeout", latency=None)],
        [snap("10.0.0.1", status="Timeout", latency=None), snap("10.0.0.2")],
    )

    offline = only(diff, ChangeType.HOST_OFFLINE)
    assert (offline.ip, offline.previous, offline.current) == ("10.0.0.1", "Active", "Timeout")
    assert offline.severity is Severity.CRITICAL

    assert only(diff, ChangeType.HOST_ONLINE).ip == "10.0.0.2"


def test_status_change_between_unreachable_states_is_a_service_change():
    diff = compare_snapshots(
        [snap("10.0.0.1", status="Timeout", latency=None)],
        [snap("10.0.0.1", status="Unreachable", latency=None)],
    )

    change = only(diff, ChangeType.SERVICE_CHANGED)
    assert (change.previous, change.current) == ("Timeout", "Unreachable")
    assert ChangeType.HOST_OFFLINE not in types(diff)
    # Only the display text was renamed; exports keep the original key.
    assert change.label == "Status changed"
    assert change.to_dict()["type"] == "service_changed"


def test_detects_hostname_change_but_ignores_first_resolution():
    diff = compare_snapshots(
        [snap("10.0.0.1", hostname="old.local"), snap("10.0.0.2")],
        [snap("10.0.0.1", hostname="new.local"), snap("10.0.0.2", hostname="fresh.local")],
    )

    change = only(diff, ChangeType.HOSTNAME_CHANGED)
    assert (change.ip, change.previous, change.current) == ("10.0.0.1", "old.local", "new.local")


def test_first_hostname_resolution_reported_when_requested():
    diff = compare_snapshots(
        [snap("10.0.0.2")],
        [snap("10.0.0.2", hostname="fresh.local")],
        options=DiffOptions(include_unresolved_hostnames=True),
    )

    change = only(diff, ChangeType.HOSTNAME_CHANGED)
    assert (change.previous, change.current) == ("(none)", "fresh.local")


def test_hostname_moving_to_another_ip_is_an_ip_change():
    diff = compare_snapshots(
        [snap("10.0.0.1", hostname="printer.local")],
        [snap("10.0.0.9", hostname="printer.local")],
    )

    change = only(diff, ChangeType.IP_CHANGED)
    assert (change.previous, change.current) == ("10.0.0.1", "10.0.0.9")
    # The move replaces the new-host/removed-host pair rather than duplicating it.
    assert types(diff) == {ChangeType.IP_CHANGED}


def test_latency_change_requires_both_thresholds():
    options = DiffOptions(latency_abs_ms=5.0, latency_pct=25.0)

    # +4 ms is above 25% but below the 5 ms floor.
    quiet = compare_snapshots(
        [snap("10.0.0.1", latency=10.0)], [snap("10.0.0.1", latency=14.0)], options=options
    )
    assert not quiet.has_changes

    # +6 ms on a 200 ms link is only 3%.
    also_quiet = compare_snapshots(
        [snap("10.0.0.1", latency=200.0)], [snap("10.0.0.1", latency=206.0)], options=options
    )
    assert not also_quiet.has_changes

    loud = compare_snapshots(
        [snap("10.0.0.1", latency=10.0)], [snap("10.0.0.1", latency=40.0)], options=options
    )
    change = only(loud, ChangeType.LATENCY_CHANGED)
    assert change.delta == 30.0
    assert change.severity is Severity.INFO


def test_latency_ignored_when_host_is_not_reachable():
    diff = compare_snapshots(
        [snap("10.0.0.1", latency=10.0)],
        [snap("10.0.0.1", status="Timeout", latency=999.0)],
    )

    assert types(diff) == {ChangeType.HOST_OFFLINE}


def test_identical_scans_produce_no_changes():
    hosts = [snap("10.0.0.1", hostname="a.local"), snap("10.0.0.2", status="Timeout", latency=None)]
    diff = compare_snapshots(hosts, list(hosts))

    assert not diff.has_changes
    assert diff.unchanged_hosts == 2


def test_changes_are_sorted_by_severity():
    diff = compare_snapshots(
        [snap("10.0.0.1"), snap("10.0.0.5", latency=10.0)],
        [
            snap("10.0.0.1", status="Timeout", latency=None),
            snap("10.0.0.5", latency=90.0),
            snap("10.0.0.7"),
        ],
    )

    severities = [change.severity for change in diff.changes]
    assert severities == sorted(
        severities, key=lambda s: ["critical", "warning", "info"].index(s.value)
    )


def test_duplicate_ips_use_the_latest_observation():
    diff = compare_snapshots(
        [snap("10.0.0.1")],
        [snap("10.0.0.1"), snap("10.0.0.1", status="Timeout", latency=None)],
    )

    assert only(diff, ChangeType.HOST_OFFLINE).ip == "10.0.0.1"


def test_to_dict_is_json_ready():
    diff = compare_snapshots(
        [snap("10.0.0.1")],
        [snap("10.0.0.1", status="Timeout", latency=None), snap("10.0.0.2")],
        baseline_ref=ScanRef(id=1, started_at="2026-07-26 10:00:00", source="targets.csv"),
        current_ref=ScanRef(id=2, started_at="2026-07-26 11:00:00", source="targets.csv"),
    )
    payload = diff.to_dict()

    assert payload["baseline"]["id"] == 1
    assert payload["current"]["id"] == 2
    assert payload["summary"]["total_changes"] == 2
    assert payload["summary"]["counts"]["host_offline"] == 1
    assert payload["summary"]["severity_counts"]["critical"] == 1
    assert payload["changes"][0]["description"] == "Host offline: Active -> Timeout"


def test_empty_scans_compare_cleanly():
    diff = compare_snapshots([], [])

    assert not diff.has_changes
    assert diff.unchanged_hosts == 0
    assert diff.counts == {}


# ---------------------------------------------------------------- open ports


def ports(ip="10.0.0.1", open_=(), checked=(22, 80, 443), status="Active"):
    return HostSnapshot(ip=ip, status=status, latency=1.0, checked_ports=checked, open_ports=open_)


def port_changes(before, after):
    diff = compare_snapshots([before], [after])
    return [
        (change.type, change.describe(), change.severity)
        for change in diff.changes
        if change.type in (ChangeType.PORT_OPENED, ChangeType.PORT_CLOSED)
    ]


def test_a_port_that_opens_is_a_warning_and_one_that_closes_is_info():
    found = port_changes(ports(open_=(22, 80)), ports(open_=(80, 443)))

    assert found == [
        (ChangeType.PORT_OPENED, "Port opened: 443", Severity.WARNING),
        (ChangeType.PORT_CLOSED, "Port closed: was 22", Severity.INFO),
    ]


def test_each_port_is_its_own_change_in_port_order():
    found = port_changes(ports(open_=()), ports(open_=(443, 22)))

    assert [description for _, description, _ in found] == [
        "Port opened: 22",
        "Port opened: 443",
    ]


def test_ports_are_not_compared_when_a_scan_did_not_check_them():
    # A scan without --scan-ports, or a host that was down, checked nothing.
    assert port_changes(ports(open_=(22,)), ports(checked=())) == []
    assert port_changes(ports(checked=()), ports(open_=(22,))) == []


def test_a_host_going_offline_reports_no_closed_ports():
    diff = compare_snapshots([ports(open_=(22, 80))], [ports(status="Timeout", checked=())])

    assert types(diff) == {ChangeType.HOST_OFFLINE}


def test_only_ports_both_scans_checked_are_compared():
    # 3389 joined the --ports list and 22 left it: neither is a change.
    found = port_changes(
        ports(open_=(22, 80), checked=(22, 80, 443)),
        ports(open_=(443, 3389), checked=(80, 443, 3389)),
    )

    assert [description for _, description, _ in found] == [
        "Port opened: 443",
        "Port closed: was 80",
    ]


def test_unchanged_ports_are_not_a_change():
    assert compare_snapshots([ports(open_=(22,))], [ports(open_=(22,))]).changes == ()
