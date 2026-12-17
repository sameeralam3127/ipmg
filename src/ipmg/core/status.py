"""The status a scan gives each host: one typed definition for every layer."""

from __future__ import annotations

from enum import Enum


class HostStatus(str, Enum):
    """What probing a host found.

    Each value is the exact text reports, the API, and the history database
    have always used, so a member compares, serializes, and stores as that
    text: ``HostStatus.ACTIVE == "Active"``.
    """

    #: The host answered.
    ACTIVE = "Active"
    #: No answer before the timeout.
    TIMEOUT = "Timeout"
    #: The probe finished without an answer, and without a timeout or a router's verdict.
    INACTIVE = "Inactive"
    #: A router said there is no route to the host.
    UNREACHABLE = "Unreachable"
    #: The target is not an IP address, so nothing was probed.
    INVALID_IP = "Invalid IP"
    #: The probe itself failed.
    ERROR = "Error"

    # Python 3.11 made str() and format() of a mixed-in enum give the member
    # name ("HostStatus.ACTIVE"). A status prints as its value on every version.
    def __str__(self) -> str:
        return self.value

    def __format__(self, format_spec: str) -> str:
        return format(self.value, format_spec)


#: Statuses that mean the host answered the probe.
REACHABLE_STATUSES: frozenset[HostStatus] = frozenset({HostStatus.ACTIVE})
