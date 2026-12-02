"""What a notification says, and how each channel shows it.

One :class:`Notification` is built from a scan comparison (or from an alert
that a scan could not run), then rendered for Slack, Teams, and email. Every
channel says the same thing: the highest severity, a summary, the changes
grouped by severity, and which machine and IPMG version sent it.

Each renderer escapes the text it did not write (hostnames, sources, error
messages) for its own format: HTML for email, ``& < >`` for Slack mrkdwn,
and Markdown for Teams. Nothing here sends anything; delivery is
:mod:`ipmg.infrastructure.notify`.
"""

from __future__ import annotations

import html
import re
import socket
from dataclasses import dataclass
from typing import Any

from ipmg import __version__
from ipmg.core.diff import HostChange, ScanDiff, ScanRef, Severity

#: Changes listed in a Slack or Teams message; the rest are counted.
MAX_LISTED_CHANGES = 20

#: Slack rejects a section whose text is longer than this.
SLACK_SECTION_LIMIT = 3000
#: Slack's limit for a header block, and for a section field.
SLACK_HEADER_LIMIT = 150
SLACK_FIELD_LIMIT = 2000

#: The Slack attachment bar, and the Adaptive Card color, for each severity.
SLACK_COLORS: dict[Severity, str] = {
    Severity.CRITICAL: "#d1242f",
    Severity.WARNING: "#e16f24",
    Severity.INFO: "#0969da",
}
TEAMS_COLORS: dict[Severity, str] = {
    Severity.CRITICAL: "Attention",
    Severity.WARNING: "Warning",
    Severity.INFO: "Accent",
}

_SEVERITY_ORDER = (Severity.CRITICAL, Severity.WARNING, Severity.INFO)


# ------------------------------------------------------------------ model


@dataclass(frozen=True)
class ChangeLine:
    """One change, as ``IP (hostname) — Label: previous → current``."""

    host: str
    hostname: str
    label: str
    detail: str = ""

    @classmethod
    def of(cls, change: HostChange) -> ChangeLine:
        if change.previous is not None and change.current is not None:
            detail = f"{change.previous} → {change.current}"
        elif change.current is not None:
            detail = change.current
        elif change.previous is not None:
            detail = f"was {change.previous}"
        else:
            detail = ""
        return cls(change.ip, change.hostname, change.label, detail)

    @property
    def where(self) -> str:
        return f"{self.host} ({self.hostname})" if self.hostname else self.host

    @property
    def what(self) -> str:
        return f"{self.label}: {self.detail}" if self.detail else self.label

    def text(self) -> str:
        return f"{self.where} — {self.what}"


@dataclass(frozen=True)
class ChangeGroup:
    """The changes of one severity that a message lists."""

    severity: Severity
    lines: tuple[ChangeLine, ...]

    @property
    def heading(self) -> str:
        return f"{self.severity.value.capitalize()} ({len(self.lines)})"


@dataclass(frozen=True)
class Notification:
    """Everything a notification says, before any channel formats it."""

    #: ``3 network changes``, or an alert's own title.
    title: str
    #: The most serious change; an alert is critical.
    severity: Severity
    #: For a mail subject and a chat preview, severity first so rules can route it.
    subject: str
    #: ``1 critical, 1 warning, 1 info``, or an alert's message.
    summary: str
    facts: tuple[tuple[str, str], ...] = ()
    groups: tuple[ChangeGroup, ...] = ()
    #: Changes left out of a capped message.
    hidden: int = 0
    scanned_by: str = ""
    version: str = ""

    @property
    def footer(self) -> str:
        return f"IPMG {self.version} · scanned on {self.scanned_by}"


def scanned_by() -> str:
    """The machine that ran the scan, as the notification names it."""
    return socket.gethostname() or "unknown host"


def _plural(count: int, word: str) -> str:
    return f"{count} {word}{'' if count == 1 else 's'}"


def severity_breakdown(diff: ScanDiff) -> str:
    """``1 critical, 2 warning``: the changes counted by severity, most severe first."""
    counts = diff.severity_counts
    return ", ".join(
        f"{counts[severity.value]} {severity.value}"
        for severity in _SEVERITY_ORDER
        if counts.get(severity.value)
    )


def highest_severity(diff: ScanDiff) -> Severity:
    """The most serious change in ``diff``; info when there is none."""
    present = {change.severity for change in diff.changes}
    return next((severity for severity in _SEVERITY_ORDER if severity in present), Severity.INFO)


def _scan(ref: ScanRef) -> str:
    """``#12 · 2026-09-27 10:00:00``: the scan, without its source (shown once)."""
    parts = [f"#{ref.id}" if ref.id is not None else ref.label or "scan"]
    if ref.started_at:
        parts.append(ref.started_at)
    return " · ".join(parts)


