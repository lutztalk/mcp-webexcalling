#!/usr/bin/env python3
"""Generate docs/TOOLS.md from the tool registrations in mcp_webexcalling/server.py.

The reference table is derived directly from the ``Tool(...)`` literals in
server.py (names, descriptions, and input schemas), so the docs cannot drift
from the code. Re-run after any tool change:

    python scripts/generate_tool_docs.py

The script fails loudly if a registered tool is missing from the category map
below, forcing a conscious docs update whenever a tool is added or renamed.
No network access and no credentials are needed.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SERVER_PY = REPO_ROOT / "mcp_webexcalling" / "server.py"
OUTPUT = REPO_ROOT / "docs" / "TOOLS.md"

# Category -> ordered tool names. Every registered tool MUST appear exactly once.
CATEGORIES: dict[str, list[str]] = {
    "Diagnostics": [
        "test_connection",
    ],
    "Organizations & Locations": [
        "get_organization_info",
        "list_locations",
        "get_location_details",
        "get_location_features",
        "create_location",
        "update_location",
        "delete_location",
    ],
    "Users": [
        "list_users",
        "get_user_details",
        "get_user_by_email",
        "search_users",
        "get_user_calling_settings",
        "update_user_extension",
        "create_user",
        "update_user",
        "delete_user",
    ],
    "Licenses": [
        "list_licenses",
        "get_license_details",
        "list_user_licenses",
        "assign_license_to_user",
        "remove_license_from_user",
    ],
    "Phone Numbers": [
        "list_phone_numbers",
        "get_phone_number_details",
        "assign_phone_number_to_user",
        "unassign_phone_number",
        "assign_phone_number_to_location",
        "search_available_phone_numbers",
    ],
    "Devices": [
        "list_devices",
        "get_device_details",
        "get_device_associations",
        "list_user_devices",
        "generate_activation_code",
        "create_device_by_mac",
        "provision_device",
        "activate_device",
        "deactivate_device",
        "associate_device_to_user",
        "unassociate_device",
    ],
    "Call Queues": [
        "list_call_queues",
        "get_call_queue_details",
        "create_call_queue",
        "update_call_queue",
        "delete_call_queue",
        "list_queue_agents",
        "add_agent_to_queue",
        "remove_agent_from_queue",
    ],
    "Auto Attendants": [
        "list_auto_attendants",
        "get_auto_attendant_details",
        "create_auto_attendant",
        "update_auto_attendant",
        "delete_auto_attendant",
    ],
    "Hunt Groups": [
        "list_hunt_groups",
        "get_hunt_group_details",
        "create_hunt_group",
        "update_hunt_group",
        "delete_hunt_group",
        "add_member_to_hunt_group",
        "remove_member_from_hunt_group",
    ],
    "Trunks & Call Park": [
        "list_trunk_groups",
        "get_trunk_group_details",
        "list_call_park_extensions",
        "get_call_park_settings",
    ],
    "User Calling Features": [
        "update_user_calling_features",
        "get_call_forwarding_settings",
        "update_call_forwarding_settings",
        "get_simultaneous_ring_settings",
        "update_simultaneous_ring_settings",
    ],
    "Voicemail": [
        "get_user_voicemail_settings",
        "update_user_voicemail_settings",
        "list_voicemail_messages",
        "get_voicemail_message",
        "delete_voicemail_message",
    ],
    "Call Recordings": [
        "list_call_recordings",
        "get_call_recording",
    ],
    "Call History, CDRs & Analytics": [
        "get_call_history",
        "get_call_detail_records",
        "get_call_analytics",
        "get_queue_analytics",
        "get_call_statistics",
        "get_user_call_statistics",
        "get_call_statistics_from_cdr",
        "get_call_statistics_by_state",
        "export_call_records",
        "get_real_time_call_metrics",
    ],
    "Webhooks": [
        "list_webhooks",
        "create_webhook",
        "get_webhook_details",
        "update_webhook",
        "delete_webhook",
    ],
}


def extract_tools() -> dict[str, dict]:
    """Parse server.py and return {tool_name: {description, required, optional}}."""
    tree = ast.parse(SERVER_PY.read_text())
    tools: dict[str, dict] = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func_name = getattr(node.func, "id", getattr(node.func, "attr", None))
        if func_name != "Tool":
            continue
        kwargs = {kw.arg: kw.value for kw in node.keywords}
        name = ast.literal_eval(kwargs["name"])
        description = ast.literal_eval(kwargs["description"])
        schema = ast.literal_eval(kwargs["inputSchema"])
        required = list(schema.get("required", []))
        optional = [p for p in schema.get("properties", {}) if p not in required]
        if name in tools:
            raise SystemExit(f"duplicate tool registration: {name}")
        tools[name] = {
            "description": description,
            "required": required,
            "optional": optional,
        }
    return tools


def render(tools: dict[str, dict]) -> str:
    mapped = [t for names in CATEGORIES.values() for t in names]
    missing = sorted(set(tools) - set(mapped))
    stale = sorted(set(mapped) - set(tools))
    if missing:
        raise SystemExit(
            f"tools registered in server.py but missing from CATEGORIES: {missing}"
        )
    if stale:
        raise SystemExit(f"CATEGORIES lists tools not registered in server.py: {stale}")
    if len(mapped) != len(set(mapped)):
        raise SystemExit("a tool appears in more than one category")

    def cell(text: str) -> str:
        return text.replace("|", "\\|").replace("\n", " ").strip()

    lines = [
        "# Tool Reference",
        "",
        "<!-- GENERATED FILE - do not edit by hand."
        " Regenerate with: python scripts/generate_tool_docs.py -->",
        "",
        f"The server registers **{len(tools)} tools**. This reference is generated"
        " directly from the tool registrations in"
        " [`mcp_webexcalling/server.py`](../mcp_webexcalling/server.py) — names,"
        " descriptions, and argument lists always match the running server.",
        "",
        "Arguments marked *(required)* must be supplied; everything else is"
        " optional. Each tool's full JSON schema (types, defaults, examples) is"
        " available at runtime via MCP `tools/list`.",
        "",
    ]
    for category, names in CATEGORIES.items():
        lines.append(f"## {category} ({len(names)})")
        lines.append("")
        lines.append("| Tool | Arguments | Description |")
        lines.append("| --- | --- | --- |")
        for name in names:
            tool = tools[name]
            args = [f"`{a}` *(required)*" for a in tool["required"]]
            args += [f"`{a}`" for a in tool["optional"]]
            lines.append(
                f"| `{name}` | {cell(', '.join(args)) or '—'} |"
                f" {cell(tool['description'])} |"
            )
        lines.append("")
    return "\n".join(lines) + "\n"


def main() -> None:
    tools = extract_tools()
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(render(tools))
    print(f"wrote {OUTPUT} ({len(tools)} tools)", file=sys.stderr)


if __name__ == "__main__":
    main()
