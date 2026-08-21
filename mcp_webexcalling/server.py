"""MCP Server for Webex Calling"""

import asyncio
import json
import logging
import sys
from collections.abc import Sequence
from typing import Any

from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp.types import (
    CallToolRequestParams,
    CallToolResult,
    ListToolsResult,
    PaginatedRequestParams,
    TextContent,
    Tool,
)

from .config import find_env_file, get_settings
from .webex_client import WebexClient

logger = logging.getLogger("mcp_webexcalling")


def _configure_logging() -> None:
    """Send logs to stderr (stdout is reserved for the MCP protocol)."""
    if logger.handlers:
        return
    try:
        level_name = get_settings(require_token=False).webex_log_level.upper()
    except Exception:
        level_name = "INFO"
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    )
    logger.addHandler(handler)
    logger.setLevel(getattr(logging, level_name, logging.INFO))


# Initialize the MCP server
server = Server("webex-calling")
webex_client: WebexClient | None = None


def get_client() -> WebexClient:
    """Get or create the Webex client instance.

    Raises ``ValueError`` with an actionable message when no token is
    configured; the caller turns that into a friendly tool response.
    """
    global webex_client  # noqa: PLW0603 — deliberate lazy singleton
    if webex_client is None:
        # get_settings() raises ValueError when the token is missing, and
        # WebexClient validates it too — both surface as ValueError here.
        settings = get_settings()
        webex_client = WebexClient(
            access_token=settings.webex_access_token,
            base_url=settings.webex_base_url,
        )
    return webex_client


def reset_client():
    """Reset the cached client (useful for testing or reloading config)"""
    global webex_client  # noqa: PLW0603 — reset hook for tests
    webex_client = None


