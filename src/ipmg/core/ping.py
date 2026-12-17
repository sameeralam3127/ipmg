"""ICMP probing via the system ``ping`` binary."""

from __future__ import annotations

import ipaddress
import platform
import re
import shutil
import subprocess  # nosec B404

from ipmg.core.status import HostStatus
from ipmg.exceptions import PingError

#: Platforms whose ``ping -W`` expects milliseconds instead of seconds.
#: OpenBSD and NetBSD are not here: their ``ping`` has no ``-W`` at all.
_MILLISECOND_TIMEOUT_SYSTEMS = frozenset({"darwin", "freebsd"})

_WINDOWS_LATENCY = re.compile(r"Average = (\d+)ms")
#: Localised Windows builds translate "Average", but every locale keeps the
#: Minimum/Maximum/Average order, so the last "= NNms" is still the average.
_WINDOWS_LATENCY_FALLBACK = re.compile(r"[=<]\s*(\d+)\s*ms")
#: iputils prints "rtt min/avg/max/mdev = ...", busybox (Alpine, OpenWrt)
#: prints "round-trip min/avg/max = ..." with no mdev field.
_POSIX_LATENCY = re.compile(r"min/avg/max(?:/[^\s=]+)?\s*=\s*[\d.]+/([\d.]+)/")

#: One echo reply line, "... time=0.077 ms" (POSIX) or "time=1ms"/"time<1ms"
#: (Windows), for output cut short before the summary was printed.
_REPLY_TIME = re.compile(r"time[=<]\s*([\d.]+)\s*ms", re.IGNORECASE)

#: Systems whose ``ping`` handles only IPv4; IPv6 needs the separate ``ping6``.
_PING6_SYSTEMS = frozenset({"darwin", "freebsd", "openbsd", "netbsd"})


def validate_ip(ip: str) -> bool:
    try:
        ipaddress.ip_address(ip)
        return True
    except ValueError:
        return False


def is_ipv6(ip: str) -> bool:
    try:
        return ipaddress.ip_address(ip).version == 6
    except ValueError:
        return False


def parse_latency(output: str, system: str | None = None) -> float | None:
    """Pull the average round-trip time out of a ping's summary line.

    The wording differs by ping implementation and by system language, so
    each platform gets a precise pattern plus a looser fallback.
    """
    system = (system or platform.system()).lower()

    if system == "windows":
        match = _WINDOWS_LATENCY.search(output)
        if match is None:
            # Non-English Windows: take the last "= NNms" instead.
            matches = _WINDOWS_LATENCY_FALLBACK.findall(output)
            return float(matches[-1]) if matches else None
        return float(match.group(1))

    match = _POSIX_LATENCY.search(output)
    return float(match.group(1)) if match else None


def build_ping_command(ip: str, timeout: int, count: int, system: str | None = None) -> list[str]:
    """Build the platform-specific ping argv.

    The timeout flag is not portable: Windows ``-w`` and macOS/FreeBSD ``-W``
    take milliseconds, while Linux ``-W`` takes seconds. Sending seconds
    everywhere made macOS wait 2 ms per host and report healthy hosts as timed
    out. OpenBSD and NetBSD have no ``-W``; giving them one made every probe
    fail with "illegal option", so they get their own ``-w``:

    * OpenBSD ``ping``/``ping6 -w``: seconds to wait after the last request.
    * NetBSD ``ping -w``: a deadline in seconds for the whole run, so it
      allows one second per extra probe (the default interval) on top.
    * NetBSD ``ping6 -x``: milliseconds to wait for each reply.

    Linux and Windows ``ping`` pick the address family from the address. macOS
    and the BSDs need ``ping6`` for IPv6 (on FreeBSD 13+ it is an alias of
    ``ping -6``). The macOS and FreeBSD ``ping6`` are given no reply timeout:
    on the older KAME-derived ``ping6`` that FreeBSD 12 shipped, ``-W`` means
    something else entirely, so :func:`ping_ip` ends them at the same deadline
    it gives every probe.
    """
    system = (system or platform.system()).lower()

    if system == "windows":
        return ["ping", "-n", str(count), "-w", str(timeout * 1000), ip]

    ipv6 = is_ipv6(ip)
    if system == "openbsd":
        return ["ping6" if ipv6 else "ping", "-c", str(count), "-w", str(timeout), ip]

    if system == "netbsd":
        if ipv6:
            return ["ping6", "-c", str(count), "-x", str(timeout * 1000), ip]
        return ["ping", "-c", str(count), "-w", str(timeout + count - 1), ip]

    if system in _PING6_SYSTEMS and ipv6:
        return ["ping6", "-c", str(count), ip]

    wait = timeout * 1000 if system in _MILLISECOND_TIMEOUT_SYSTEMS else timeout
    return ["ping", "-c", str(count), "-W", str(wait), ip]


#: How to install ping, keyed by the package manager that is present. Minimal
#: Ubuntu, RHEL, and SUSE images all ship without it, and "not available" on
#: its own leaves the operator guessing at the package name.
_PING_INSTALL_HINTS = (
    ("apt-get", "sudo apt-get install -y iputils-ping"),
    ("dnf", "sudo dnf install -y iputils"),
    ("yum", "sudo yum install -y iputils"),
    ("zypper", "sudo zypper install -y iputils"),
    ("pacman", "sudo pacman -S --noconfirm iputils"),
    ("apk", "sudo apk add iputils"),
)


def missing_ping_message() -> str:
    """Explain that ping is missing, and how to install it on this machine."""
    base = "The system 'ping' command is not available."

    if platform.system().lower() == "windows":  # pragma: no cover - platform specific
        return f"{base} Reinstall it from Windows optional features."

    for manager, hint in _PING_INSTALL_HINTS:
        if shutil.which(manager):
            return f"{base} Install it with: {hint}"
    return f"{base} Install your distribution's iputils package."


def _replies_before_deadline(output) -> float | None:
    """Average latency of the replies a ping printed before it was stopped.

    ``ping6`` on macOS waits about ten seconds for a missing reply, so a probe
    can reach the deadline after hearing back; its reply lines still count.
    """
    if isinstance(output, bytes):
        output = output.decode("utf-8", errors="replace")
    times = [float(value) for value in _REPLY_TIME.findall(output or "")]
    return sum(times) / len(times) if times else None


def ping_ip(ip: str, timeout: int, count: int) -> tuple[HostStatus, float | None]:
    if not validate_ip(ip):
        return HostStatus.INVALID_IP, None

    cmd = build_ping_command(ip, timeout, count)

    try:
        # Fixed argv list, no shell, and ip is validated before this call.
        result = subprocess.run(  # nosec B603
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout * count + 1,
        )

        latency = parse_latency(result.stdout)

        answered = result.returncode == 0
        if answered and latency is None and platform.system().lower() == "windows":
            # Windows ping also exits 0 when a router replies "Destination host
            # unreachable"; only a real echo reply prints round-trip times.
            answered = False

        if answered:
            return HostStatus.ACTIVE, latency

        output = result.stdout.lower()
        if "unreachable" in output:
            return HostStatus.UNREACHABLE, None
        if "timed out" in output:
            return HostStatus.TIMEOUT, None

        return HostStatus.INACTIVE, None

    except subprocess.TimeoutExpired as exc:
        latency = _replies_before_deadline(exc.stdout)
        if latency is not None:
            return HostStatus.ACTIVE, latency
        return HostStatus.TIMEOUT, None
    except FileNotFoundError as exc:
        raise PingError(missing_ping_message()) from exc
