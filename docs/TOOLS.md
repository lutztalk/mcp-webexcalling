# Tool Reference

<!-- GENERATED FILE - do not edit by hand. Regenerate with: python scripts/generate_tool_docs.py -->

The server registers **90 tools**. This reference is generated directly from the tool registrations in [`mcp_webexcalling/server.py`](../mcp_webexcalling/server.py) — names, descriptions, and argument lists always match the running server.

Arguments marked *(required)* must be supplied; everything else is optional. Each tool's full JSON schema (types, defaults, examples) is available at runtime via MCP `tools/list`.

## Diagnostics (1)

| Tool | Arguments | Description |
| --- | --- | --- |
| `test_connection` | — | Verify the Webex access token works and report who it authenticates as and whether admin/org access is available. Use this first to diagnose configuration or permission problems. |

## Organizations & Locations (7)

| Tool | Arguments | Description |
| --- | --- | --- |
| `get_organization_info` | — | Get information about your Webex organization |
| `list_locations` | `org_id`, `max_results` | List all locations in your Webex organization |
| `get_location_details` | `location_id` *(required)* | Get detailed information about a specific location |
| `get_location_features` | `location_id` *(required)* | Summarize calling features configured at a location (queues, hunt groups, auto attendants, call park extensions) |
| `create_location` | `name` *(required)*, `address` *(required)*, `time_zone` *(required)*, `preferred_language` *(required)*, `announcement_language`, `org_id` | Create a new location (the Webex API requires name, address, time zone and preferred language) |
| `update_location` | `location_id` *(required)*, `name`, `address`, `time_zone`, `preferred_language` | Update a location |
| `delete_location` | `location_id` *(required)* | Delete a location |

## Users (9)

| Tool | Arguments | Description |
| --- | --- | --- |
| `list_users` | `org_id`, `location_id`, `max_results` | List users in your Webex organization |
| `get_user_details` | `person_id` *(required)* | Get detailed information about a specific user by ID |
| `get_user_by_email` | `email` *(required)* | Get user information by email address |
| `search_users` | `query` *(required)*, `org_id`, `max_results` | Search for users by display name or email address |
| `get_user_calling_settings` | `person_id` *(required)* | Get calling settings for a specific user |
| `update_user_extension` | `person_id` *(required)*, `extension`, `first_name`, `last_name`, `phone_number`, `mobile_number`, `location_id` | Update user extension and calling settings |
| `create_user` | `emails` *(required)*, `display_name` *(required)*, `first_name`, `last_name`, `org_id`, `location_id` | Create a new user |
| `update_user` | `person_id` *(required)*, `display_name`, `first_name`, `last_name`, `emails`, `location_id` | Update a user |
| `delete_user` | `person_id` *(required)* | Delete a user |

## Licenses (5)

| Tool | Arguments | Description |
| --- | --- | --- |
| `list_licenses` | `org_id`, `max_results` | List all licenses in your organization |
| `get_license_details` | `license_id` *(required)* | Get details about a specific license |
| `list_user_licenses` | `person_id` *(required)* | List licenses assigned to a user |
| `assign_license_to_user` | `person_id` *(required)*, `license_id` *(required)* | Assign a license to a user |
| `remove_license_from_user` | `person_id` *(required)*, `license_id` *(required)* | Remove a license from a user |

## Phone Numbers (6)

| Tool | Arguments | Description |
| --- | --- | --- |
| `list_phone_numbers` | `location_id`, `org_id`, `number`, `max_results` | List phone numbers in your organization |
| `get_phone_number_details` | `phone_number` *(required)* | Get details about a specific phone number (looked up via the org numbers list; numbers have no per-ID endpoint) |
| `assign_phone_number_to_user` | `person_id` *(required)*, `phone_number` *(required)* | Assign a phone number to a user |
| `unassign_phone_number` | `phone_number` *(required)* | Unassign a phone number from the person who owns it (via a People update; numbers have no per-ID endpoint) |
| `assign_phone_number_to_location` | `phone_number` *(required)*, `location_id` *(required)* | Add a phone number to a location (POST /telephony/config/locations/{id}/numbers) |
| `search_available_phone_numbers` | `location_id` *(required)*, `area_code`, `state`, `max_results` | Search unassigned phone numbers the organization already owns at a location (area_code/state are local filters; the Webex API cannot shop for new numbers) |

## Devices (11)