async def list_tools() -> list[Tool]:
    """List all available tools"""
    return [
        Tool(
            name="test_connection",
            description="Verify the Webex access token works and report who it "
            "authenticates as and whether admin/org access is available. Use "
            "this first to diagnose configuration or permission problems.",
            inputSchema={
                "type": "object",
                "properties": {},
                "required": [],
            },
        ),
        Tool(
            name="get_organization_info",
            description="Get information about your Webex organization",
            inputSchema={
                "type": "object",
                "properties": {},
                "required": [],
            },
        ),
        Tool(
            name="list_locations",
            description="List all locations in your Webex organization",
            inputSchema={
                "type": "object",
                "properties": {
                    "org_id": {
                        "type": "string",
                        "description": "Optional organization ID to filter locations",
                    },
                    "max_results": {
                        "type": "integer",
                        "description": "Maximum number of results to return (default: 100)",
                        "default": 100,
                    },
                },
                "required": [],
            },
        ),
        Tool(
            name="get_location_details",
            description="Get detailed information about a specific location",
            inputSchema={
                "type": "object",
                "properties": {
                    "location_id": {
                        "type": "string",
                        "description": "The ID of the location",
                    },
                },
                "required": ["location_id"],
            },
        ),
        Tool(
            name="list_users",
            description="List users in your Webex organization",
            inputSchema={
                "type": "object",
                "properties": {
                    "org_id": {
                        "type": "string",
                        "description": "Optional organization ID to filter users",
                    },
                    "location_id": {
                        "type": "string",
                        "description": "Optional location ID to filter users",
                    },
                    "max_results": {
                        "type": "integer",
                        "description": "Maximum number of results to return (default: 100)",
                        "default": 100,
                    },
                },
                "required": [],
            },
        ),
        Tool(
            name="get_user_details",
            description="Get detailed information about a specific user by ID",
            inputSchema={
                "type": "object",
                "properties": {
                    "person_id": {
                        "type": "string",
                        "description": "The ID of the user",
                    },
                },
                "required": ["person_id"],
            },
        ),
        Tool(
            name="get_user_by_email",
            description="Get user information by email address",
            inputSchema={
                "type": "object",
                "properties": {
                    "email": {
                        "type": "string",
                        "description": "The email address of the user",
                    },
                },
                "required": ["email"],
            },
        ),
        Tool(
            name="get_user_calling_settings",
            description="Get calling settings for a specific user",
            inputSchema={
                "type": "object",
                "properties": {
                    "person_id": {
                        "type": "string",
                        "description": "The ID of the user",
                    },
                },
                "required": ["person_id"],
            },
        ),
        Tool(
            name="list_call_queues",
            description="List all call queues in your organization",
            inputSchema={
                "type": "object",
                "properties": {
                    "location_id": {
                        "type": "string",
                        "description": "Optional location ID to filter call queues",
                    },
                    "max_results": {
                        "type": "integer",
                        "description": "Maximum number of results to return (default: 100)",
                        "default": 100,
                    },
                },
                "required": [],
            },
        ),
        Tool(
            name="get_call_queue_details",
            description="Get detailed information about a specific call queue "
            "(the Webex API scopes queue details to a location)",
            inputSchema={
                "type": "object",
                "properties": {
                    "location_id": {
                        "type": "string",
                        "description": "The ID of the location the queue belongs to",
                    },
                    "queue_id": {
                        "type": "string",
                        "description": "The ID of the call queue",
                    },
                },
                "required": ["location_id", "queue_id"],
            },
        ),
        Tool(
            name="list_auto_attendants",
            description="List all auto attendants in your organization",
            inputSchema={
                "type": "object",
                "properties": {
                    "location_id": {
                        "type": "string",
                        "description": "Optional location ID to filter auto attendants",
                    },
                    "max_results": {
                        "type": "integer",
                        "description": "Maximum number of results to return (default: 100)",
                        "default": 100,
                    },
                },
                "required": [],
            },
        ),
        Tool(
            name="get_auto_attendant_details",
            description="Get detailed information about a specific auto attendant "
            "(the Webex API scopes auto attendant details to a location)",
            inputSchema={
                "type": "object",
                "properties": {
                    "location_id": {
                        "type": "string",
                        "description": "The ID of the location the auto attendant belongs to",
                    },
                    "auto_attendant_id": {
                        "type": "string",
                        "description": "The ID of the auto attendant",
                    },
                },
                "required": ["location_id", "auto_attendant_id"],
            },
        ),
        Tool(
            name="get_call_history",
            description="Get call history for a user or location",
            inputSchema={
                "type": "object",
                "properties": {
                    "person_id": {
                        "type": "string",
                        "description": "Optional user ID to filter call history",
                    },
                    "location_id": {
                        "type": "string",
                        "description": "Optional location ID to filter call history",
                    },
                    "start_time": {
                        "type": "string",
                        "description": "Optional start time in ISO 8601 format (YYYY-MM-DDTHH:MM:SSZ). The CDR feed retains roughly the last 48 hours; defaults to 48 hours ago",
                    },
                    "end_time": {
                        "type": "string",
                        "description": "Optional end time in ISO 8601 format (YYYY-MM-DDTHH:MM:SSZ); defaults to 5 minutes ago (the feed excludes the newest ~5 minutes)",
                    },
                    "max_results": {
                        "type": "integer",
                        "description": "Maximum number of results to return (default: 100)",
                        "default": 100,
                    },
                },
                "required": [],
            },
        ),
        Tool(
            name="search_users",
            description="Search for users by display name or email address",
            inputSchema={
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Search query (display name or email)",
                    },
                    "org_id": {
                        "type": "string",
                        "description": "Optional organization ID to filter search",
                    },
                    "max_results": {
                        "type": "integer",
                        "description": "Maximum number of results to return (default: 100)",
                        "default": 100,
                    },
                },
                "required": ["query"],
            },
        ),
        # License Management Tools
        Tool(
            name="list_licenses",
            description="List all licenses in your organization",
            inputSchema={
                "type": "object",
                "properties": {
                    "org_id": {
                        "type": "string",
                        "description": "Optional organization ID to filter licenses",
                    },
                    "max_results": {
                        "type": "integer",
                        "description": "Maximum number of results to return (default: 100)",
                        "default": 100,
                    },
                },
                "required": [],
            },
        ),
        Tool(
            name="get_license_details",
            description="Get details about a specific license",
            inputSchema={
                "type": "object",
                "properties": {
                    "license_id": {
                        "type": "string",
                        "description": "The ID of the license",
                    },
                },
                "required": ["license_id"],
            },
        ),
        Tool(
            name="list_user_licenses",
            description="List licenses assigned to a user",
            inputSchema={
                "type": "object",
                "properties": {
                    "person_id": {
                        "type": "string",
                        "description": "The ID of the user",
                    },
                },
                "required": ["person_id"],
            },
        ),
        Tool(
            name="assign_license_to_user",
            description="Assign a license to a user",
            inputSchema={
                "type": "object",
                "properties": {
                    "person_id": {
                        "type": "string",
                        "description": "The ID of the user",
                    },
                    "license_id": {
                        "type": "string",
                        "description": "The ID of the license to assign",
                    },
                },
                "required": ["person_id", "license_id"],
            },
        ),
        Tool(
            name="remove_license_from_user",
            description="Remove a license from a user",
            inputSchema={
                "type": "object",
                "properties": {
                    "person_id": {
                        "type": "string",
                        "description": "The ID of the user",
                    },
                    "license_id": {
                        "type": "string",
                        "description": "The ID of the license to remove",
                    },
                },
                "required": ["person_id", "license_id"],
            },
        ),
        # Device Management Tools
        Tool(
            name="list_devices",
            description="List devices in your organization",
            inputSchema={
                "type": "object",
                "properties": {
                    "person_id": {
                        "type": "string",
                        "description": "Optional user ID to filter devices",
                    },
                    "location_id": {
                        "type": "string",
                        "description": "Optional location ID to filter devices",
                    },
                    "max_results": {
                        "type": "integer",
                        "description": "Maximum number of results to return (default: 100)",
                        "default": 100,
                    },
                },
                "required": [],
            },
        ),
        Tool(
            name="get_device_details",
            description="Get details about a specific device",
            inputSchema={
                "type": "object",
                "properties": {
                    "device_id": {
                        "type": "string",
                        "description": "The ID of the device",
                    },
                },
                "required": ["device_id"],
            },
        ),
        # Phone Number Tools
        Tool(
            name="list_phone_numbers",
            description="List phone numbers in your organization",
            inputSchema={
                "type": "object",
                "properties": {
                    "location_id": {
                        "type": "string",
                        "description": "Optional location ID to filter phone numbers",
                    },
                    "org_id": {
                        "type": "string",
                        "description": "Optional organization ID to filter phone numbers",
                    },
                    "number": {
                        "type": "string",
                        "description": "Optional phone number to search for",
                    },
                    "max_results": {
                        "type": "integer",
                        "description": "Maximum number of results to return (default: 100)",
                        "default": 100,
                    },
                },
                "required": [],
            },
        ),
        Tool(
            name="get_phone_number_details",
            description="Get details about a specific phone number (looked up "
            "via the org numbers list; numbers have no per-ID endpoint)",
            inputSchema={
                "type": "object",
                "properties": {
                    "phone_number": {
                        "type": "string",
                        "description": "The phone number in E.164 format (e.g., +12125550100)",
                    },
                },
                "required": ["phone_number"],
            },
        ),
        # User Extension Management Tools
        Tool(
            name="update_user_extension",
            description="Update user extension and calling settings",
            inputSchema={
                "type": "object",
                "properties": {
                    "person_id": {
                        "type": "string",
                        "description": "The ID of the user",
                    },
                    "extension": {
                        "type": "string",
                        "description": "Optional extension number to set",
                    },
                    "first_name": {
                        "type": "string",
                        "description": "Optional first name",
                    },
                    "last_name": {
                        "type": "string",
                        "description": "Optional last name",
                    },
                    "phone_number": {
                        "type": "string",
                        "description": "Optional phone number",
                    },
                    "mobile_number": {
                        "type": "string",
                        "description": "Optional mobile number",
                    },
                    "location_id": {
                        "type": "string",
                        "description": "Optional location ID",
                    },
                },
                "required": ["person_id"],
            },
        ),
        Tool(
            name="assign_phone_number_to_user",
            description="Assign a phone number to a user",
            inputSchema={
                "type": "object",
                "properties": {
                    "person_id": {
                        "type": "string",
                        "description": "The ID of the user",
                    },
                    "phone_number": {
                        "type": "string",
                        "description": "The phone number to assign (E.164 format)",
                    },
                },
                "required": ["person_id", "phone_number"],
            },
        ),
        Tool(
            name="update_user_calling_features",
            description="Update user calling features (forwarding, voicemail, "
            "recording, call waiting) via the per-feature settings endpoints",
            inputSchema={
                "type": "object",
                "properties": {
                    "person_id": {
                        "type": "string",
                        "description": "The ID of the user",
                    },
                    "call_forwarding_enabled": {
                        "type": "boolean",
                        "description": "Enable/disable call forwarding",
                    },
                    "voicemail_enabled": {
                        "type": "boolean",
                        "description": "Enable/disable voicemail",
                    },
                    "call_recording_enabled": {
                        "type": "boolean",
                        "description": "Enable/disable call recording",
                    },
                    "call_waiting_enabled": {
                        "type": "boolean",
                        "description": "Enable/disable call waiting",
                    },
                },
                "required": ["person_id"],
            },
        ),
        # Reporting and Analytics Tools
        Tool(
            name="get_call_detail_records",
            description="Get call detail records (CDRs) for reporting. Requires 'Webex Calling Detailed Call History API access' role. API documentation: https://developer.webex.com/calling/docs/api/v1/reports-detailed-call-history/get-detailed-call-history",
            inputSchema={
                "type": "object",
                "properties": {
                    "start_time": {
                        "type": "string",
                        "description": "Start time in ISO 8601 format (YYYY-MM-DDTHH:MM:SSZ), within the CDR feed's ~48-hour retention window - REQUIRED",
                    },
                    "end_time": {
                        "type": "string",
                        "description": "End time in ISO 8601 format (YYYY-MM-DDTHH:MM:SSZ), no more than ~48 hours after the start and at least ~5 minutes in the past - REQUIRED",
                    },
                    "person_id": {
                        "type": "string",
                        "description": "Optional user ID to filter records",
                    },
                    "location_id": {
                        "type": "string",
                        "description": "Optional location ID to filter records",
                    },
                    "max_results": {
                        "type": "integer",
                        "description": "Maximum number of results to return (default: 100)",
                        "default": 100,
                    },
                },
                "required": ["start_time", "end_time"],
            },
        ),
        Tool(
            name="get_call_analytics",
            description="Get call analytics and statistics for a time period",
            inputSchema={
                "type": "object",
                "properties": {
                    "start_time": {
                        "type": "string",
                        "description": "Start time in ISO 8601 format (YYYY-MM-DDTHH:MM:SSZ); statistics come from the CDR feed, which retains roughly the last 48 hours",
                    },
                    "end_time": {
                        "type": "string",
                        "description": "End time in ISO 8601 format (YYYY-MM-DDTHH:MM:SSZ); must be at least ~5 minutes in the past",
                    },
                    "location_id": {
                        "type": "string",
                        "description": "Optional location ID to filter analytics",
                    },
                },
                "required": ["start_time", "end_time"],
            },
        ),
        Tool(
            name="get_queue_analytics",
            description="Get analytics for a specific call queue",
            inputSchema={
                "type": "object",
                "properties": {
                    "location_id": {
                        "type": "string",
                        "description": "The ID of the location the queue belongs to",
                    },
                    "queue_id": {
                        "type": "string",
                        "description": "The ID of the call queue",
                    },
                    "start_time": {
                        "type": "string",
                        "description": "Start time in ISO 8601 format (YYYY-MM-DDTHH:MM:SSZ); statistics come from the CDR feed, which retains roughly the last 48 hours",
                    },
                    "end_time": {
                        "type": "string",
                        "description": "End time in ISO 8601 format (YYYY-MM-DDTHH:MM:SSZ); must be at least ~5 minutes in the past",
                    },
                },
                "required": ["location_id", "queue_id", "start_time", "end_time"],
            },
        ),
        # Additional Data Retrieval Tools
        Tool(
            name="list_trunk_groups",
            description="List local gateway trunks (premises PSTN) in your organization",
            inputSchema={
                "type": "object",
                "properties": {
                    "location_name": {
                        "type": "string",
                        "description": "Optional location NAME to filter trunks "
                        "(the trunks API filters by name, not ID)",
                    },
                    "max_results": {
                        "type": "integer",
                        "description": "Maximum number of results to return (default: 100)",
                        "default": 100,
                    },
                },
                "required": [],
            },
        ),
        Tool(
            name="get_trunk_group_details",
            description="Get details about a specific trunk group",
            inputSchema={
                "type": "object",
                "properties": {
                    "trunk_group_id": {
                        "type": "string",
                        "description": "The ID of the trunk group",
                    },
                },
                "required": ["trunk_group_id"],
            },
        ),
        Tool(
            name="list_hunt_groups",
            description="List hunt groups in your organization",
            inputSchema={
                "type": "object",
                "properties": {
                    "location_id": {
                        "type": "string",
                        "description": "Optional location ID to filter hunt groups",
                    },
                    "max_results": {
                        "type": "integer",
                        "description": "Maximum number of results to return (default: 100)",
                        "default": 100,
                    },
                },
                "required": [],
            },
        ),
        Tool(
            name="get_hunt_group_details",
            description="Get details about a specific hunt group "
            "(the Webex API scopes hunt group details to a location)",
            inputSchema={
                "type": "object",
                "properties": {
                    "location_id": {
                        "type": "string",
                        "description": "The ID of the location the hunt group belongs to",
                    },
                    "hunt_group_id": {
                        "type": "string",
                        "description": "The ID of the hunt group",
                    },
                },
                "required": ["location_id", "hunt_group_id"],
            },
        ),
        Tool(
            name="list_call_park_extensions",
            description="List call park extensions in your organization",
            inputSchema={
                "type": "object",
                "properties": {
                    "location_id": {
                        "type": "string",
                        "description": "Optional location ID to filter call park extensions",
                    },
                    "max_results": {
                        "type": "integer",
                        "description": "Maximum number of results to return (default: 100)",
                        "default": 100,
                    },
                },
                "required": [],
            },
        ),
        Tool(
            name="get_location_features",
            description="Summarize calling features configured at a location "
            "(queues, hunt groups, auto attendants, call park extensions)",
            inputSchema={
                "type": "object",
                "properties": {
                    "location_id": {
                        "type": "string",
                        "description": "The ID of the location",
                    },
                },
                "required": ["location_id"],
            },
        ),
        # Enhanced Device Management Tools
        Tool(
            name="associate_device_to_user",
            description="Re-home a device to a different user (deletes the "
            "device and generates an activation code for the new owner; the "
            "Webex API cannot reassign devices in place)",
            inputSchema={
                "type": "object",
                "properties": {
                    "device_id": {"type": "string", "description": "The device ID"},
                    "person_id": {"type": "string", "description": "The user ID"},
                },
                "required": ["device_id", "person_id"],
            },
        ),
        Tool(
            name="unassociate_device",
            description="Remove a device from Webex (DELETE; the only way the "
            "API detaches a device from its owner)",
            inputSchema={
                "type": "object",
                "properties": {
                    "device_id": {"type": "string", "description": "The device ID"},
                },
                "required": ["device_id"],
            },
        ),
        Tool(
            name="provision_device",
            description="Provision a device for a user: with mac_address+model "
            "the device is created by MAC; otherwise an activation code is "
            "generated for manual onboarding",
            inputSchema={
                "type": "object",
                "properties": {
                    "person_id": {"type": "string", "description": "The user ID"},
                    "mac_address": {"type": "string", "description": "Optional 12-digit MAC address (with model, creates the device directly)"},
                    "model": {"type": "string", "description": "Optional device model (required together with mac_address)"},
                },
                "required": ["person_id"],
            },
        ),
        Tool(
            name="activate_device",
            description="Generate a device activation code for a user (the "
            "Webex API has no per-device activate action; devices are "
            "activated by entering a code)",
            inputSchema={
                "type": "object",
                "properties": {
                    "person_id": {"type": "string", "description": "The user ID the device will belong to"},
                },
                "required": ["person_id"],
            },
        ),
        Tool(
            name="generate_activation_code",
            description="Generate an activation code for a new device registration. Only requires personId - no MAC address needed.",
            inputSchema={
                "type": "object",
                "properties": {
                    "person_id": {"type": "string", "description": "The user ID to associate the device with"},
                },
                "required": ["person_id"],
            },
        ),
        Tool(
            name="create_device_by_mac",
            description="Create/provision a device by MAC address. Requires a "
            "12-digit MAC address, device model, and an owner (person_id, or "
            "workspace_id instead).",
            inputSchema={
                "type": "object",
                "properties": {
                    "mac_address": {"type": "string", "description": "12-digit MAC address (e.g., 'AABBCCDDEEFF' or 'AA:BB:CC:DD:EE:FF')"},
                    "model": {"type": "string", "description": "Device model (e.g., 'Cisco 9871')"},
                    "person_id": {"type": "string", "description": "Owner user ID (exactly one of person_id/workspace_id)"},
                    "workspace_id": {"type": "string", "description": "Owner workspace ID (exactly one of person_id/workspace_id)"},
                },
                "required": ["mac_address", "model", "person_id"],
            },
        ),
        Tool(
            name="deactivate_device",
            description="Deactivate (remove) a device — DELETE /devices/{id}; "
            "the Webex API has no deactivate action, re-onboard later with an "
            "activation code",
            inputSchema={
                "type": "object",
                "properties": {
                    "device_id": {"type": "string", "description": "The device ID"},
                },
                "required": ["device_id"],
            },
        ),
        Tool(
            name="get_device_associations",
            description="Get device associations and status",
            inputSchema={
                "type": "object",
                "properties": {
                    "device_id": {"type": "string", "description": "The device ID"},
                },
                "required": ["device_id"],
            },
        ),
        Tool(
            name="list_user_devices",
            description="List all devices associated with a user",
            inputSchema={
                "type": "object",
                "properties": {
                    "person_id": {"type": "string", "description": "The user ID"},
                },
                "required": ["person_id"],
            },
        ),
        # Location CRUD Operations
        Tool(
            name="create_location",
            description="Create a new location (the Webex API requires name, "
            "address, time zone and preferred language)",
            inputSchema={
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Location name"},
                    "address": {"type": "object", "description": "Address object (address1, city, state, postalCode, country)"},
                    "time_zone": {"type": "string", "description": "Time zone (e.g., America/New_York)"},
                    "preferred_language": {"type": "string", "description": "Preferred language code (e.g., en_us)"},
                    "announcement_language": {"type": "string", "description": "Optional announcement language code"},
                    "org_id": {"type": "string", "description": "Organization ID"},
                },
                "required": ["name", "address", "time_zone", "preferred_language"],
            },
        ),
        Tool(
            name="update_location",
            description="Update a location",
            inputSchema={
                "type": "object",
                "properties": {
                    "location_id": {"type": "string", "description": "Location ID"},
                    "name": {"type": "string", "description": "Location name"},
                    "address": {"type": "object", "description": "Address object"},
                    "time_zone": {"type": "string", "description": "Time zone (e.g., America/New_York)"},
                    "preferred_language": {"type": "string", "description": "Preferred language code (e.g., en_us)"},
                },
                "required": ["location_id"],
            },
        ),
        Tool(
            name="delete_location",
            description="Delete a location",
            inputSchema={
                "type": "object",
                "properties": {
                    "location_id": {"type": "string", "description": "Location ID"},
                },
                "required": ["location_id"],
            },
        ),
        # User CRUD Operations
        Tool(
            name="create_user",
            description="Create a new user",
            inputSchema={
                "type": "object",
                "properties": {
                    "emails": {"type": "array", "items": {"type": "string"}, "description": "User email addresses"},
                    "display_name": {"type": "string", "description": "Display name"},
                    "first_name": {"type": "string", "description": "First name"},
                    "last_name": {"type": "string", "description": "Last name"},
                    "org_id": {"type": "string", "description": "Organization ID"},
                    "location_id": {"type": "string", "description": "Location ID"},
                },
                "required": ["emails", "display_name"],
            },
        ),
        Tool(
            name="update_user",
            description="Update a user",
            inputSchema={
                "type": "object",
                "properties": {
                    "person_id": {"type": "string", "description": "User ID"},
                    "display_name": {"type": "string", "description": "Display name"},
                    "first_name": {"type": "string", "description": "First name"},
                    "last_name": {"type": "string", "description": "Last name"},
                    "emails": {"type": "array", "items": {"type": "string"}, "description": "Email addresses"},
                    "location_id": {"type": "string", "description": "Location ID"},
                },
                "required": ["person_id"],
            },
        ),
        Tool(
            name="delete_user",
            description="Delete a user",
            inputSchema={
                "type": "object",
                "properties": {
                    "person_id": {"type": "string", "description": "User ID"},
                },
                "required": ["person_id"],
            },
        ),
        # Call Queue Management
        Tool(
            name="create_call_queue",
            description="Create a new call queue. The Webex API requires "
            "callPolicies, queueSettings, agents, and at least one of "
            "phone_number or extension.",
            inputSchema={
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Queue name"},
                    "location_id": {"type": "string", "description": "Location ID"},
                    "call_policies": {"type": "object", "description": "Call routing policies (policy, callBounce, ...)"},
                    "queue_settings": {"type": "object", "description": "Queue overflow/size settings (queueSize, ...)"},
                    "agents": {
                        "type": "array",
                        "items": {"type": "object"},
                        "description": "Agents as objects keyed by id, e.g. [{\"id\": \"<personId>\"}]",
                    },
                    "phone_number": {"type": "string", "description": "Phone number (this or extension is required by the API)"},
                    "extension": {"type": "string", "description": "Extension (this or phone_number is required by the API)"},
                },
                "required": ["name", "location_id", "call_policies", "queue_settings", "agents"],
            },
        ),
        Tool(
            name="update_call_queue",
            description="Update a call queue (location-scoped)",
            inputSchema={
                "type": "object",
                "properties": {
                    "location_id": {"type": "string", "description": "Location ID"},
                    "queue_id": {"type": "string", "description": "Queue ID"},
                    "name": {"type": "string", "description": "Queue name"},
                    "phone_number": {"type": "string", "description": "Phone number"},
                    "extension": {"type": "string", "description": "Extension"},
                    "call_policies": {"type": "object", "description": "Call routing policies"},
                    "queue_settings": {"type": "object", "description": "Queue overflow/size settings"},
                },
                "required": ["location_id", "queue_id"],
            },
        ),
        Tool(
            name="delete_call_queue",
            description="Delete a call queue (location-scoped)",
            inputSchema={
                "type": "object",
                "properties": {
                    "location_id": {"type": "string", "description": "Location ID"},
                    "queue_id": {"type": "string", "description": "Queue ID"},
                },
                "required": ["location_id", "queue_id"],
            },
        ),
        Tool(
            name="add_agent_to_queue",
            description="Add an agent to a call queue (location-scoped)",
            inputSchema={
                "type": "object",
                "properties": {
                    "location_id": {"type": "string", "description": "Location ID"},
                    "queue_id": {"type": "string", "description": "Queue ID"},
                    "person_id": {"type": "string", "description": "User ID"},
                },
                "required": ["location_id", "queue_id", "person_id"],
            },
        ),
        Tool(
            name="remove_agent_from_queue",
            description="Remove an agent from a call queue (location-scoped)",
            inputSchema={
                "type": "object",
                "properties": {
                    "location_id": {"type": "string", "description": "Location ID"},
                    "queue_id": {"type": "string", "description": "Queue ID"},
                    "person_id": {"type": "string", "description": "User ID"},
                },
                "required": ["location_id", "queue_id", "person_id"],
            },
        ),
        Tool(
            name="list_queue_agents",
            description="List all agents in a call queue (location-scoped)",
            inputSchema={
                "type": "object",
                "properties": {
                    "location_id": {"type": "string", "description": "Location ID"},
                    "queue_id": {"type": "string", "description": "Queue ID"},
                },
                "required": ["location_id", "queue_id"],
            },
        ),
        # Auto Attendant CRUD
        Tool(
            name="create_auto_attendant",
            description="Create a new auto attendant. The Webex API requires a "
            "business schedule name, business-hours and after-hours menus, and "
            "at least one of phone_number or extension.",
            inputSchema={
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Auto attendant name"},
                    "location_id": {"type": "string", "description": "Location ID"},
                    "business_schedule": {"type": "string", "description": "Name of a schedule defined at the location"},
                    "business_hours_menu": {"type": "object", "description": "Business-hours menu configuration"},
                    "after_hours_menu": {"type": "object", "description": "After-hours menu configuration"},
                    "phone_number": {"type": "string", "description": "Phone number (this or extension is required by the API)"},
                    "extension": {"type": "string", "description": "Extension (this or phone_number is required by the API)"},
                },
                "required": ["name", "location_id", "business_schedule", "business_hours_menu", "after_hours_menu"],
            },
        ),
        Tool(
            name="update_auto_attendant",
            description="Update an auto attendant (location-scoped)",
            inputSchema={
                "type": "object",
                "properties": {
                    "location_id": {"type": "string", "description": "Location ID"},
                    "auto_attendant_id": {"type": "string", "description": "Auto attendant ID"},
                    "name": {"type": "string", "description": "Auto attendant name"},
                    "phone_number": {"type": "string", "description": "Phone number"},
                    "extension": {"type": "string", "description": "Extension"},
                    "business_schedule": {"type": "string", "description": "Name of a schedule defined at the location"},
                    "business_hours_menu": {"type": "object", "description": "Business-hours menu configuration"},
                    "after_hours_menu": {"type": "object", "description": "After-hours menu configuration"},
                },
                "required": ["location_id", "auto_attendant_id"],
            },
        ),
        Tool(
            name="delete_auto_attendant",
            description="Delete an auto attendant (location-scoped)",
            inputSchema={
                "type": "object",
                "properties": {
                    "location_id": {"type": "string", "description": "Location ID"},
                    "auto_attendant_id": {"type": "string", "description": "Auto attendant ID"},
                },
                "required": ["location_id", "auto_attendant_id"],
            },
        ),
        # Hunt Group CRUD
        Tool(
            name="create_hunt_group",
            description="Create a new hunt group. The Webex API requires "
            "callPolicies (including the ring policy), agents, and at least "
            "one of phone_number or extension.",
            inputSchema={
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Hunt group name"},
                    "location_id": {"type": "string", "description": "Location ID"},
                    "call_policies": {"type": "object", "description": "Call policies (policy/ring pattern, ...)"},
                    "agents": {
                        "type": "array",
                        "items": {"type": "object"},
                        "description": "Agents as objects keyed by id, e.g. [{\"id\": \"<personId>\"}]",
                    },
                    "phone_number": {"type": "string", "description": "Phone number (this or extension is required by the API)"},
                    "extension": {"type": "string", "description": "Extension (this or phone_number is required by the API)"},
                },
                "required": ["name", "location_id", "call_policies", "agents"],
            },
        ),
        Tool(
            name="update_hunt_group",
            description="Update a hunt group (location-scoped)",
            inputSchema={
                "type": "object",
                "properties": {
                    "location_id": {"type": "string", "description": "Location ID"},
                    "hunt_group_id": {"type": "string", "description": "Hunt group ID"},
                    "name": {"type": "string", "description": "Hunt group name"},
                    "phone_number": {"type": "string", "description": "Phone number"},
                    "extension": {"type": "string", "description": "Extension"},
                    "call_policies": {"type": "object", "description": "Call policies (ring pattern, ...)"},
                },
                "required": ["location_id", "hunt_group_id"],
            },
        ),
        Tool(
            name="delete_hunt_group",
            description="Delete a hunt group (location-scoped)",
            inputSchema={
                "type": "object",
                "properties": {
                    "location_id": {"type": "string", "description": "Location ID"},
                    "hunt_group_id": {"type": "string", "description": "Hunt group ID"},
                },
                "required": ["location_id", "hunt_group_id"],
            },
        ),
        Tool(
            name="add_member_to_hunt_group",
            description="Add a member (agent) to a hunt group (location-scoped)",
            inputSchema={
                "type": "object",
                "properties": {
                    "location_id": {"type": "string", "description": "Location ID"},
                    "hunt_group_id": {"type": "string", "description": "Hunt group ID"},
                    "person_id": {"type": "string", "description": "User ID"},
                },
                "required": ["location_id", "hunt_group_id", "person_id"],
            },
        ),
        Tool(
            name="remove_member_from_hunt_group",
            description="Remove a member (agent) from a hunt group (location-scoped)",
            inputSchema={
                "type": "object",
                "properties": {
                    "location_id": {"type": "string", "description": "Location ID"},
                    "hunt_group_id": {"type": "string", "description": "Hunt group ID"},
                    "person_id": {"type": "string", "description": "User ID"},
                },
                "required": ["location_id", "hunt_group_id", "person_id"],
            },
        ),
        # Enhanced Phone Number Management
        Tool(
            name="unassign_phone_number",
            description="Unassign a phone number from the person who owns it "
            "(via a People update; numbers have no per-ID endpoint)",
            inputSchema={
                "type": "object",
                "properties": {
                    "phone_number": {"type": "string", "description": "The phone number in E.164 format"},
                },
                "required": ["phone_number"],
            },
        ),
        Tool(
            name="assign_phone_number_to_location",
            description="Add a phone number to a location "
            "(POST /telephony/config/locations/{id}/numbers)",
            inputSchema={
                "type": "object",
                "properties": {
                    "phone_number": {"type": "string", "description": "The phone number in E.164 format"},
                    "location_id": {"type": "string", "description": "Location ID"},
                },
                "required": ["phone_number", "location_id"],
            },
        ),
        Tool(
            name="search_available_phone_numbers",
            description="Search unassigned phone numbers the organization "
            "already owns at a location (area_code/state are local filters; "
            "the Webex API cannot shop for new numbers)",
            inputSchema={
                "type": "object",
                "properties": {
                    "location_id": {"type": "string", "description": "Location ID"},
                    "area_code": {"type": "string", "description": "Optional area code filter (applied locally)"},
                    "state": {"type": "string", "description": "Optional state filter (applied locally)"},
                    "max_results": {"type": "integer", "description": "Max results", "default": 100},
                },
                "required": ["location_id"],
            },
        ),
        # Voicemail Management
        Tool(
            name="get_user_voicemail_settings",
            description="Get voicemail settings for a user",
            inputSchema={
                "type": "object",
                "properties": {
                    "person_id": {"type": "string", "description": "User ID"},
                },
                "required": ["person_id"],
            },
        ),
        Tool(
            name="update_user_voicemail_settings",
            description="Update voicemail settings for a user (merged into the "
            "person voicemail feature settings; the PIN is set via the "
            "separate passcode endpoint)",
            inputSchema={
                "type": "object",
                "properties": {
                    "person_id": {"type": "string", "description": "User ID"},
                    "enabled": {"type": "boolean", "description": "Enable voicemail"},
                    "settings": {"type": "object", "description": "Additional voicemail settings fields to merge (sendAllCalls, sendBusyCalls, messageStorage, ...)"},
                    "pin": {"type": "string", "description": "Voicemail passcode to set"},
                },
                "required": ["person_id"],
            },
        ),
        Tool(
            name="list_voicemail_messages",
            description="List voicemail messages for the AUTHENTICATED user "
            "(the Webex voiceMessages API is me-scoped and cannot target "
            "another user's mailbox)",
            inputSchema={
                "type": "object",
                "properties": {
                    "max_results": {"type": "integer", "description": "Max results", "default": 100},
                },
                "required": [],
            },
        ),
        Tool(
            name="get_voicemail_message",
            description="Get a specific voicemail message from the "
            "authenticated user's mailbox",
            inputSchema={
                "type": "object",
                "properties": {
                    "message_id": {"type": "string", "description": "Message ID"},
                },
                "required": ["message_id"],
            },
        ),
        Tool(
            name="delete_voicemail_message",
            description="Delete a voicemail message from the authenticated "
            "user's mailbox",
            inputSchema={
                "type": "object",
                "properties": {
                    "message_id": {"type": "string", "description": "Message ID"},
                },
                "required": ["message_id"],
            },
        ),
        # Call Recording Management
        Tool(
            name="list_call_recordings",
            description="List Webex Calling recordings (Converged Recordings "
            "API; person_id uses the admin listing's owner filter)",
            inputSchema={
                "type": "object",
                "properties": {
                    "start_time": {"type": "string", "description": "Start time (ISO 8601)"},
                    "end_time": {"type": "string", "description": "End time (ISO 8601)"},
                    "person_id": {"type": "string", "description": "User ID"},
                    "max_results": {"type": "integer", "description": "Max results", "default": 100},
                },
                "required": [],
            },
        ),
        Tool(
            name="get_call_recording",
            description="Get details (metadata, incl. download links) about a "
            "call recording",
            inputSchema={
                "type": "object",
                "properties": {
                    "recording_id": {"type": "string", "description": "Recording ID"},
                },
                "required": ["recording_id"],
            },
        ),
        # Enhanced Reporting
        Tool(
            name="export_call_records",
            description="Export call detail records as CSV or JSON (aggregated "
            "locally from the detailed-call-history feed; the Webex API has "
            "no server-side export)",
            inputSchema={
                "type": "object",
                "properties": {
                    "start_time": {"type": "string", "description": "Start time (ISO 8601)"},
                    "end_time": {"type": "string", "description": "End time (ISO 8601)"},
                    "format": {"type": "string", "description": "Export format (csv, json, etc.)", "default": "csv"},
                    "location_id": {"type": "string", "description": "Location ID"},
                },
                "required": ["start_time", "end_time"],
            },
        ),
        Tool(
            name="get_real_time_call_metrics",
            description="Get near-real-time call metrics derived from recent "
            "CDRs (the feed lags >=5 minutes; Webex has no public real-time "
            "metrics API)",
            inputSchema={
                "type": "object",
                "properties": {
                    "location_id": {"type": "string", "description": "Location ID"},
                },
                "required": [],
            },
        ),
        Tool(
            name="get_call_statistics",
            description="Get detailed call statistics computed from call "
            "detail records, with optional grouping",
            inputSchema={
                "type": "object",
                "properties": {
                    "start_time": {"type": "string", "description": "Start time (ISO 8601)"},
                    "end_time": {"type": "string", "description": "End time (ISO 8601)"},
                    "location_id": {"type": "string", "description": "Location ID"},
                    "group_by": {"type": "string", "description": "Group results by field", "enum": ["user", "location", "direction"]},
                },
                "required": ["start_time", "end_time"],
            },
        ),
        Tool(
            name="get_user_call_statistics",
            description="Get call statistics for a specific user",
            inputSchema={
                "type": "object",
                "properties": {
                    "person_id": {"type": "string", "description": "User ID"},
                    "start_time": {"type": "string", "description": "Start time (ISO 8601)"},
                    "end_time": {"type": "string", "description": "End time (ISO 8601)"},
                },
                "required": ["person_id", "start_time", "end_time"],
            },
        ),
        Tool(
            name="get_call_statistics_from_cdr",
            description="Get call statistics for a person or location from call detail records. Calculates total minutes, seconds, and call count from all calls.",
            inputSchema={
                "type": "object",
                "properties": {
                    "person_id": {"type": "string", "description": "User ID (optional)"},
                    "location_id": {"type": "string", "description": "Location ID (optional)"},
                    "start_time": {"type": "string", "description": "Start time in ISO 8601 format (YYYY-MM-DDTHH:MM:SSZ); statistics come from the CDR feed, which retains roughly the last 48 hours"},
                    "end_time": {"type": "string", "description": "End time in ISO 8601 format (YYYY-MM-DDTHH:MM:SSZ); must be at least ~5 minutes in the past"},
                },
                "required": [],
            },
        ),
        Tool(
            name="get_call_statistics_by_state",
            description="Get call statistics filtered by US state based on area codes. Analyzes calls TO and FROM a state by matching area codes. Example: 'How many calls to North Carolina were made in the last 48 hours?'",
            inputSchema={
                "type": "object",
                "properties": {
                    "state": {
                        "type": "string",
                        "description": "US state name (e.g., 'North Carolina', 'NC', 'north carolina', 'California', 'CA')"
                    },
                    "start_time": {
                        "type": "string",
                        "description": "Optional start time in ISO 8601 format (e.g., 2024-01-01T00:00:00Z). Defaults to 24 hours ago if not provided."
                    },
                    "end_time": {
                        "type": "string",
                        "description": "Optional end time in ISO 8601 format (e.g., 2024-01-31T23:59:59Z). Defaults to 1 hour ago if not provided."
                    },
                    "direction": {
                        "type": "string",
                        "description": "Optional filter: 'to' (calls TO the state), 'from' (calls FROM the state), or omit for both directions",
                        "enum": ["to", "from"]
                    },
                },
                "required": ["state"],
            },
        ),
        # Webhook Management
        Tool(
            name="list_webhooks",
            description="List all webhooks",
            inputSchema={
                "type": "object",
                "properties": {
                    "max_results": {"type": "integer", "description": "Max results", "default": 100},
                },
                "required": [],
            },
        ),
        Tool(
            name="create_webhook",
            description="Create a webhook",
            inputSchema={
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Webhook name"},
                    "target_url": {"type": "string", "description": "Target URL"},
                    "resource": {"type": "string", "description": "Resource type"},
                    "event": {"type": "string", "description": "Event type"},
                    "secret": {"type": "string", "description": "Webhook secret"},
                },
                "required": ["name", "target_url", "resource", "event"],
            },
        ),
        Tool(
            name="get_webhook_details",
            description="Get webhook details",
            inputSchema={
                "type": "object",
                "properties": {
                    "webhook_id": {"type": "string", "description": "Webhook ID"},
                },
                "required": ["webhook_id"],
            },
        ),
        Tool(
            name="update_webhook",
            description="Update a webhook",
            inputSchema={
                "type": "object",
                "properties": {
                    "webhook_id": {"type": "string", "description": "Webhook ID"},
                    "name": {"type": "string", "description": "Webhook name"},
                    "target_url": {"type": "string", "description": "Target URL"},
                    "secret": {"type": "string", "description": "Webhook secret"},
                },
                "required": ["webhook_id"],
            },
        ),
        Tool(
            name="delete_webhook",
            description="Delete a webhook",
            inputSchema={
                "type": "object",
                "properties": {
                    "webhook_id": {"type": "string", "description": "Webhook ID"},
                },
                "required": ["webhook_id"],
            },
        ),
        # Advanced Features
        Tool(
            name="get_call_forwarding_settings",
            description="Get call forwarding settings for a user",
            inputSchema={
                "type": "object",
                "properties": {
                    "person_id": {"type": "string", "description": "User ID"},
                },
                "required": ["person_id"],
            },
        ),
        Tool(
            name="update_call_forwarding_settings",
            description="Update call forwarding settings",
            inputSchema={
                "type": "object",
                "properties": {
                    "person_id": {"type": "string", "description": "User ID"},
                    "always": {"type": "boolean", "description": "Forward always"},
                    "busy": {"type": "boolean", "description": "Forward when busy"},
                    "no_answer": {"type": "boolean", "description": "Forward when no answer"},
                    "destination": {"type": "string", "description": "Forward destination"},
                },
                "required": ["person_id"],
            },
        ),
        Tool(
            name="get_call_park_settings",
            description="Get the monitoring settings related to call park for "
            "a user (monitored call park extensions; Webex has no per-person "
            "call park settings resource)",
            inputSchema={
                "type": "object",
                "properties": {
                    "person_id": {"type": "string", "description": "User ID"},
                },
                "required": ["person_id"],
            },
        ),
        Tool(
            name="get_simultaneous_ring_settings",
            description="Get simultaneous ring settings for a user",
            inputSchema={
                "type": "object",
                "properties": {
                    "person_id": {"type": "string", "description": "User ID"},
                },
                "required": ["person_id"],
            },
        ),
        Tool(
            name="update_simultaneous_ring_settings",
            description="Update simultaneous ring settings",
            inputSchema={
                "type": "object",
                "properties": {
                    "person_id": {"type": "string", "description": "User ID"},
                    "enabled": {"type": "boolean", "description": "Enable simultaneous ring"},
                    "phone_numbers": {"type": "array", "items": {"type": "string"}, "description": "Phone numbers"},
                },
                "required": ["person_id"],
            },
        ),
    ]


