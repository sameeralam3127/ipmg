"""Argument parsers for every IPMG command."""

from __future__ import annotations

import argparse

from ipmg import __version__
from ipmg.cli.completion import SHELLS
from ipmg.cli.config import add_config_arguments, config_help
from ipmg.cli.envfile import add_env_file_argument
from ipmg.core.discovery import DISCOVERY_FAMILIES
from ipmg.core.engine import DEFAULT_DNS_TIMEOUT_S, PROBE_METHODS
from ipmg.core.httpcheck import DEFAULT_EXPECT, DEFAULT_HTTP_TIMEOUT_S, HTTP_METHODS, parse_expect
from ipmg.core.portscan import DEFAULT_PORTS, parse_port_list
from ipmg.core.wake import DEFAULT_BROADCAST, DEFAULT_PORT as DEFAULT_WAKE_PORT
from ipmg.infrastructure.file_io import DEFAULT_INPUT_FILE
from ipmg.infrastructure.incremental import (
    DEFAULT_AUTOSAVE_S,
    MAX_AUTOSAVE_S,
    MIN_AUTOSAVE_S,
    REPORT_FORMATS,
)
from ipmg.infrastructure.notify import (
    DEFAULT_NOTIFY_SEVERITY,
    ENV_EMAIL,
    ENV_SLACK,
    ENV_SMTP_PASSWORD,
    ENV_TEAMS,
    ENV_WEBHOOK,
    NOTIFY_SEVERITIES,
    SMTP_SECURITY,
)
from ipmg.infrastructure.retention import parse_age
from ipmg.reporting.diff_report import DIFF_FORMATS
from ipmg.reporting.live import DEFAULT_REFRESH_S, MAX_REFRESH_S, MIN_REFRESH_S
from ipmg.reporting.metrics import DEFAULT_MAX_SOURCES
from ipmg.services import snmp_settings as snmp_defaults

PROG = "IPMG - IP Management & Ping Monitoring Tool"

#: Subcommands, named here so an argument error can point at them. argparse
#: prints the epilog on --help but never on an error, which is exactly when
#: someone who typed an unknown flag needs to see them.
COMMANDS_HINT = (
    "Commands: 'ipmg web' (IPMG Web, the browser UI), 'ipmg history' (stored scans; "
    "'ipmg history prune' deletes old ones), 'ipmg diff' (compare two scans), "
    "'ipmg wake' (Wake-on-LAN), 'ipmg completion' (shell tab completion)."
)


class ScanParser(argparse.ArgumentParser):
    """Argument parser that mentions the subcommands when a flag misses."""

    def error(self, message: str):  # pragma: no cover - exercised via parse_args
        if "unrecognized arguments" in message:
            message = f"{message}\n\n{COMMANDS_HINT}"
        super().error(message)