| Tool | Arguments | Description |
| --- | --- | --- |
| `list_devices` | `person_id`, `location_id`, `max_results` | List devices in your organization |
| `get_device_details` | `device_id` *(required)* | Get details about a specific device |
| `get_device_associations` | `device_id` *(required)* | Get device associations and status |
| `list_user_devices` | `person_id` *(required)* | List all devices associated with a user |
| `generate_activation_code` | `person_id` *(required)* | Generate an activation code for a new device registration. Only requires personId - no MAC address needed. |
| `create_device_by_mac` | `mac_address` *(required)*, `model` *(required)*, `person_id` *(required)*, `workspace_id` | Create/provision a device by MAC address. Requires a 12-digit MAC address, device model, and an owner (person_id, or workspace_id instead). |
| `provision_device` | `person_id` *(required)*, `mac_address`, `model` | Provision a device for a user: with mac_address+model the device is created by MAC; otherwise an activation code is generated for manual onboarding |
| `activate_device` | `person_id` *(required)* | Generate a device activation code for a user (the Webex API has no per-device activate action; devices are activated by entering a code) |
| `deactivate_device` | `device_id` *(required)* | Deactivate (remove) a device — DELETE /devices/{id}; the Webex API has no deactivate action, re-onboard later with an activation code |
| `associate_device_to_user` | `device_id` *(required)*, `person_id` *(required)* | Re-home a device to a different user (deletes the device and generates an activation code for the new owner; the Webex API cannot reassign devices in place) |
| `unassociate_device` | `device_id` *(required)* | Remove a device from Webex (DELETE; the only way the API detaches a device from its owner) |

## Call Queues (8)

| Tool | Arguments | Description |
| --- | --- | --- |
| `list_call_queues` | `location_id`, `max_results` | List all call queues in your organization |
| `get_call_queue_details` | `location_id` *(required)*, `queue_id` *(required)* | Get detailed information about a specific call queue (the Webex API scopes queue details to a location) |
| `create_call_queue` | `name` *(required)*, `location_id` *(required)*, `call_policies` *(required)*, `queue_settings` *(required)*, `agents` *(required)*, `phone_number`, `extension` | Create a new call queue. The Webex API requires callPolicies, queueSettings, agents, and at least one of phone_number or extension. |
| `update_call_queue` | `location_id` *(required)*, `queue_id` *(required)*, `name`, `phone_number`, `extension`, `call_policies`, `queue_settings` | Update a call queue (location-scoped) |
| `delete_call_queue` | `location_id` *(required)*, `queue_id` *(required)* | Delete a call queue (location-scoped) |
| `list_queue_agents` | `location_id` *(required)*, `queue_id` *(required)* | List all agents in a call queue (location-scoped) |
| `add_agent_to_queue` | `location_id` *(required)*, `queue_id` *(required)*, `person_id` *(required)* | Add an agent to a call queue (location-scoped) |
| `remove_agent_from_queue` | `location_id` *(required)*, `queue_id` *(required)*, `person_id` *(required)* | Remove an agent from a call queue (location-scoped) |

## Auto Attendants (5)

| Tool | Arguments | Description |
| --- | --- | --- |
| `list_auto_attendants` | `location_id`, `max_results` | List all auto attendants in your organization |
| `get_auto_attendant_details` | `location_id` *(required)*, `auto_attendant_id` *(required)* | Get detailed information about a specific auto attendant (the Webex API scopes auto attendant details to a location) |
| `create_auto_attendant` | `name` *(required)*, `location_id` *(required)*, `business_schedule` *(required)*, `business_hours_menu` *(required)*, `after_hours_menu` *(required)*, `phone_number`, `extension` | Create a new auto attendant. The Webex API requires a business schedule name, business-hours and after-hours menus, and at least one of phone_number or extension. |
| `update_auto_attendant` | `location_id` *(required)*, `auto_attendant_id` *(required)*, `name`, `phone_number`, `extension`, `business_schedule`, `business_hours_menu`, `after_hours_menu` | Update an auto attendant (location-scoped) |
| `delete_auto_attendant` | `location_id` *(required)*, `auto_attendant_id` *(required)* | Delete an auto attendant (location-scoped) |

## Hunt Groups (7)

| Tool | Arguments | Description |
| --- | --- | --- |
| `list_hunt_groups` | `location_id`, `max_results` | List hunt groups in your organization |
| `get_hunt_group_details` | `location_id` *(required)*, `hunt_group_id` *(required)* | Get details about a specific hunt group (the Webex API scopes hunt group details to a location) |
| `create_hunt_group` | `name` *(required)*, `location_id` *(required)*, `call_policies` *(required)*, `agents` *(required)*, `phone_number`, `extension` | Create a new hunt group. The Webex API requires callPolicies (including the ring policy), agents, and at least one of phone_number or extension. |
| `update_hunt_group` | `location_id` *(required)*, `hunt_group_id` *(required)*, `name`, `phone_number`, `extension`, `call_policies` | Update a hunt group (location-scoped) |
| `delete_hunt_group` | `location_id` *(required)*, `hunt_group_id` *(required)* | Delete a hunt group (location-scoped) |
| `add_member_to_hunt_group` | `location_id` *(required)*, `hunt_group_id` *(required)*, `person_id` *(required)* | Add a member (agent) to a hunt group (location-scoped) |
| `remove_member_from_hunt_group` | `location_id` *(required)*, `hunt_group_id` *(required)*, `person_id` *(required)* | Remove a member (agent) from a hunt group (location-scoped) |

## Trunks & Call Park (4)