_TOOL_SCHEMA_CACHE: dict[str, dict[str, Any]] = {}


async def _get_tool_schemas() -> dict[str, dict[str, Any]]:
    """Map of tool name -> inputSchema, built once from the registry."""
    if not _TOOL_SCHEMA_CACHE:
        for tool in await list_tools():
            _TOOL_SCHEMA_CACHE[tool.name] = tool.input_schema
    return _TOOL_SCHEMA_CACHE


def _coerce_arguments(
    schema: dict[str, Any], arguments: dict[str, Any]
) -> dict[str, Any]:
    """Best-effort coercion of argument values to their declared schema type.

    Real LLM clients occasionally send numbers/booleans as strings, numbers
    where strings are declared, or JSON-encoded text where an array/object is
    declared; the low-level MCP server performs no schema validation, so
    mismatches would otherwise surface as cryptic TypeErrors deep in the
    client layer. Values that cannot be coerced are left untouched for
    :func:`_check_argument_types` to report.
    """
    props = schema.get("properties", {})
    coerced = dict(arguments)
    for key, value in arguments.items():
        prop = props.get(key)
        if not isinstance(prop, dict):
            continue
        declared = prop.get("type")
        if (
            declared == "string"
            and isinstance(value, (int, float))
            and not isinstance(value, bool)
        ):
            # e.g. an extension sent as the number 1001.
            coerced[key] = str(value)
            continue
        if not isinstance(value, str):
            continue
        text = value.strip()
        try:
            if declared == "integer":
                coerced[key] = int(text)
            elif declared == "number":
                coerced[key] = float(text)
            elif declared == "boolean" and text.lower() in ("true", "false"):
                coerced[key] = text.lower() == "true"
            elif declared in ("array", "object"):
                parsed = json.loads(text)
                if (declared == "array" and isinstance(parsed, list)) or (
                    declared == "object" and isinstance(parsed, dict)
                ):
                    coerced[key] = parsed
        except ValueError:
            pass
    return coerced


