#!/usr/bin/env python3
"""Example: use the WebexClient library directly (without an MCP client).

WARNING: running this script sends real requests to the Webex API
(https://webexapis.com) using the token in WEBEX_ACCESS_TOKEN. It only
performs read operations (who am I, list locations/users/queues/auto
attendants), but it does require a real token with at least read access.

Setup (from the repository root):

    pip install -e .
    export WEBEX_ACCESS_TOKEN=your_token_here   # or set it in .env at the repo root
    python examples/basic_usage.py

Get a token at https://developer.webex.com (profile avatar -> Personal Access
Tokens; expires after 12 hours). See README.md for production token options.
"""

import asyncio
import os
import sys

from mcp_webexcalling.webex_client import WebexApiError, WebexClient


async def main() -> int:
    async with WebexClient() as client:
        print("=== Webex Calling API examples (read-only) ===\n")

        # 1. Sanity check: does the token work, and does it have admin access?
        print("1. Testing the connection...")
        status = await client.test_connection()
        if not status.get("ok"):
            print(f"   Token check FAILED: {status.get('error')}")
            if status.get("hint"):
                print(f"   Hint: {status['hint']}")
            return 1
        who = status.get("authenticatedAs", {})
        print(f"   Authenticated as: {who.get('displayName')} {who.get('emails')}")
        print(f"   Admin/org access: {status.get('adminAccess')}\n")

        # 2. Organization info
        print("2. Getting organization information...")
        org_info = await client.get_organization_info()
        print(f"   Organizations visible: {len(org_info.get('items', []))}\n")

        # 3. Locations
        print("3. Listing locations...")
        locations = await client.list_locations(max_results=10)
        print(f"   Found {len(locations)} locations")
        for loc in locations[:3]:
            print(f"   - {loc.get('name')} (ID: {loc.get('id')})")
        print()

        # 4. Users
        print("4. Listing users...")
        users = await client.list_users(max_results=10)
        print(f"   Found {len(users)} users")
        for user in users[:3]:
            print(f"   - {user.get('displayName')} ({user.get('emails', [None])[0]})")
        print()

        # 5. Call queues
        print("5. Listing call queues...")
        queues = await client.list_call_queues(max_results=10)
        print(f"   Found {len(queues)} call queues")
        for queue in queues[:3]:
            print(f"   - {queue.get('name')} (ID: {queue.get('id')})")
        print()

        # 6. Auto attendants
        print("6. Listing auto attendants...")
        auto_attendants = await client.list_auto_attendants(max_results=10)
        print(f"   Found {len(auto_attendants)} auto attendants")
        for aa in auto_attendants[:3]:
            print(f"   - {aa.get('name')} (ID: {aa.get('id')})")
        print()

        print("=== Examples completed successfully ===")
        return 0


if __name__ == "__main__":
    # Guard: refuse to run without a token rather than failing mid-flight.
    # (The config module reads .env from the *project root* — resolved from
    # the installed package's location, not the working directory. The
    # existence check below assumes you run this script from the repo root,
    # as the docstring above instructs.)
    if not os.environ.get("WEBEX_ACCESS_TOKEN") and not os.path.exists(".env"):
        print(
            "WEBEX_ACCESS_TOKEN is not set (and no .env file found).\n"
            "This example calls the real Webex API and needs a real token:\n"
            "    export WEBEX_ACCESS_TOKEN=your_token_here\n"
            "Get one at https://developer.webex.com (profile avatar -> "
            "Personal Access Tokens).",
            file=sys.stderr,
        )
        sys.exit(2)

    try:
        sys.exit(asyncio.run(main()))
    except WebexApiError as e:
        print(f"Webex API error: {e}", file=sys.stderr)
        sys.exit(1)
