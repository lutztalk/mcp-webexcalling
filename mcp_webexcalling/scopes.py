"""Canonical Webex OAuth scope requirements for this server's tools.

This module is the single source of truth. The README table, the setup
wizard's checklist, and ``doctor``'s coverage check all read from here, so
the three can never drift apart.

Scope facts were verified against the official Webex API reference as
mirrored by ``jeokrohn/wxc_sdk`` (see CLAUDE.md for why that mirror is used
instead of fetching developer.webex.com directly).
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class ScopeGroup:
    """One family of tools and the scopes it needs.

    ``probe`` is a cheap read-only endpoint that succeeds when the scope has
    been granted and returns 403 when it has not, which is how ``doctor``
    tells "you missed a checkbox" apart from "you are not an admin".
    """

    key: str
    label: str
    scopes: tuple[str, ...]
    covers: str
    probe: str | None = None
    probe_params: dict[str, str] = field(default_factory=dict)
    core: bool = True
    note: str = ""


#: Every scope family, in the order the developer portal's filter makes them
#: easiest to tick.
SCOPE_GROUPS: tuple[ScopeGroup, ...] = (
    ScopeGroup(
        key="organizations",
        label="Organization",
        scopes=("spark-admin:organizations_read",),
        covers="organization info and the test_connection admin probe",
        probe="/organizations",
    ),
    ScopeGroup(
        key="locations",
        label="Locations",
        scopes=("spark-admin:locations_read", "spark-admin:locations_write"),
        covers="location tools",
        probe="/locations",
        probe_params={"max": "1"},
    ),
    ScopeGroup(
        key="people",
        label="People",
        scopes=("spark-admin:people_read", "spark-admin:people_write"),
        covers="user tools, number assignment, license assignment",
        probe="/people",
        probe_params={"max": "1"},
    ),
    ScopeGroup(
        key="telephony",
        label="Calling configuration",
        scopes=(
            "spark-admin:telephony_config_read",
            "spark-admin:telephony_config_write",
        ),
        covers=(
            "queues, auto attendants, hunt groups, phone numbers, trunks, "
            "call park, and per-user calling features"
        ),
        probe="/telephony/config/numbers",
        probe_params={"max": "1"},
    ),
    ScopeGroup(
        key="devices",
        label="Devices",
        scopes=("spark-admin:devices_read", "spark-admin:devices_write"),
        covers="device tools, activation codes, MAC provisioning",
        probe="/devices",
        probe_params={"max": "1"},
    ),
    ScopeGroup(
        key="licenses",
        label="Licenses",
        scopes=("spark-admin:licenses_read",),
        covers="license listing and assignment lookups",
        probe="/licenses",
    ),
    ScopeGroup(
        key="webhooks",
        label="Webhooks",
        scopes=("spark:webhooks_read", "spark:webhooks_write"),
        covers="webhook tools",
        probe="/webhooks",
        probe_params={"max": "1"},
    ),
    ScopeGroup(
        key="cdr",
        label="Detailed call history",
        scopes=("spark-admin:calling_cdr_read",),
        covers="call detail records, analytics, and every call-statistics tool",
        # The CDR feed lives on the analytics host and rejects short windows,
        # so it is checked by doctor separately rather than by a generic probe.
        probe=None,
        core=False,
        note=(
            "additionally requires the 'Webex Calling Detailed Call History API "
            "access' role on the authorizing admin in Control Hub — a role, not "
            "a scope"
        ),
    ),
    ScopeGroup(
        key="voicemail",
        label="Voicemail messages",
        scopes=("spark:calls_read", "spark:calls_write"),
        covers="the voicemail message tools (list, get, delete)",
        probe="/telephony/voiceMessages",
        probe_params={"max": "1"},
        core=False,
        note=(
            "these are user-context scopes: the voicemail message API reads the "
            "authorizing user's own mailbox, not the organization's"
        ),
    ),
    ScopeGroup(
        key="recordings",
        label="Call recordings",
        scopes=("spark-admin:recordings_read", "spark-admin:recordings_write"),
        covers="the call recording tools",
        probe="/admin/convergedRecordings",
        probe_params={"max": "1"},
        core=False,
        note=(
            "a compliance officer uses spark-compliance:recordings_read / "
            "_write instead"
        ),
    ),
)

#: Flat, de-duplicated scope list in group order.
ALL_SCOPES: tuple[str, ...] = tuple(
    scope for group in SCOPE_GROUPS for scope in group.scopes
)

#: Scopes needed for the admin tools most people came for.
CORE_SCOPES: tuple[str, ...] = tuple(
    scope for group in SCOPE_GROUPS if group.core for scope in group.scopes
)

#: The space-separated form the Webex authorize endpoint expects.
SCOPE_STRING: str = " ".join(ALL_SCOPES)


def group_for_scope(scope: str) -> ScopeGroup | None:
    """Return the group a scope belongs to, or None if it is unknown."""
    for group in SCOPE_GROUPS:
        if scope in group.scopes:
            return group
    return None


def missing_scopes(granted: str | list[str] | None) -> list[str]:
    """Return required scopes absent from a granted-scope string.

    Webex returns the granted scopes on the token exchange, so this is an
    exact answer for OAuth credentials. It returns an empty list when
    ``granted`` is None, because a hand-pasted token carries no scope
    information to compare against.
    """
    if granted is None:
        return []
    have = set(granted.split()) if isinstance(granted, str) else set(granted)
    return [scope for scope in ALL_SCOPES if scope not in have]


def markdown_table() -> str:
    """Render the canonical scope table used by the README."""
    lines = [
        "| Scope | Needed for |",
        "| --- | --- |",
    ]
    for group in SCOPE_GROUPS:
        scopes = " / ".join(f"`{s}`" for s in group.scopes)
        covers = group.covers
        if group.note:
            covers = f"{covers} — {group.note}"
        lines.append(f"| {scopes} | {covers} |")
    return "\n".join(lines)