def _type_matches(declared: str, value: Any) -> bool:
    """True when ``value`` satisfies the declared JSON-Schema type."""
    if declared == "string":
        return isinstance(value, str)
    if declared == "integer":
        # JSON Schema counts 5.0 as an integer; bool is not a number.
        return (isinstance(value, int) and not isinstance(value, bool)) or (
            isinstance(value, float) and value.is_integer()
        )
    if declared == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if declared == "boolean":
        return isinstance(value, bool)
    if declared == "array":
        return isinstance(value, list)
    if declared == "object":
        return isinstance(value, dict)
    return True  # unknown/unspecified declarations are not validated


def _check_argument_types(
    schema: dict[str, Any], arguments: dict[str, Any]
) -> list[str]:
    """Return human-readable descriptions of type-mismatched arguments.

    Runs after :func:`_coerce_arguments`, so anything still mismatched could
    not be coerced and would only fail later with a cryptic error deep inside
    the client layer. ``None`` values are treated as "not provided".
    """
    props = schema.get("properties", {})
    problems = []
    for key, value in arguments.items():
        prop = props.get(key)
        if value is None or not isinstance(prop, dict):
            continue
        declared = prop.get("type")
        if isinstance(declared, str) and not _type_matches(declared, value):
            problems.append(
                f"{key} (expected {declared}, got {type(value).__name__})"
            )
    return problems