| Tool | Arguments | Description |
| --- | --- | --- |
| `list_trunk_groups` | `location_name`, `max_results` | List local gateway trunks (premises PSTN) in your organization |
| `get_trunk_group_details` | `trunk_group_id` *(required)* | Get details about a specific trunk group |
| `list_call_park_extensions` | `location_id`, `max_results` | List call park extensions in your organization |
| `get_call_park_settings` | `person_id` *(required)* | Get the monitoring settings related to call park for a user (monitored call park extensions; Webex has no per-person call park settings resource) |

## User Calling Features (5)

| Tool | Arguments | Description |
| --- | --- | --- |
| `update_user_calling_features` | `person_id` *(required)*, `call_forwarding_enabled`, `voicemail_enabled`, `call_recording_enabled`, `call_waiting_enabled` | Update user calling features (forwarding, voicemail, recording, call waiting) via the per-feature settings endpoints |
| `get_call_forwarding_settings` | `person_id` *(required)* | Get call forwarding settings for a user |
| `update_call_forwarding_settings` | `person_id` *(required)*, `always`, `busy`, `no_answer`, `destination` | Update call forwarding settings |
| `get_simultaneous_ring_settings` | `person_id` *(required)* | Get simultaneous ring settings for a user |
| `update_simultaneous_ring_settings` | `person_id` *(required)*, `enabled`, `phone_numbers` | Update simultaneous ring settings |

## Voicemail (5)

| Tool | Arguments | Description |
| --- | --- | --- |
| `get_user_voicemail_settings` | `person_id` *(required)* | Get voicemail settings for a user |
| `update_user_voicemail_settings` | `person_id` *(required)*, `enabled`, `settings`, `pin` | Update voicemail settings for a user (merged into the person voicemail feature settings; the PIN is set via the separate passcode endpoint) |
| `list_voicemail_messages` | `max_results` | List voicemail messages for the AUTHENTICATED user (the Webex voiceMessages API is me-scoped and cannot target another user's mailbox) |
| `get_voicemail_message` | `message_id` *(required)* | Get a specific voicemail message from the authenticated user's mailbox |
| `delete_voicemail_message` | `message_id` *(required)* | Delete a voicemail message from the authenticated user's mailbox |

## Call Recordings (2)

| Tool | Arguments | Description |
| --- | --- | --- |
| `list_call_recordings` | `start_time`, `end_time`, `person_id`, `max_results` | List Webex Calling recordings (Converged Recordings API; person_id uses the admin listing's owner filter) |
| `get_call_recording` | `recording_id` *(required)* | Get details (metadata, incl. download links) about a call recording |

## Call History, CDRs & Analytics (10)

| Tool | Arguments | Description |
| --- | --- | --- |
| `get_call_history` | `person_id`, `location_id`, `start_time`, `end_time`, `max_results` | Get call history for a user or location |
| `get_call_detail_records` | `start_time` *(required)*, `end_time` *(required)*, `person_id`, `location_id`, `max_results` | Get call detail records (CDRs) for reporting. Requires 'Webex Calling Detailed Call History API access' role. API documentation: https://developer.webex.com/calling/docs/api/v1/reports-detailed-call-history/get-detailed-call-history |
| `get_call_analytics` | `start_time` *(required)*, `end_time` *(required)*, `location_id` | Get call analytics and statistics for a time period |
| `get_queue_analytics` | `location_id` *(required)*, `queue_id` *(required)*, `start_time` *(required)*, `end_time` *(required)* | Get analytics for a specific call queue |
| `get_call_statistics` | `start_time` *(required)*, `end_time` *(required)*, `location_id`, `group_by` | Get detailed call statistics computed from call detail records, with optional grouping |
| `get_user_call_statistics` | `person_id` *(required)*, `start_time` *(required)*, `end_time` *(required)* | Get call statistics for a specific user |
| `get_call_statistics_from_cdr` | `person_id`, `location_id`, `start_time`, `end_time` | Get call statistics for a person or location from call detail records. Calculates total minutes, seconds, and call count from all calls. |
| `get_call_statistics_by_state` | `state` *(required)*, `start_time`, `end_time`, `direction` | Get call statistics filtered by US state based on area codes. Analyzes calls TO and FROM a state by matching area codes. Example: 'How many calls to North Carolina were made in the last 48 hours?' |
| `export_call_records` | `start_time` *(required)*, `end_time` *(required)*, `format`, `location_id` | Export call detail records as CSV or JSON (aggregated locally from the detailed-call-history feed; the Webex API has no server-side export) |
| `get_real_time_call_metrics` | `location_id` | Get near-real-time call metrics derived from recent CDRs (the feed lags >=5 minutes; Webex has no public real-time metrics API) |

## Webhooks (5)

| Tool | Arguments | Description |
| --- | --- | --- |
| `list_webhooks` | `max_results` | List all webhooks |
| `create_webhook` | `name` *(required)*, `target_url` *(required)*, `resource` *(required)*, `event` *(required)*, `secret` | Create a webhook |
| `get_webhook_details` | `webhook_id` *(required)* | Get webhook details |
| `update_webhook` | `webhook_id` *(required)*, `name`, `target_url`, `secret` | Update a webhook |
| `delete_webhook` | `webhook_id` *(required)* | Delete a webhook |

