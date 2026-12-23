#!/usr/bin/env python3
"""Print the link with which BigLobster's owner lets the weekly watch read Search Console (fork-owned).

Run it in the Hermes container as ``hermes`` and open the printed link within the hour, signed
in to the Google account that sees the sites. It only asks for read-only access, and it can be
repeated at any time: another account is added, the same one is renewed. hermes_cli/bl_connect/google_access.py.
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from hermes_cli.bl_connect import google_access


def main() -> int:
    try:
        print(google_access.owner_link())
    except RuntimeError as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