async def call_tool(
    name: str, arguments: dict[str, Any] | None
) -> "Sequence[TextContent] | CallToolResult":
    """Handle tool calls"""
    # A tools/call may legally omit arguments entirely.
    arguments = arguments or {}

    # Validate required arguments against the tool's own inputSchema so a
    # missing field yields an actionable error instead of a bare KeyError.
    schema = (await _get_tool_schemas()).get(name)
    if schema is not None:
        missing = [
            key for key in schema.get("required", [])
            if arguments.get(key) is None
        ]
        if missing:
            return CallToolResult(
                content=[TextContent(
                    type="text",
                    text=(
                        f"Invalid arguments for {name}: missing required "
                        f"argument(s): {', '.join(missing)}"
                    ),
                )],
                is_error=True,
            )
        arguments = _coerce_arguments(schema, arguments)
        mistyped = _check_argument_types(schema, arguments)
        if mistyped:
            return CallToolResult(
                content=[TextContent(
                    type="text",
                    text=(
                        f"Invalid arguments for {name}: wrong type for "
                        f"argument(s): {'; '.join(mistyped)}"
                    ),
                )],
                is_error=True,
            )

    try:
        client = get_client()
    except ValueError as e:
        # Token not found - provide helpful error message
        return CallToolResult(
            content=[TextContent(
                type="text",
                text=f"Configuration error: {e!s}\n\n"
                     f"Please ensure WEBEX_ACCESS_TOKEN is set in:\n"
                     f"1. The .env file at: {find_env_file()}\n"
                     f"2. Or as an environment variable: WEBEX_ACCESS_TOKEN\n\n"
                     f"If using Claude Desktop, check your claude_desktop_config.json file."
            )],
            is_error=True,
        )

    try:
        if name == "test_connection":
            result = await client.test_connection()
            return [TextContent(type="text", text=format_json(result))]

        elif name == "get_organization_info":
            result = await client.get_organization_info()
            return [TextContent(type="text", text=format_json(result))]

        elif name == "list_locations":
            org_id = arguments.get("org_id")
            max_results = arguments.get("max_results", 100)
            result = await client.list_locations(org_id=org_id, max_results=max_results)
            return [TextContent(type="text", text=format_json(result))]

        elif name == "get_location_details":
            location_id = arguments["location_id"]
            result = await client.get_location_details(location_id)
            return [TextContent(type="text", text=format_json(result))]

        elif name == "list_users":
            org_id = arguments.get("org_id")
            location_id = arguments.get("location_id")
            max_results = arguments.get("max_results", 100)
            result = await client.list_users(
                org_id=org_id, location_id=location_id, max_results=max_results
            )
            return [TextContent(type="text", text=format_json(result))]

        elif name == "get_user_details":
            person_id = arguments["person_id"]
            result = await client.get_user_details(person_id)
            return [TextContent(type="text", text=format_json(result))]

        elif name == "get_user_by_email":
            email = arguments["email"]
            result = await client.get_user_by_email(email)
            if result:
                return [TextContent(type="text", text=format_json(result))]
            else:
                return [TextContent(type="text", text=f"User with email {email} not found")]

        elif name == "get_user_calling_settings":
            person_id = arguments["person_id"]
            result = await client.get_user_calling_settings(person_id)
            return [TextContent(type="text", text=format_json(result))]

        elif name == "list_call_queues":
            location_id = arguments.get("location_id")
            max_results = arguments.get("max_results", 100)
            result = await client.list_call_queues(location_id=location_id, max_results=max_results)
            return [TextContent(type="text", text=format_json(result))]

        elif name == "get_call_queue_details":
            location_id = arguments["location_id"]
            queue_id = arguments["queue_id"]
            result = await client.get_call_queue_details(location_id, queue_id)
            return [TextContent(type="text", text=format_json(result))]

        elif name == "list_auto_attendants":
            location_id = arguments.get("location_id")
            max_results = arguments.get("max_results", 100)
            result = await client.list_auto_attendants(
                location_id=location_id, max_results=max_results
            )
            return [TextContent(type="text", text=format_json(result))]

        elif name == "get_auto_attendant_details":
            location_id = arguments["location_id"]
            auto_attendant_id = arguments["auto_attendant_id"]
            result = await client.get_auto_attendant_details(location_id, auto_attendant_id)
            return [TextContent(type="text", text=format_json(result))]

        elif name == "get_call_history":
            person_id = arguments.get("person_id")
            location_id = arguments.get("location_id")
            start_time = arguments.get("start_time")
            end_time = arguments.get("end_time")
            max_results = arguments.get("max_results", 100)
            result = await client.get_call_history(
                person_id=person_id,
                location_id=location_id,
                start_time=start_time,
                end_time=end_time,
                max_results=max_results,
            )
            return [TextContent(type="text", text=format_json(result))]

        elif name == "search_users":
            query = arguments["query"]
            org_id = arguments.get("org_id")
            max_results = arguments.get("max_results", 100)
            result = await client.search_users(query=query, org_id=org_id, max_results=max_results)
            return [TextContent(type="text", text=format_json(result))]

        # License Management
        elif name == "list_licenses":
            org_id = arguments.get("org_id")
            max_results = arguments.get("max_results", 100)
            result = await client.list_licenses(org_id=org_id, max_results=max_results)
            return [TextContent(type="text", text=format_json(result))]

        elif name == "get_license_details":
            license_id = arguments["license_id"]
            result = await client.get_license_details(license_id)
            return [TextContent(type="text", text=format_json(result))]

        elif name == "list_user_licenses":
            person_id = arguments["person_id"]
            result = await client.list_user_licenses(person_id)
            return [TextContent(type="text", text=format_json(result))]

        elif name == "assign_license_to_user":
            person_id = arguments["person_id"]
            license_id = arguments["license_id"]
            result = await client.assign_license_to_user(person_id, license_id)
            return [TextContent(type="text", text=format_json(result))]

        elif name == "remove_license_from_user":
            person_id = arguments["person_id"]
            license_id = arguments["license_id"]
            result = await client.remove_license_from_user(person_id, license_id)
            return [TextContent(type="text", text=format_json(result))]

        # Device Management
        elif name == "list_devices":
            person_id = arguments.get("person_id")
            location_id = arguments.get("location_id")
            max_results = arguments.get("max_results", 100)
            result = await client.list_devices(
                person_id=person_id, location_id=location_id, max_results=max_results
            )
            return [TextContent(type="text", text=format_json(result))]

        elif name == "get_device_details":
            device_id = arguments["device_id"]
            result = await client.get_device_details(device_id)
            return [TextContent(type="text", text=format_json(result))]

        # Phone Numbers
        elif name == "list_phone_numbers":
            location_id = arguments.get("location_id")
            org_id = arguments.get("org_id")
            number = arguments.get("number")
            max_results = arguments.get("max_results", 100)
            result = await client.list_phone_numbers(
                location_id=location_id, org_id=org_id, number=number, max_results=max_results
            )
            return [TextContent(type="text", text=format_json(result))]

        elif name == "get_phone_number_details":
            phone_number = arguments["phone_number"]
            result = await client.get_phone_number_details(phone_number)
            return [TextContent(type="text", text=format_json(result))]

        # User Extension Management
        elif name == "update_user_extension":
            person_id = arguments["person_id"]
            extension = arguments.get("extension")
            first_name = arguments.get("first_name")
            last_name = arguments.get("last_name")
            phone_number = arguments.get("phone_number")
            mobile_number = arguments.get("mobile_number")
            location_id = arguments.get("location_id")
            result = await client.update_user_extension(
                person_id=person_id,
                extension=extension,
                first_name=first_name,
                last_name=last_name,
                phone_number=phone_number,
                mobile_number=mobile_number,
                location_id=location_id,
            )
            return [TextContent(type="text", text=format_json(result))]

        elif name == "assign_phone_number_to_user":
            person_id = arguments["person_id"]
            phone_number = arguments["phone_number"]
            result = await client.assign_phone_number_to_user(person_id, phone_number)
            return [TextContent(type="text", text=format_json(result))]

        elif name == "update_user_calling_features":
            person_id = arguments["person_id"]
            call_forwarding_enabled = arguments.get("call_forwarding_enabled")
            voicemail_enabled = arguments.get("voicemail_enabled")
            call_recording_enabled = arguments.get("call_recording_enabled")
            call_waiting_enabled = arguments.get("call_waiting_enabled")
            result = await client.update_user_calling_features(
                person_id=person_id,
                call_forwarding_enabled=call_forwarding_enabled,
                voicemail_enabled=voicemail_enabled,
                call_recording_enabled=call_recording_enabled,
                call_waiting_enabled=call_waiting_enabled,
            )
            return [TextContent(type="text", text=format_json(result))]

        # Reporting and Analytics
        elif name == "get_call_detail_records":
            start_time = arguments["start_time"]
            end_time = arguments["end_time"]
            person_id = arguments.get("person_id")
            location_id = arguments.get("location_id")
            max_results = arguments.get("max_results", 100)
            result = await client.get_call_detail_records(
                start_time=start_time,
                end_time=end_time,
                person_id=person_id,
                location_id=location_id,
                max_results=max_results,
            )
            return [TextContent(type="text", text=format_json(result))]

        elif name == "get_call_analytics":
            start_time = arguments["start_time"]
            end_time = arguments["end_time"]
            location_id = arguments.get("location_id")
            result = await client.get_call_analytics(
                start_time=start_time,
                end_time=end_time,
                location_id=location_id,
            )
            return [TextContent(type="text", text=format_json(result))]

        elif name == "get_queue_analytics":
            location_id = arguments["location_id"]
            queue_id = arguments["queue_id"]
            start_time = arguments["start_time"]
            end_time = arguments["end_time"]
            result = await client.get_queue_analytics(
                location_id=location_id,
                queue_id=queue_id,
                start_time=start_time,
                end_time=end_time,
            )
            return [TextContent(type="text", text=format_json(result))]

        # Additional Data Retrieval
        elif name == "list_trunk_groups":
            location_name = arguments.get("location_name")
            max_results = arguments.get("max_results", 100)
            result = await client.list_trunk_groups(
                location_name=location_name, max_results=max_results
            )
            return [TextContent(type="text", text=format_json(result))]

        elif name == "get_trunk_group_details":
            trunk_group_id = arguments["trunk_group_id"]
            result = await client.get_trunk_group_details(trunk_group_id)
            return [TextContent(type="text", text=format_json(result))]

        elif name == "list_hunt_groups":
            location_id = arguments.get("location_id")
            max_results = arguments.get("max_results", 100)
            result = await client.list_hunt_groups(location_id=location_id, max_results=max_results)
            return [TextContent(type="text", text=format_json(result))]

        elif name == "get_hunt_group_details":
            location_id = arguments["location_id"]
            hunt_group_id = arguments["hunt_group_id"]
            result = await client.get_hunt_group_details(location_id, hunt_group_id)
            return [TextContent(type="text", text=format_json(result))]

        elif name == "list_call_park_extensions":
            location_id = arguments.get("location_id")
            max_results = arguments.get("max_results", 100)
            result = await client.list_call_park_extensions(
                location_id=location_id, max_results=max_results
            )
            return [TextContent(type="text", text=format_json(result))]

        elif name == "get_location_features":
            location_id = arguments["location_id"]
            result = await client.get_location_features(location_id)
            return [TextContent(type="text", text=format_json(result))]

        # Enhanced Device Management
        elif name == "associate_device_to_user":
            device_id = arguments["device_id"]
            person_id = arguments["person_id"]
            result = await client.associate_device_to_user(device_id, person_id)
            return [TextContent(type="text", text=format_json(result))]

        elif name == "unassociate_device":
            device_id = arguments["device_id"]
            result = await client.unassociate_device(device_id)
            return [TextContent(type="text", text=format_json(result))]

        elif name == "provision_device":
            person_id = arguments["person_id"]
            mac_address = arguments.get("mac_address")
            model = arguments.get("model")
            result = await client.provision_device(
                person_id, mac_address=mac_address, model=model
            )
            return [TextContent(type="text", text=format_json(result))]

        elif name == "activate_device":
            person_id = arguments["person_id"]
            result = await client.activate_device(person_id)
            return [TextContent(type="text", text=format_json(result))]

        elif name == "generate_activation_code":
            person_id = arguments["person_id"]
            result = await client.generate_activation_code(person_id=person_id)
            return [TextContent(type="text", text=format_json(result))]

        elif name == "create_device_by_mac":
            mac_address = arguments["mac_address"]
            model = arguments["model"]
            person_id = arguments.get("person_id")
            workspace_id = arguments.get("workspace_id")
            result = await client.create_device_by_mac(
                mac_address=mac_address,
                model=model,
                person_id=person_id,
                workspace_id=workspace_id,
            )
            return [TextContent(type="text", text=format_json(result))]

        elif name == "deactivate_device":
            device_id = arguments["device_id"]
            result = await client.deactivate_device(device_id)
            return [TextContent(type="text", text=format_json(result))]

        elif name == "get_device_associations":
            device_id = arguments["device_id"]
            result = await client.get_device_associations(device_id)
            return [TextContent(type="text", text=format_json(result))]

        elif name == "list_user_devices":
            person_id = arguments["person_id"]
            result = await client.list_user_devices(person_id)
            return [TextContent(type="text", text=format_json(result))]

        # Location CRUD
        elif name == "create_location":
            location_name = arguments["name"]
            address = arguments["address"]
            time_zone = arguments["time_zone"]
            preferred_language = arguments["preferred_language"]
            announcement_language = arguments.get("announcement_language")
            org_id = arguments.get("org_id")
            result = await client.create_location(
                name=location_name,
                address=address,
                time_zone=time_zone,
                preferred_language=preferred_language,
                announcement_language=announcement_language,
                org_id=org_id,
            )
            return [TextContent(type="text", text=format_json(result))]

        elif name == "update_location":
            location_id = arguments["location_id"]
            location_name = arguments.get("name")
            address = arguments.get("address")
            time_zone = arguments.get("time_zone")
            preferred_language = arguments.get("preferred_language")
            result = await client.update_location(
                location_id=location_id,
                name=location_name,
                address=address,
                time_zone=time_zone,
                preferred_language=preferred_language,
            )
            return [TextContent(type="text", text=format_json(result))]

        elif name == "delete_location":
            location_id = arguments["location_id"]
            result = await client.delete_location(location_id)
            return [TextContent(type="text", text=format_json(result))]

        # User CRUD
        elif name == "create_user":
            emails = arguments["emails"]
            display_name = arguments["display_name"]
            first_name = arguments.get("first_name")
            last_name = arguments.get("last_name")
            org_id = arguments.get("org_id")
            location_id = arguments.get("location_id")
            result = await client.create_user(
                emails=emails,
                display_name=display_name,
                first_name=first_name,
                last_name=last_name,
                org_id=org_id,
                location_id=location_id,
            )
            return [TextContent(type="text", text=format_json(result))]

        elif name == "update_user":
            person_id = arguments["person_id"]
            display_name = arguments.get("display_name")
            first_name = arguments.get("first_name")
            last_name = arguments.get("last_name")
            emails = arguments.get("emails")
            location_id = arguments.get("location_id")
            result = await client.update_user(
                person_id=person_id,
                display_name=display_name,
                first_name=first_name,
                last_name=last_name,
                emails=emails,
                location_id=location_id,
            )
            return [TextContent(type="text", text=format_json(result))]

        elif name == "delete_user":
            person_id = arguments["person_id"]
            result = await client.delete_user(person_id)
            return [TextContent(type="text", text=format_json(result))]

        # Call Queue Management
        elif name == "create_call_queue":
            queue_name = arguments["name"]
            location_id = arguments["location_id"]
            call_policies = arguments["call_policies"]
            queue_settings = arguments["queue_settings"]
            agents = arguments["agents"]
            phone_number = arguments.get("phone_number")
            extension = arguments.get("extension")
            result = await client.create_call_queue(
                name=queue_name,
                location_id=location_id,
                call_policies=call_policies,
                queue_settings=queue_settings,
                agents=agents,
                phone_number=phone_number,
                extension=extension,
            )
            return [TextContent(type="text", text=format_json(result))]

        elif name == "update_call_queue":
            location_id = arguments["location_id"]
            queue_id = arguments["queue_id"]
            queue_name = arguments.get("name")
            phone_number = arguments.get("phone_number")
            extension = arguments.get("extension")
            call_policies = arguments.get("call_policies")
            queue_settings = arguments.get("queue_settings")
            result = await client.update_call_queue(
                location_id=location_id,
                queue_id=queue_id,
                name=queue_name,
                phone_number=phone_number,
                extension=extension,
                call_policies=call_policies,
                queue_settings=queue_settings,
            )
            return [TextContent(type="text", text=format_json(result))]

        elif name == "delete_call_queue":
            location_id = arguments["location_id"]
            queue_id = arguments["queue_id"]
            result = await client.delete_call_queue(location_id, queue_id)
            return [TextContent(type="text", text=format_json(result))]

        elif name == "add_agent_to_queue":
            location_id = arguments["location_id"]
            queue_id = arguments["queue_id"]
            person_id = arguments["person_id"]
            result = await client.add_agent_to_queue(location_id, queue_id, person_id)
            return [TextContent(type="text", text=format_json(result))]

        elif name == "remove_agent_from_queue":
            location_id = arguments["location_id"]
            queue_id = arguments["queue_id"]
            person_id = arguments["person_id"]
            result = await client.remove_agent_from_queue(location_id, queue_id, person_id)
            return [TextContent(type="text", text=format_json(result))]

        elif name == "list_queue_agents":
            location_id = arguments["location_id"]
            queue_id = arguments["queue_id"]
            result = await client.list_queue_agents(location_id, queue_id)
            return [TextContent(type="text", text=format_json(result))]

        # Auto Attendant CRUD
        elif name == "create_auto_attendant":
            aa_name = arguments["name"]
            location_id = arguments["location_id"]
            business_schedule = arguments["business_schedule"]
            business_hours_menu = arguments["business_hours_menu"]
            after_hours_menu = arguments["after_hours_menu"]
            phone_number = arguments.get("phone_number")
            extension = arguments.get("extension")
            result = await client.create_auto_attendant(
                name=aa_name,
                location_id=location_id,
                business_schedule=business_schedule,
                business_hours_menu=business_hours_menu,
                after_hours_menu=after_hours_menu,
                phone_number=phone_number,
                extension=extension,
            )
            return [TextContent(type="text", text=format_json(result))]

        elif name == "update_auto_attendant":
            location_id = arguments["location_id"]
            auto_attendant_id = arguments["auto_attendant_id"]
            aa_name = arguments.get("name")
            phone_number = arguments.get("phone_number")
            extension = arguments.get("extension")
            business_schedule = arguments.get("business_schedule")
            business_hours_menu = arguments.get("business_hours_menu")
            after_hours_menu = arguments.get("after_hours_menu")
            result = await client.update_auto_attendant(
                location_id=location_id,
                auto_attendant_id=auto_attendant_id,
                name=aa_name,
                phone_number=phone_number,
                extension=extension,
                business_schedule=business_schedule,
                business_hours_menu=business_hours_menu,
                after_hours_menu=after_hours_menu,
            )
            return [TextContent(type="text", text=format_json(result))]

        elif name == "delete_auto_attendant":
            location_id = arguments["location_id"]
            auto_attendant_id = arguments["auto_attendant_id"]
            result = await client.delete_auto_attendant(location_id, auto_attendant_id)
            return [TextContent(type="text", text=format_json(result))]

        # Hunt Group CRUD
        elif name == "create_hunt_group":
            group_name = arguments["name"]
            location_id = arguments["location_id"]
            call_policies = arguments["call_policies"]
            agents = arguments["agents"]
            phone_number = arguments.get("phone_number")
            extension = arguments.get("extension")
            result = await client.create_hunt_group(
                name=group_name,
                location_id=location_id,
                call_policies=call_policies,
                agents=agents,
                phone_number=phone_number,
                extension=extension,
            )
            return [TextContent(type="text", text=format_json(result))]

        elif name == "update_hunt_group":
            location_id = arguments["location_id"]
            hunt_group_id = arguments["hunt_group_id"]
            group_name = arguments.get("name")
            phone_number = arguments.get("phone_number")
            extension = arguments.get("extension")
            call_policies = arguments.get("call_policies")
            result = await client.update_hunt_group(
                location_id=location_id,
                hunt_group_id=hunt_group_id,
                name=group_name,
                phone_number=phone_number,
                extension=extension,
                call_policies=call_policies,
            )
            return [TextContent(type="text", text=format_json(result))]

        elif name == "delete_hunt_group":
            location_id = arguments["location_id"]
            hunt_group_id = arguments["hunt_group_id"]
            result = await client.delete_hunt_group(location_id, hunt_group_id)
            return [TextContent(type="text", text=format_json(result))]

        elif name == "add_member_to_hunt_group":
            location_id = arguments["location_id"]
            hunt_group_id = arguments["hunt_group_id"]
            person_id = arguments["person_id"]
            result = await client.add_member_to_hunt_group(
                location_id, hunt_group_id, person_id
            )
            return [TextContent(type="text", text=format_json(result))]

        elif name == "remove_member_from_hunt_group":
            location_id = arguments["location_id"]
            hunt_group_id = arguments["hunt_group_id"]
            person_id = arguments["person_id"]
            result = await client.remove_member_from_hunt_group(
                location_id, hunt_group_id, person_id
            )
            return [TextContent(type="text", text=format_json(result))]

        # Enhanced Phone Number Management
        elif name == "unassign_phone_number":
            phone_number = arguments["phone_number"]
            result = await client.unassign_phone_number(phone_number)
            return [TextContent(type="text", text=format_json(result))]

        elif name == "assign_phone_number_to_location":
            phone_number = arguments["phone_number"]
            location_id = arguments["location_id"]
            result = await client.assign_phone_number_to_location(phone_number, location_id)
            return [TextContent(type="text", text=format_json(result))]

        elif name == "search_available_phone_numbers":
            location_id = arguments["location_id"]
            area_code = arguments.get("area_code")
            state = arguments.get("state")
            max_results = arguments.get("max_results", 100)
            result = await client.search_available_phone_numbers(
                location_id=location_id,
                area_code=area_code,
                state=state,
                max_results=max_results,
            )
            return [TextContent(type="text", text=format_json(result))]

        # Voicemail Management
        elif name == "get_user_voicemail_settings":
            person_id = arguments["person_id"]
            result = await client.get_user_voicemail_settings(person_id)
            return [TextContent(type="text", text=format_json(result))]

        elif name == "update_user_voicemail_settings":
            person_id = arguments["person_id"]
            enabled = arguments.get("enabled")
            settings = arguments.get("settings")
            pin = arguments.get("pin")
            result = await client.update_user_voicemail_settings(
                person_id=person_id, enabled=enabled, settings=settings, pin=pin
            )
            return [TextContent(type="text", text=format_json(result))]

        elif name == "list_voicemail_messages":
            max_results = arguments.get("max_results", 100)
            result = await client.list_voicemail_messages(max_results=max_results)
            return [TextContent(type="text", text=format_json(result))]

        elif name == "get_voicemail_message":
            message_id = arguments["message_id"]
            result = await client.get_voicemail_message(message_id)
            return [TextContent(type="text", text=format_json(result))]

        elif name == "delete_voicemail_message":
            message_id = arguments["message_id"]
            result = await client.delete_voicemail_message(message_id)
            return [TextContent(type="text", text=format_json(result))]

        # Call Recording Management
        elif name == "list_call_recordings":
            start_time = arguments.get("start_time")
            end_time = arguments.get("end_time")
            person_id = arguments.get("person_id")
            max_results = arguments.get("max_results", 100)
            result = await client.list_call_recordings(
                start_time=start_time,
                end_time=end_time,
                person_id=person_id,
                max_results=max_results,
            )
            return [TextContent(type="text", text=format_json(result))]

        elif name == "get_call_recording":
            recording_id = arguments["recording_id"]
            result = await client.get_call_recording(recording_id)
            return [TextContent(type="text", text=format_json(result))]

        # Enhanced Reporting
        elif name == "export_call_records":
            start_time = arguments["start_time"]
            end_time = arguments["end_time"]
            format_type = arguments.get("format", "csv")
            location_id = arguments.get("location_id")
            result = await client.export_call_records(
                start_time=start_time,
                end_time=end_time,
                format=format_type,
                location_id=location_id,
            )
            return [TextContent(type="text", text=format_json(result))]

        elif name == "get_real_time_call_metrics":
            location_id = arguments.get("location_id")
            result = await client.get_real_time_call_metrics(location_id=location_id)
            return [TextContent(type="text", text=format_json(result))]

        elif name == "get_call_statistics":
            start_time = arguments["start_time"]
            end_time = arguments["end_time"]
            location_id = arguments.get("location_id")
            group_by = arguments.get("group_by")
            result = await client.get_call_statistics(
                start_time=start_time,
                end_time=end_time,
                location_id=location_id,
                group_by=group_by,
            )
            return [TextContent(type="text", text=format_json(result))]

        elif name == "get_user_call_statistics":
            person_id = arguments["person_id"]
            start_time = arguments["start_time"]
            end_time = arguments["end_time"]
            result = await client.get_user_call_statistics(
                person_id=person_id, start_time=start_time, end_time=end_time
            )
            return [TextContent(type="text", text=format_json(result))]

        elif name == "get_call_statistics_from_cdr":
            person_id = arguments.get("person_id")
            location_id = arguments.get("location_id")
            start_time = arguments.get("start_time")
            end_time = arguments.get("end_time")
            result = await client.get_call_statistics_from_cdr(
                person_id=person_id,
                location_id=location_id,
                start_time=start_time,
                end_time=end_time,
            )
            return [TextContent(type="text", text=format_json(result))]

        elif name == "get_call_statistics_by_state":
            state = arguments["state"]
            start_time = arguments.get("start_time")
            end_time = arguments.get("end_time")
            direction = arguments.get("direction")
            result = await client.get_call_statistics_by_state(
                state=state,
                start_time=start_time,
                end_time=end_time,
                direction=direction,
            )
            return [TextContent(type="text", text=format_json(result))]

        # Webhook Management
        elif name == "list_webhooks":
            max_results = arguments.get("max_results", 100)
            result = await client.list_webhooks(max_results=max_results)
            return [TextContent(type="text", text=format_json(result))]

        elif name == "create_webhook":
            webhook_name = arguments["name"]
            target_url = arguments["target_url"]
            resource = arguments["resource"]
            event = arguments["event"]
            secret = arguments.get("secret")
            result = await client.create_webhook(
                name=webhook_name, target_url=target_url, resource=resource,
                event=event, secret=secret,
            )
            return [TextContent(type="text", text=format_json(result))]

        elif name == "get_webhook_details":
            webhook_id = arguments["webhook_id"]
            result = await client.get_webhook_details(webhook_id)
            return [TextContent(type="text", text=format_json(result))]

        elif name == "update_webhook":
            webhook_id = arguments["webhook_id"]
            webhook_name = arguments.get("name")
            target_url = arguments.get("target_url")
            secret = arguments.get("secret")
            result = await client.update_webhook(
                webhook_id=webhook_id, name=webhook_name, target_url=target_url,
                secret=secret,
            )
            return [TextContent(type="text", text=format_json(result))]

        elif name == "delete_webhook":
            webhook_id = arguments["webhook_id"]
            result = await client.delete_webhook(webhook_id)
            return [TextContent(type="text", text=format_json(result))]

        # Advanced Features
        elif name == "get_call_forwarding_settings":
            person_id = arguments["person_id"]
            result = await client.get_call_forwarding_settings(person_id)
            return [TextContent(type="text", text=format_json(result))]

        elif name == "update_call_forwarding_settings":
            person_id = arguments["person_id"]
            always = arguments.get("always")
            busy = arguments.get("busy")
            no_answer = arguments.get("no_answer")
            destination = arguments.get("destination")
            result = await client.update_call_forwarding_settings(
                person_id=person_id,
                always=always,
                busy=busy,
                no_answer=no_answer,
                destination=destination,
            )
            return [TextContent(type="text", text=format_json(result))]

        elif name == "get_call_park_settings":
            person_id = arguments["person_id"]
            result = await client.get_call_park_settings(person_id)
            return [TextContent(type="text", text=format_json(result))]

        elif name == "get_simultaneous_ring_settings":
            person_id = arguments["person_id"]
            result = await client.get_simultaneous_ring_settings(person_id)
            return [TextContent(type="text", text=format_json(result))]

        elif name == "update_simultaneous_ring_settings":
            person_id = arguments["person_id"]
            enabled = arguments.get("enabled")
            phone_numbers = arguments.get("phone_numbers")
            result = await client.update_simultaneous_ring_settings(
                person_id=person_id, enabled=enabled, phone_numbers=phone_numbers
            )
            return [TextContent(type="text", text=format_json(result))]

        else:
            return CallToolResult(
                content=[TextContent(type="text", text=f"Unknown tool: {name}")],
                is_error=True,
            )

    except Exception as e:
        error_msg = f"Error calling {name}: {e!s}"
        return CallToolResult(
            content=[TextContent(type="text", text=error_msg)],
            is_error=True,
        )


