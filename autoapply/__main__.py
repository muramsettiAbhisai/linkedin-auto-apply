"""CLI entry point.

Run:
    python -m autoapply --keywords "sde-1 mle-1 ds-1" --count 3

Defaults come from .env; flags override them when given. Start the
CDP Chrome first — see README.
"""

import os
import argparse

from .runner import run_sync


def main():
    p = argparse.ArgumentParser(description="LinkedIn auto-apply agent")
    p.add_argument("--keywords", default=os.getenv("JOB_KEYWORDS", "sde-1 mle-1 ds-1"))
    p.add_argument("--location", default=os.getenv("JOB_LOCATION", "India"))
    p.add_argument("--count", type=int, default=int(os.getenv("JOB_COUNT", "3")))
    p.add_argument("--no-email", action="store_true")
    args = p.parse_args()
    print(f"Applying to {args.count} job(s) | keywords='{args.keywords}' | location='{args.location}'")
    rid = run_sync(args.keywords, args.location, args.count, send_email=not args.no_email)
    print(f"Finished run {rid}")


if __name__ == "__main__":
    main()
