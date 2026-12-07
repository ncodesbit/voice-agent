"""Print a short-lived LiveKit access token for joining a test room.

Useful with a self-hosted dev server (`docker compose --profile livekit up`), where
nothing else hands out tokens: paste the URL and token into a LiveKit client such as
the Agents Playground's manual connection form. The agent joins any new room
automatically.

Reads LIVEKIT_URL, LIVEKIT_API_KEY and LIVEKIT_API_SECRET from the environment or
from `.env`.

    uv run scripts/dev_token.py --room demo
"""

from __future__ import annotations

import argparse
import datetime as dt
import os
import sys

from dotenv import load_dotenv
from livekit import api


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--room", default="receptionist-demo")
    parser.add_argument("--identity", default="caller")
    parser.add_argument("--ttl-minutes", type=int, default=60)
    args = parser.parse_args()
    load_dotenv()

    missing = [
        name for name in ("LIVEKIT_API_KEY", "LIVEKIT_API_SECRET") if not os.environ.get(name)
    ]
    if missing:
        print(f"missing environment variables: {', '.join(missing)}", file=sys.stderr)
        return 1

    token = (
        api.AccessToken()  # reads LIVEKIT_API_KEY / LIVEKIT_API_SECRET
        .with_identity(args.identity)
        .with_name(args.identity)
        .with_ttl(dt.timedelta(minutes=args.ttl_minutes))
        .with_grants(api.VideoGrants(room_join=True, room=args.room))
        .to_jwt()
    )
    print(f"url:   {os.environ.get('LIVEKIT_URL', 'ws://localhost:7880')}")
    print(f"room:  {args.room}")
    print(f"token: {token}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