async def _on_list_tools(
    _ctx: Any, _params: "PaginatedRequestParams | None"
) -> ListToolsResult:
    """mcp>=2.0 request handler adapter for tools/list."""
    return ListToolsResult(tools=await list_tools())


async def _on_call_tool(_ctx: Any, params: CallToolRequestParams) -> CallToolResult:
    """mcp>=2.0 request handler adapter for tools/call."""
    result = await call_tool(params.name, params.arguments or {})
    if isinstance(result, CallToolResult):
        return result
    return CallToolResult(content=list(result))


server.add_request_handler("tools/list", PaginatedRequestParams, _on_list_tools)
server.add_request_handler("tools/call", CallToolRequestParams, _on_call_tool)


_USAGE = """mcp-webexcalling — MCP server for Webex Calling administration

Usage:
  mcp-webexcalling               Run the MCP server (how MCP clients start it)
  mcp-webexcalling setup         Sign in to Webex and store credentials
  mcp-webexcalling doctor        Check the installation, sign-in, and permissions
  mcp-webexcalling logout        Remove stored credentials
  mcp-webexcalling print-config  Show configuration to paste into an MCP client
  mcp-webexcalling --version     Show the version

Setup options:
  --trial        Skip the menu and paste a short-lived token
  --oauth        Skip the menu and set up a sign-in that renews itself
  --no-browser   Print the sign-in address instead of opening a browser
                 (for remote sessions, VDI, or restricted networks)
"""