def _port_list(value: str) -> tuple:
    try:
        return parse_port_list(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def _positive_int(value: str) -> int:
    try:
        number = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid whole number: {value!r}") from None
    if number < 1:
        raise argparse.ArgumentTypeError(f"must be at least 1: {value}")
    return number


def _age(value: str):
    try:
        return parse_age(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def _udp_port(value: str) -> int:
    port = _positive_int(value)
    if port > 65535:
        raise argparse.ArgumentTypeError(f"invalid port {value!r}: use 1-65535")
    return port


def _retries(value: str) -> int:
    try:
        retries = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid retry count {value!r}") from None
    if not 0 <= retries <= snmp_defaults.MAX_RETRIES:
        raise argparse.ArgumentTypeError(
            f"invalid retry count {value!r}: use 0-{snmp_defaults.MAX_RETRIES}"
        )
    return retries


def _status_ranges(value: str) -> str:
    try:
        parse_expect(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc
    return value


def _percent(value: str) -> float:
    try:
        percent = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid percentage: {value!r}") from None
    if not 0 <= percent <= 100:
        raise argparse.ArgumentTypeError(f"percentage out of range (0-100): {value}")
    return percent


def _add_snmp_arguments(parser: argparse.ArgumentParser) -> None:
    snmp = parser.add_argument_group(
        "SNMP polling",
        "Ask the hosts that answered for their name, uptime, and interfaces. Credentials "
        f"come from {snmp_defaults.ENV_COMMUNITY} (v2c; default: "
        f"{snmp_defaults.DEFAULT_COMMUNITY}) or {snmp_defaults.ENV_USER}, "
        f"{snmp_defaults.ENV_AUTH_KEY}, and {snmp_defaults.ENV_PRIV_KEY} (v3), or the "
        f"[{snmp_defaults.CREDENTIALS_TABLE}] table of your config file; never from a flag.",
    )
    snmp.add_argument(
        "--snmp",
        action="store_true",
        help="Poll every host that answered over SNMP: name, description, uptime, and "
        "interfaces. Reboots, interfaces going down, and agents that stop answering are "
        "reported as changes.",
    )
    snmp.add_argument(
        "--snmp-version",
        choices=snmp_defaults.VERSIONS,
        default="2c",
        help="SNMP version (default: 2c). Version 3 encryption needs the snmp extra.",
    )
    snmp.add_argument(
        "--snmp-port",
        type=_udp_port,
        default=snmp_defaults.DEFAULT_PORT,
        metavar="PORT",
        help=f"Agent UDP port (default: {snmp_defaults.DEFAULT_PORT}).",
    )
    snmp.add_argument(
        "--snmp-timeout",
        type=float,
        default=snmp_defaults.DEFAULT_TIMEOUT_S,
        metavar="SECONDS",
        help=f"Seconds to wait for each answer (default: {snmp_defaults.DEFAULT_TIMEOUT_S:g}).",
    )
    snmp.add_argument(
        "--snmp-retries",
        type=_retries,
        default=snmp_defaults.DEFAULT_RETRIES,
        metavar="N",
        help=f"Times to resend an unanswered request (default: {snmp_defaults.DEFAULT_RETRIES}).",
    )
    snmp.add_argument(
        "--snmp-no-interfaces",
        action="store_true",
        help="Read only the system group, not the interface tables.",
    )


def _add_database_argument(parser) -> None:
    parser.add_argument(
        "--db",
        default=None,
        metavar="PATH",
        help="Scan history database file (default: ~/.ipmg/dashboard.db).",
    )


def _add_diff_threshold_arguments(parser: argparse.ArgumentParser) -> None:
    group = parser.add_argument_group("change detection thresholds")
    group.add_argument(
        "--latency-threshold",
        type=float,
        default=5.0,
        metavar="MS",
        help="Minimum latency delta in milliseconds before it is reported (default: 5).",
    )
    group.add_argument(
        "--latency-pct",
        type=float,
        default=25.0,
        metavar="PERCENT",
        help="Minimum relative latency change before it is reported (default: 25).",
    )


def _add_diff_export_arguments(parser) -> None:
    parser.add_argument(
        "--diff-formats",
        nargs="+",
        default=[],
        choices=list(DIFF_FORMATS),
        metavar="FORMAT",
        help=f"Export the change summary as {', '.join(DIFF_FORMATS)}.",
    )
    parser.add_argument(
        "--diff-output",
        default="changes",
        metavar="BASENAME",
        help="Base filename for exported change summaries (default: changes).",
    )


def _add_notify_arguments(parser: argparse.ArgumentParser) -> None:
    group = parser.add_argument_group(
        "change notifications",
        "Send the change report when a comparison finds changes. Each URL flag may be "
        "given without a value to read it from its environment variable, which keeps "
        "webhook secrets out of the process list and your crontab.",
    )
    group.add_argument(
        "--notify-webhook",
        nargs="?",
        const="",
        default=None,
        metavar="URL",
        help=f"POST the change report as JSON to URL (or ${ENV_WEBHOOK}).",
    )
    group.add_argument(
        "--notify-slack",
        nargs="?",
        const="",
        default=None,
        metavar="URL",
        help=f"Post the changes to a Slack incoming webhook (or ${ENV_SLACK}).",
    )
    group.add_argument(
        "--notify-teams",
        nargs="?",
        const="",
        default=None,
        metavar="URL",
        help=f"Post the changes to a Microsoft Teams Workflows webhook (or ${ENV_TEAMS}).",
    )
    group.add_argument(
        "--notify-email",
        nargs="*",
        default=None,
        metavar="ADDRESS",
        help=(
            "Email the change report to these addresses "
            f"(or the comma-separated ${ENV_EMAIL}). Needs --smtp-host."
        ),
    )
    group.add_argument(
        "--notify-severity",
        choices=NOTIFY_SEVERITIES,
        default=DEFAULT_NOTIFY_SEVERITY,
        help=(
            "Only notify when a change is at least this severe "
            f"(default: {DEFAULT_NOTIFY_SEVERITY})."
        ),
    )
    group.add_argument(
        "--smtp-host",
        metavar="HOST",
        help="Mail server for --notify-email (or $IPMG_SMTP_HOST).",
    )
    group.add_argument(
        "--smtp-port",
        type=int,
        metavar="PORT",
        help="Mail server port (or $IPMG_SMTP_PORT; default: 587, 465 with ssl, 25 with none).",
    )
    group.add_argument(
        "--smtp-security",
        choices=SMTP_SECURITY,
        help="How to encrypt the mail connection (or $IPMG_SMTP_SECURITY; default: starttls).",
    )
    group.add_argument(
        "--smtp-user",
        metavar="USER",
        help=f"Mail server login (or $IPMG_SMTP_USER). The password is read from ${ENV_SMTP_PASSWORD}.",
    )
    group.add_argument(
        "--smtp-from",
        metavar="ADDRESS",
        help="Sender address (or $IPMG_SMTP_FROM; default: the login, else ipmg@<this host>).",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = ScanParser(
        prog="ipmg",
        description=PROG,
        epilog=f"{COMMANDS_HINT}\n\n{config_help()}",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"{PROG} {__version__}",
    )
    # No default here, so the scan service can tell "no --input given" (use the
    # sample file) apart from an explicit file name that does not exist (error).
    # "extend" rather than "store": repeating the flag adds sources instead of
    # replacing them, so a shell alias carrying --input can still be added to.
    parser.add_argument(
        "--input",
        action="extend",
        nargs="+",
        default=None,
        metavar="TARGETS",
        help=(
            "One or more IPs, CIDR blocks, ranges, or target files "
            "(.txt, .list, .csv, .json, .xls, .xlsx). Every source is merged and "
            "de-duplicated, and the flag may be repeated. Without --input or "
            f"--discover, {DEFAULT_INPUT_FILE} is used and created with sample "
            "targets if it does not exist."
        ),
    )
    parser.add_argument(
        "--output",
        default="results",
        metavar="PREFIX",
        help="Report file name prefix; the timestamp is appended (default: results).",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=2,
        metavar="SECONDS",
        help="Seconds to wait for a reply from each host (default: 2).",
    )
    parser.add_argument(
        "--count",
        type=int,
        default=1,
        metavar="N",
        help="Pings per host; raise it on a lossy link (default: 1).",
    )
    parser.add_argument(
        "--threads",
        type=int,
        default=50,
        metavar="N",
        help="How many hosts to probe at once (default: 50).",
    )
    # No default here either: the scan service needs to tell "no --formats
    # given" (write xlsx, unless stdout is carrying the results) apart from an
    # explicit choice, which always stands.
    parser.add_argument(
        "--formats",
        nargs="+",
        default=None,
        choices=list(REPORT_FORMATS),
        metavar="FORMAT",
        help=(
            f"One or more report formats: {', '.join(REPORT_FORMATS)} (default: xlsx, "
            "or no report file at all with --json or --jsonl)."
        ),
    )
    parser.add_argument(
        "--discover",
        nargs="?",
        const="ipv4",
        default=None,
        choices=DISCOVERY_FAMILIES,
        metavar="FAMILY",
        help=(
            "Scan this machine's networks instead of --input: ipv4 (the default) "
            "sweeps the local /24, ipv6 finds hosts on the local links through "
            "neighbour discovery, all does both."
        ),
    )
    parser.add_argument(
        "--resolve",
        action="store_true",
        help="Look up each host's name with a reverse DNS (PTR) query.",
    )
    parser.add_argument(
        "--mac",
        action="store_true",
        help=(
            "Add each responding host's MAC address and its vendor, read from this "
            "machine's ARP/neighbour table (hosts on the local network only)."
        ),
    )
    parser.add_argument(
        "--dns-cache-ttl",
        type=int,
        default=300,
        metavar="SECONDS",
        help="Cache reverse DNS results for this many seconds (default: 300).",
    )
    parser.add_argument(
        "--dns-timeout",
        type=float,
        default=DEFAULT_DNS_TIMEOUT_S,
        metavar="SECONDS",
        help=(
            "Record a host as Unresolvable when its reverse DNS lookup takes longer "
            f"(default: {DEFAULT_DNS_TIMEOUT_S:g}, range 0.1-60)."
        ),
    )
    parser.add_argument(
        "--resolve-active-only",
        action="store_true",
        help="With --resolve, only look up hosts that answered the probe.",
    )
    parser.add_argument(
        "--interval",
        type=int,
        metavar="MINUTES",
        help="Repeat the whole scan every N minutes until interrupted.",
    )
    parser.add_argument("--verbose", action="store_true", help="Debug logging.")

    # People reach for a flag before a subcommand, so accept both spellings
    # rather than answering "unrecognized arguments: --web".
    parser.add_argument(
        "--web",
        action="store_true",
        help="Start IPMG Web, the local browser UI (same as 'ipmg web').",
    )

    checks = parser.add_argument_group("exit status (for cron and monitoring)")
    checks.add_argument(
        "--fail-on-down",
        action="store_true",
        help="Exit with status 3 if any target is not Active. Reports are still written.",
    )
    checks.add_argument(
        "--min-active",
        type=_percent,
        default=None,
        metavar="PERCENT",
        help="Exit with status 3 if fewer than PERCENT of the targets are Active (0-100).",
    )

    ports_group = parser.add_argument_group("TCP checks")
    ports_group.add_argument(
        "--probe",
        choices=PROBE_METHODS,
        default="icmp",
        help=(
            "How to tell a host is up: icmp (ping, the default), tcp (a connection to "
            "any of --ports, accepted or refused), or icmp,tcp (TCP only for hosts that "
            "did not answer the ping, for hosts that block ICMP)."
        ),
    )
    ports_group.add_argument(
        "--scan-ports",
        action="store_true",
        help="List which of --ports are open on every host that is up (off by default).",
    )
    ports_group.add_argument(
        "--ports",
        type=_port_list,
        default=DEFAULT_PORTS,
        metavar="PORTS",
        help=(
            "Comma-separated TCP ports for --scan-ports and --probe tcp "
            f"(default: {','.join(str(p) for p in DEFAULT_PORTS)})."
        ),
    )
    ports_group.add_argument(
        "--port-timeout",
        type=float,
        default=1.0,
        metavar="SECONDS",
        help="Connect timeout per port, for --scan-ports and --probe tcp (default: 1).",
    )

    http = parser.add_argument_group(
        "HTTP checks",
        "Check that a service works, not only that its host answers. Without --input or "
        "--discover, only the URLs are checked.",
    )
    http.add_argument(
        "--http-check",
        action="extend",
        nargs="+",
        default=None,
        metavar="URL",
        help="Request each URL and record its status, response time, and why it failed.",
    )
    http.add_argument(
        "--http-timeout",
        type=float,
        default=DEFAULT_HTTP_TIMEOUT_S,
        metavar="SECONDS",
        help=f"Seconds per check, redirects included (default: {DEFAULT_HTTP_TIMEOUT_S:g}).",
    )
    http.add_argument(
        "--http-expect",
        type=_status_ranges,
        default=DEFAULT_EXPECT,
        metavar="CODES",
        help=f"Status codes that pass, such as 200-299,401 (default: {DEFAULT_EXPECT}).",
    )
    http.add_argument(
        "--http-method",
        choices=HTTP_METHODS,
        default="GET",
        help="Request method (default: GET).",
    )
    http.add_argument(
        "--http-no-redirects",
        action="store_true",
        help="Do not follow redirects; the redirect's own status is checked.",
    )
    http.add_argument(
        "--http-insecure",
        action="store_true",
        help="Do not verify TLS certificates (for self-signed lab hosts; not recommended).",
    )

    _add_snmp_arguments(parser)

    reports = parser.add_argument_group("report writing")
    reports.add_argument(
        "--no-incremental",
        action="store_true",
        help="Only write the report once the scan has finished.",
    )
    reports.add_argument(
        "--autosave",
        type=float,
        default=DEFAULT_AUTOSAVE_S,
        metavar="SECONDS",
        help=(
            "How often a running scan re-saves the xlsx, json, and md reports "
            f"(default: {DEFAULT_AUTOSAVE_S:g}, range: {MIN_AUTOSAVE_S:g}-{MAX_AUTOSAVE_S:g}). "
            "csv and jsonl are written per host regardless."
        ),
    )
    reports.add_argument(
        "--keep-reports",
        type=_positive_int,
        default=None,
        metavar="N",
        help=(
            "After writing this scan's reports, delete all but the N newest report "
            "files of each format named after --output (off by default)."
        ),
    )
    reports.add_argument(
        "--resume",
        nargs="?",
        const="",
        default=None,
        metavar="REPORT",
        help=(
            "Finish an interrupted scan: skip the hosts its report already holds and "
            "complete that report. REPORT is its jsonl, csv, json, or xlsx file "
            "(default: the newest report named after --output)."
        ),
    )

    machine = parser.add_argument_group("machine-readable output")
    stdout_group = machine.add_mutually_exclusive_group()
    stdout_group.add_argument(
        "--json",
        action="store_true",
        help=(
            "Print the finished scan to stdout as a JSON array, with the human "
            "output on stderr, for piping into jq or a script."
        ),
    )
    stdout_group.add_argument(
        "--jsonl",
        action="store_true",
        help=(
            "Stream one JSON object per host to stdout as each probe finishes, "
            "with the human output on stderr."
        ),
    )

    live = parser.add_argument_group("live output")
    live.add_argument(
        "--stream",
        action="store_true",
        help="Print each host that answers as soon as its probe finishes.",
    )
    live.add_argument(
        "--stream-all",
        action="store_true",
        help="Stream every result, including hosts that did not answer (implies --stream).",
    )
    live.add_argument(
        "--stream-refresh",
        type=float,
        default=DEFAULT_REFRESH_S,
        metavar="SECONDS",
        help=(
            "Seconds between progress-bar redraws while streaming "
            f"(default: {DEFAULT_REFRESH_S}, range {MIN_REFRESH_S}-{MAX_REFRESH_S})."
        ),
    )

    history = parser.add_argument_group("scan history")
    history.add_argument(
        "--no-history",
        dest="history",
        action="store_false",
        help="Do not store this scan in the local history database.",
    )
    history.add_argument(
        "--compare",
        action="store_true",
        help=(
            "Compare this scan against the previous one and print a change report "
            "(implied by any --notify-* flag)."
        ),
    )
    history.add_argument(
        "--compare-any-source",
        action="store_true",
        help="Compare against the previous scan even if it used a different target source.",
    )
    history.add_argument(
        "--keep-scans",
        type=_positive_int,
        default=None,
        metavar="N",
        help=(
            "After storing this scan, delete all but the N newest stored scans of its "
            "source (off by default)."
        ),
    )
    _add_database_argument(history)
    _add_diff_export_arguments(history)
    _add_diff_threshold_arguments(parser)
    add_config_arguments(parser)
    _add_notify_arguments(parser)
    parser.set_defaults(history=True)
    add_env_file_argument(parser)
    return parser


def build_web_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        "ipmg web",
        description="Start IPMG Web, the local browser UI.",
    )
    where = parser.add_mutually_exclusive_group()
    where.add_argument(
        "--host",
        default=None,
        help="Interface to bind (default: 127.0.0.1, this machine only).",
    )
    where.add_argument(
        "--lan",
        action="store_true",
        help=(
            "Let other machines open IPMG Web: listen on every interface (as --host "
            "0.0.0.0) and print the link with this machine's network address."
        ),
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8080,
        help="Port to listen on (default: 8080).",
    )
    parser.add_argument(
        "--open-firewall",
        action="store_true",
        help=(
            "Open the port in firewalld or ufw while IPMG Web runs, and close it again "
            "when it stops (needs root; implies --lan)."
        ),
    )
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="Do not open IPMG Web in a browser automatically.",
    )
    parser.add_argument(
        "--max-scans",
        type=int,
        default=2,
        metavar="N",
        help=(
            "Run at most N scans at once; starting another is refused until one "
            "finishes (default: 2)."
        ),
    )
    parser.add_argument(
        "--metrics",
        action="store_true",
        help=(
            "Serve Prometheus metrics at /metrics for the latest completed scan of "
            "each source (off by default; needs the access token)."
        ),
    )
    parser.add_argument(
        "--metrics-sources",
        type=int,
        default=DEFAULT_MAX_SOURCES,
        metavar="N",
        help=(
            "Export only the N most recently scanned sources, which bounds the "
            f"number of series (default: {DEFAULT_MAX_SOURCES})."
        ),
    )
    _add_database_argument(parser)
    parser.add_argument("--verbose", action="store_true")
    add_env_file_argument(parser)
    return parser


def build_history_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        "ipmg history",
        description=(
            "List scans stored in the local history database. "
            "'ipmg history prune' deletes old ones."
        ),
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=20,
        help="Maximum number of scans to list (default: 20).",
    )
    parser.add_argument(
        "--source",
        default=None,
        help="Only list scans from this target source (input file or 'auto-discovery').",
    )
    _add_database_argument(parser)
    parser.add_argument("--verbose", action="store_true")
    add_env_file_argument(parser)
    return parser


def build_prune_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        "ipmg history prune",
        description=(
            "Delete old scans from the history database. Each source keeps its own "
            "history: a scan is kept when it is one of the --keep newest of its source, "
            "or newer than --older-than. With both, only scans neither rule keeps are "
            "deleted. Running scans are never deleted."
        ),
    )
    parser.add_argument(
        "--keep",
        type=int,
        default=None,
        metavar="N",
        help="Keep the N newest scans of each source.",
    )
    parser.add_argument(
        "--older-than",
        type=_age,
        default=None,
        metavar="AGE",
        help="Delete scans older than AGE: a number with s, m, h, d, or w, such as 30d.",
    )
    parser.add_argument(
        "--source",
        default=None,
        help="Only prune scans from this target source.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show what would be deleted, and delete nothing.",
    )
    parser.add_argument(
        "--vacuum",
        action="store_true",
        help="Afterwards, compact the database file to give the freed space back.",
    )
    _add_database_argument(parser)
    parser.add_argument("--verbose", action="store_true")
    add_env_file_argument(parser)
    return parser


