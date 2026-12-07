"""Local consent and revocation commands for the service operator."""

import argparse
import json
import os

from .oauth import OAuth
from .settings import Settings


def main() -> None:
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(required=True, dest="action")
    actions.add_parser("pending", help="List requests waiting for approval")
    issue = actions.add_parser("approve-code", help="Issue a code for one pending request")
    issue.add_argument("flow_id")
    actions.add_parser("grants", help="List authorized MCP connections")
    revoke = actions.add_parser("revoke", help="Revoke one MCP connection")
    revoke.add_argument("grant_id")
    args = parser.parse_args()

    settings = Settings.from_env()
    oauth = OAuth(
        settings.base_url, settings.state_dir / "oauth.sqlite3",
        static_clients=settings.static_clients,
    )
    if args.action == "approve-code":
        try:
            code = oauth.create_owner_code(args.flow_id)
        except ValueError:
            parser.exit(1, "Pending request missing or expired.\n")
        print(code)
    elif args.action == "revoke":
        if not oauth.revoke_grant(args.grant_id):
            parser.exit(1, "Active grant not found.\n")
        print("Connection revoked.")
    else:
        result = oauth.pending_flows() if args.action == "pending" else oauth.list_grants()
        print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