def format_json(data: Any) -> str:
    """Format data as JSON string"""
    return json.dumps(data, indent=2, default=str)


async def main():
    """Main entry point for the MCP server"""
    _configure_logging()
    logger.info("Starting Webex Calling MCP server")
    try:
        async with stdio_server() as (read_stream, write_stream):
            await server.run(
                read_stream,
                write_stream,
                server.create_initialization_options(),
            )
    finally:
        if webex_client is not None:
            await webex_client.aclose()


def cli(argv: list[str] | None = None) -> int:
    """Console-script entry point (see ``[project.scripts]``).

    With no arguments this runs the MCP server over stdio, which is how every
    MCP client launches it — that behaviour must never change. Subcommands
    are for humans in a terminal.
    """
    argv = sys.argv[1:] if argv is None else argv

    if not argv:
        asyncio.run(main())
        return 0

    from . import __version__

    first = argv[0]
    if first in ("-V", "--version", "version"):
        print(f"mcp-webexcalling {__version__}")
        return 0

    if first in ("-h", "--help", "help"):
        print(_USAGE)
        return 0

    commands = {"setup", "doctor", "logout", "print-config"}
    if first not in commands:
        print(
            f"mcp-webexcalling: unknown argument '{first}'.\n\n{_USAGE}",
            file=sys.stderr,
        )
        return 2

    from . import wizard

    rest = argv[1:]
    try:
        if first == "setup":
            mode = None
            if "--trial" in rest:
                mode = "trial"
            elif "--oauth" in rest:
                mode = "oauth"
            return wizard.cmd_setup(no_browser="--no-browser" in rest, mode=mode)
        if first == "doctor":
            return wizard.cmd_doctor()
        if first == "logout":
            return wizard.cmd_logout()
        return wizard.cmd_print_config()
    except wizard.WizardError as e:
        print(f"\n{e}\n", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nCancelled. Nothing was saved.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(cli())