def build_wake_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        "ipmg wake",
        description=(
            "Wake hosts with a Wake-on-LAN magic packet. The host must have "
            "Wake-on-LAN enabled and be reachable by the broadcast: on this network "
            "segment, or behind a router that forwards a directed broadcast."
        ),
    )
    parser.add_argument(
        "macs",
        nargs="+",
        metavar="MAC",
        help="MAC address: AA:BB:CC:DD:EE:FF, AA-BB-CC-DD-EE-FF, or AABBCCDDEEFF.",
    )
    parser.add_argument(
        "--broadcast",
        default=DEFAULT_BROADCAST,
        metavar="ADDRESS",
        help=(
            f"IPv4 broadcast address to send to (default: {DEFAULT_BROADCAST}); a "
            "directed broadcast such as 192.168.1.255 reaches another subnet."
        ),
    )
    parser.add_argument(
        "--port",
        type=int,
        default=DEFAULT_WAKE_PORT,
        help=f"UDP port (default: {DEFAULT_WAKE_PORT}; 7 is the other common choice).",
    )
    parser.add_argument("--verbose", action="store_true")
    add_env_file_argument(parser)
    return parser


def build_completion_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        "ipmg completion",
        description=(
            "Print a tab-completion script for your shell. It completes commands, flags, "
            "their choices, and file names."
        ),
        epilog=(
            'bash: eval "$(ipmg completion bash)" in ~/.bashrc. '
            'zsh: eval "$(ipmg completion zsh)" in ~/.zshrc, after compinit. '
            "fish: ipmg completion fish > ~/.config/fish/completions/ipmg.fish. "
            "PowerShell: ipmg completion powershell | Out-String | Invoke-Expression in $PROFILE."
        ),
    )
    parser.add_argument("shell", choices=SHELLS, help="The shell to complete for.")
    return parser


def build_diff_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        "ipmg diff",
        description=(
            "Compare two stored scans and report new hosts, offline hosts, "
            "IP/hostname changes, latency shifts, and service changes."
        ),
    )
    parser.add_argument(
        "scans",
        nargs="*",
        type=int,
        metavar="SCAN_ID",
        help=(
            "No id compares the two most recent scans; one id compares it against "
            "the scan before it; two ids compare BASELINE against TARGET."
        ),
    )
    parser.add_argument(
        "--source",
        default=None,
        help="Restrict automatic baseline selection to this target source.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        metavar="N",
        help="Only print the first N changes (exports always contain every change).",
    )
    parser.add_argument(
        "--fail-on-change",
        action="store_true",
        help="Exit with status 2 when any change is detected (useful in CI).",
    )
    _add_database_argument(parser)
    _add_diff_export_arguments(parser)
    _add_diff_threshold_arguments(parser)
    _add_notify_arguments(parser)
    parser.add_argument("--verbose", action="store_true")
    add_env_file_argument(parser)
    return parser