def _source(diff: ScanDiff) -> str:
    before, after = diff.baseline.source, diff.current.source
    if before and after and before != after:
        return f"{before} → {after}"
    return after or before


def from_diff(diff: ScanDiff, limit: int | None = None, machine: str | None = None) -> Notification:
    """The notification for a scan comparison. ``limit`` caps the changes listed."""
    machine = machine or scanned_by()
    source = _source(diff)
    total = len(diff.changes)
    severity = highest_severity(diff)

    shown = diff.changes if limit is None else diff.changes[:limit]
    groups = tuple(
        ChangeGroup(level, lines)
        for level in _SEVERITY_ORDER
        if (lines := tuple(ChangeLine.of(c) for c in shown if c.severity is level))
    )

    facts = [
        ("Source", source),
        (
            "Hosts",
            f"{diff.baseline_hosts} → {diff.current_hosts} ({diff.compared_hosts} compared)",
        ),
        ("Baseline", _scan(diff.baseline)),
        ("Current", _scan(diff.current)),
        ("Scanned by", machine),
    ]
    subject = f"[IPMG] {severity.value.upper()}: {_plural(total, 'change')}"
    if source:
        subject += f" in {source}"
    return Notification(
        title=f"{_plural(total, 'network change')} detected",
        severity=severity,
        subject=subject,
        summary=severity_breakdown(diff),
        facts=tuple((name, value) for name, value in facts if value),
        groups=groups,
        hidden=total - len(shown),
        scanned_by=machine,
        version=__version__,
    )


def from_alert(title: str, message: str, machine: str | None = None) -> Notification:
    """The notification for something that went wrong, such as a scan that could not run."""
    machine = machine or scanned_by()
    return Notification(
        title=title,
        severity=Severity.CRITICAL,
        subject=f"[IPMG] CRITICAL: {title}",
        summary=message,
        facts=(("Scanned by", machine),),
        scanned_by=machine,
        version=__version__,
    )


# ------------------------------------------------------------------ Slack


