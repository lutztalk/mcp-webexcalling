# Usage Guide

Example conversations and workflows for the Webex Calling MCP server, once it
is connected to an MCP client such as Claude Desktop.

- Installing and connecting: [README quickstart](README.md#quickstart) /
  [SETUP.md](SETUP.md)
- Complete reference of all **90 tools** (arguments and descriptions,
  generated from the code): **[docs/TOOLS.md](docs/TOOLS.md)**

You don't call tools by name in conversation — just ask in plain language and
the assistant picks the right tool. The tool names below are shown so you can
find them in the reference.

## First conversation: sanity check

> *"Test the Webex connection."*

Runs `test_connection`, which reports whether the token works, who it
authenticates as, and whether admin/organization access is available. Start
here whenever something seems off — it turns 401/403 mysteries into a clear
diagnosis.

For anything it cannot explain, run `mcp-webexcalling doctor` in a terminal:
it additionally checks where your credentials came from, when they expire,
whether renewal is working, and which permissions are missing.

## Exploring your organization

> *"What's my Webex organization information?"*
> *"List all locations."*
> *"What calling features are configured at the Main Office location?"*

Uses `get_organization_info`, `list_locations`, `get_location_details`, and
`get_location_features` (which summarizes a location's queues, hunt groups,
auto attendants, and call park extensions in one shot).

## Users

> *"Find the user with email john.doe@example.com."*
> *"Search for users named Jane."*
> *"What are the calling settings for john.doe@example.com?"*
> *"Set extension 1042 for user Jane Smith."*

Uses `get_user_by_email`, `search_users` (matches **display name or email** —
the Webex API cannot search by extension), `get_user_calling_settings`, and
`update_user_extension`. User creation/deletion (`create_user`,
`delete_user`) and license assignment (`assign_license_to_user`) are available
too.

## Phone numbers

> *"List all phone numbers at location Main Office."*
> *"Which numbers are unassigned at Main Office?"*
> *"Assign +14085551234 to john.doe@example.com."*

Uses `list_phone_numbers`, `search_available_phone_numbers` (lists unassigned
numbers your org **already owns** — the public API cannot purchase new
numbers), and `assign_phone_number_to_user`.

## Devices

> *"Generate an activation code for john.doe@example.com."*
> *"Create a device with MAC address AA:BB:CC:DD:EE:FF, model 'Cisco 8841', for Jane."*
> *"What devices does John have?"*

Uses `generate_activation_code`, `create_device_by_mac` (MAC accepted with or
without separators, normalized to 12 hex digits), and `list_user_devices`.

Notes that come from the Webex API itself:

- Activation codes are **short-lived (days)** — the `expiryTime` in the
  response is authoritative. Have the user enter the code on the device
  promptly.
- Devices **cannot be reassigned in place**; *"move this device to Jane"*
  (`associate_device_to_user`) deletes the device and generates an activation
  code for the new owner, which must be entered on the device.

## Call queues, auto attendants, hunt groups

> *"What call queues do we have?"*
> *"Show me details for the Support queue at Main Office."*
> *"Add jane.smith@example.com as an agent to the Support queue."*
> *"Create a hunt group called Escalations at Main Office ringing John and Jane."*

Uses `list_call_queues`, `get_call_queue_details`, `add_agent_to_queue`,
`create_hunt_group`, and friends. Detail and write operations are
**location-scoped** — the Webex API addresses a queue by location + queue, so
the assistant may first look up the location. Creating queues, auto
attendants, and hunt groups requires the same fields the API requires (e.g.
call policies and at least a phone number or extension); the assistant will
ask for what's missing.

## Call history & analytics

> *"Get call statistics for the last 24 hours."*
> *"Show me call history for john.doe@example.com since yesterday."*
> *"How many calls to North Carolina were made in the last 48 hours?"*

Uses `get_call_statistics_from_cdr`, `get_call_history`,
`get_call_statistics_by_state`, and related tools.

**The window is short by API design:** all of these read the Webex Detailed
Call History feed, which only accepts ranges **between 48 hours and 5 minutes
ago**. Tools whose times are optional pick a valid window automatically when
the times are omitted. An explicit out-of-window range (e.g. "last month") is
**rejected** by most tools — the error spells out which bound is out of
range — while the statistics tools (`get_call_statistics_from_cdr`,
`get_user_call_statistics`, `get_call_statistics_by_state`) **clamp** a
supplied range into the window instead. The feed also requires the "Webex
Calling Detailed Call History API access" role in Control Hub. *"Export the
last 48 hours of calls as CSV"* (`export_call_records`) builds the CSV
locally from the same feed.

## Voicemail

> *"Enable voicemail for john.doe@example.com."*
> *"List my voicemail messages."*

Per-user voicemail **settings** are admin-manageable
(`get/update_user_voicemail_settings`). Voicemail **messages**, however, are
me-scoped by the Webex API: `list_voicemail_messages` reads the
**authenticated user's** mailbox (the token owner's), not other users'.

## Webhooks

> *"Create a webhook that sends telephony call events to https://example.com/hook."*

Uses `create_webhook` / `list_webhooks` / etc. These manage webhook
*registrations*; the events are delivered to the HTTPS receiver you specify —
this stdio server does not itself receive or process events.

## Troubleshooting a conversation

- **401 errors** — personal access tokens expire after 12 hours; run
  `test_connection`, then mint a fresh token if needed.
- **403 errors** — the token lacks admin scopes or roles (bot tokens always
  403 on Calling admin APIs). See
  [README — Authentication & tokens](README.md#authentication--tokens).
- **Empty analytics** — check the requested range against the 48-hour CDR
  window above.
- More in [SETUP.md — Troubleshooting](SETUP.md#troubleshooting).