def slack_escape(text: str) -> str:
    """Escape the three characters Slack mrkdwn treats as control characters."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _clip(text: str, limit: int) -> str:
    """``text`` cut to ``limit`` characters at a line break, marked with ``…``."""
    if len(text) <= limit:
        return text
    cut = text[: limit - 2]
    if "\n" in cut:
        cut = cut.rsplit("\n", 1)[0]
    return cut + "\n…"


def slack_payload(note: Notification) -> dict[str, Any]:
    """A Slack incoming-webhook message: a colored attachment holding Block Kit blocks.

    The top-level ``text`` is the notification preview. Only an attachment
    has a color bar, so the blocks sit inside one.
    """
    blocks: list[dict[str, Any]] = [
        {
            "type": "header",
            "text": {
                "type": "plain_text",
                "text": _clip(f"IPMG: {note.title}", SLACK_HEADER_LIMIT),
            },
        },
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": _clip(slack_escape(note.summary), SLACK_SECTION_LIMIT),
            },
        },
    ]
    if note.facts:
        blocks.append(
            {
                "type": "section",
                "fields": [
                    {
                        "type": "mrkdwn",
                        "text": _clip(f"*{name}*\n{slack_escape(value)}", SLACK_FIELD_LIMIT),
                    }
                    for name, value in note.facts
                ],
            }
        )
    for group in note.groups:
        lines = "\n".join(f"• {slack_escape(line.text())}" for line in group.lines)
        blocks.append(
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": _clip(f"*{group.heading}*\n{lines}", SLACK_SECTION_LIMIT),
                },
            }
        )
    if note.hidden:
        blocks.append(
            {
                "type": "context",
                "elements": [{"type": "mrkdwn", "text": f"…and {note.hidden} more"}],
            }
        )
    blocks.append(
        {"type": "context", "elements": [{"type": "mrkdwn", "text": slack_escape(note.footer)}]}
    )
    return {
        "text": slack_escape(note.subject),
        "attachments": [{"color": SLACK_COLORS[note.severity], "blocks": blocks}],
    }


# ------------------------------------------------------------------ Teams

#: What an Adaptive Card's Markdown subset acts on: emphasis (``*``, ``_``)
#: and links (``[text](url)``). Nothing else needs escaping, and escaping
#: more would leave backslashes in every IP address and date.
_TEAMS_SPECIAL = re.compile(r"([\\*_\[\]])")


def teams_escape(text: str) -> str:
    """Escape Markdown, so a hostname like ``*db*`` reads as written."""
    return _TEAMS_SPECIAL.sub(r"\\\1", text)


def _text_block(text: str, **style: Any) -> dict[str, Any]:
    return {"type": "TextBlock", "text": text, "wrap": True, **style}


def teams_payload(note: Notification) -> dict[str, Any]:
    """A Microsoft Teams message: an Adaptive Card, as Teams Workflows webhooks expect."""
    color = TEAMS_COLORS[note.severity]
    body: list[dict[str, Any]] = [
        _text_block(
            teams_escape(f"IPMG: {note.title}"), size="Medium", weight="Bolder", color=color
        ),
        _text_block(teams_escape(note.summary), spacing="Small"),
    ]
    if note.facts:
        body.append(
            {
                "type": "FactSet",
                "facts": [
                    {"title": name, "value": teams_escape(value)} for name, value in note.facts
                ],
            }
        )
    for group in note.groups:
        body.append(
            _text_block(
                group.heading,
                weight="Bolder",
                color=TEAMS_COLORS[group.severity],
                spacing="Medium",
            )
        )
        body.append(
            _text_block(
                "\n".join(f"- {teams_escape(line.text())}" for line in group.lines),
                spacing="Small",
            )
        )
    if note.hidden:
        body.append(_text_block(f"…and {note.hidden} more", isSubtle=True))
    body.append(
        _text_block(teams_escape(note.footer), isSubtle=True, size="Small", spacing="Medium")
    )

    card = {
        "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
        "type": "AdaptiveCard",
        "version": "1.4",
        "body": body,
    }
    return {
        "type": "message",
        "attachments": [
            {"contentType": "application/vnd.microsoft.card.adaptive", "content": card}
        ],
    }


# ------------------------------------------------------------------ email

_HTML_COLORS = {
    Severity.CRITICAL: SLACK_COLORS[Severity.CRITICAL],
    Severity.WARNING: SLACK_COLORS[Severity.WARNING],
    Severity.INFO: SLACK_COLORS[Severity.INFO],
}
_FONT = "font-family:-apple-system,Segoe UI,Helvetica,Arial,sans-serif"


def email_text(note: Notification) -> str:
    """The plain-text part: aligned, readable as is, and free of Markdown."""
    lines = [f"IPMG: {note.title}", note.summary, ""]
    if note.facts:
        width = max(len(name) for name, _ in note.facts)
        lines += [f"{name.ljust(width)}  {value}" for name, value in note.facts]
        lines.append("")
    for group in note.groups:
        lines.append(group.heading.upper())
        lines += [f"  {line.text()}" for line in group.lines]
        lines.append("")
    if note.hidden:
        lines += [f"…and {note.hidden} more", ""]
    lines += ["-- ", note.footer]
    return "\n".join(lines) + "\n"


def _cell(content: str, style: str = "") -> str:
    return f'<td style="padding:4px 12px 4px 0;vertical-align:top;{style}">{content}</td>'


def email_html(note: Notification) -> str:
    """The HTML part: tables with inline styles, since mail clients strip ``<style>``."""
    color = _HTML_COLORS[note.severity]
    escape = html.escape
    parts = [
        "<!doctype html>",
        '<html><head><meta charset="utf-8"></head>',
        '<body style="margin:0;padding:16px;color:#1f2328;' + _FONT + ';font-size:14px">',
        f'<div style="border-left:4px solid {color};padding-left:12px;margin-bottom:16px">',
        f'<div style="font-size:18px;font-weight:600">IPMG: {escape(note.title)}</div>',
        f'<div style="color:{color};font-weight:600">{escape(note.summary)}</div>',
        "</div>",
    ]
    if note.facts:
        parts.append(
            '<table role="presentation" style="border-collapse:collapse;margin-bottom:16px">'
        )
        parts += [
            "<tr>"
            + _cell(escape(name), "color:#59636e;font-weight:600")
            + _cell(escape(value))
            + "</tr>"
            for name, value in note.facts
        ]
        parts.append("</table>")
    for group in note.groups:
        group_color = _HTML_COLORS[group.severity]
        parts.append(
            f'<div style="color:{group_color};font-weight:600;margin:12px 0 4px">'
            f"{escape(group.heading)}</div>"
        )
        parts.append('<table role="presentation" style="border-collapse:collapse">')
        for line in group.lines:
            host = escape(line.host)
            if line.hostname:
                host += f' <span style="color:#59636e">({escape(line.hostname)})</span>'
            what = f"<strong>{escape(line.label)}</strong>"
            if line.detail:
                what += f": {escape(line.detail)}"
            parts.append(
                "<tr>"
                + _cell(host, f"border-left:3px solid {group_color};padding-left:8px")
                + _cell(what)
                + "</tr>"
            )
        parts.append("</table>")
    if note.hidden:
        parts.append(f'<p style="color:#59636e">…and {note.hidden} more</p>')
    parts.append(
        '<p style="margin-top:24px;color:#59636e;font-size:12px">'
        f"{escape(note.footer)}</p></body></html>"
    )
    return "\n".join(parts)
