"""Manual, repeatable way to test POST /crm/matches -- the CRM's own
direct, full-depth matching route -- without ever putting the real
CRM_SHARED_SECRET in browser-side code. The route is documented
(app/core/auth.py) as server-to-server ONLY, so this deliberately stays a
local script, not a web page -- it reads the real secret from backend/.env
itself (via Settings), the same way the real backend does, so nothing
needs to be typed or pasted in by hand.

Talks to whatever backend_base_url is configured (defaults to the local
dev server, http://localhost:8000) -- point it at a real deployed backend
by passing --base-url if you want to test against staging/production
instead.

Usage (module form, same convention as every other script here):
    python -m scripts.test_crm_matches
    python -m scripts.test_crm_matches --major "Business Administration" --degree BSc
    python -m scripts.test_crm_matches --base-url https://api.shabujglobal.com
"""

import argparse
import asyncio
import sys

import httpx

from app.core.config import get_settings


async def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--name", default="Test Student")
    parser.add_argument("--major", default="Computer Science", help="previous_major")
    parser.add_argument("--degree", default="BSc", help="previous_degree_level")
    parser.add_argument("--desired-degree", default="masters", help="desired_degree_level")
    parser.add_argument("--desired-course", default=None, help="desired_course (optional)")
    parser.add_argument("--cgpa", type=float, default=None, help="cgpa (optional)")
    parser.add_argument(
        "--priority", default="low", choices=["high", "low"], help="counsellor-contact priority"
    )
    parser.add_argument(
        "--base-url", default=None, help="override backend_base_url from .env for this run"
    )
    args = parser.parse_args(argv)

    settings = get_settings()
    base_url = args.base_url or settings.backend_base_url
    if not settings.crm_shared_secret:
        print("CRM_SHARED_SECRET is not set in backend/.env -- nothing to authenticate with.")
        return 1

    payload = {
        "name": args.name,
        "email": "crm-test@example.com",  # never used -- the reasoning call excludes contact PII
        "phone": "+44 0000 000000",
        "previous_major": args.major,
        "previous_degree_level": args.degree,
        "desired_degree_level": args.desired_degree,
        "desired_course": args.desired_course,
        "cgpa": args.cgpa,
        "priority": args.priority,
    }

    print(f"POST {base_url}/crm/matches")
    print(f"  profile: {args.major} ({args.degree}) -> {args.desired_degree}")
    print()

    async with httpx.AsyncClient(base_url=base_url, timeout=60) as client:
        response = await client.post(
            "/crm/matches",
            json=payload,
            headers={"X-Shared-Secret": settings.crm_shared_secret},
        )

    if response.status_code != 200:
        print(f"FAILED ({response.status_code}): {response.text}")
        return 1

    result = response.json()
    print(f"path: {result['path']}")
    if result.get("opening_message"):
        print(f"\n{result['opening_message']}")

    candidates = result.get("ranked_candidates") or []
    if not candidates:
        print(f"\n(no ranked candidates -- {result.get('message') or 'no match'})")
    for c in candidates:
        tag = "STRONG MATCH" if c["meets_threshold"] else "worth exploring"
        print(f"\n--- {c['rank']}. {c['university_name']} [{tag}] ---")
        print(c["justification"])
        if c.get("apply_url"):
            print(f"Apply: {c['apply_url']}")

    if result.get("closing_advice"):
        print(f"\n{result['closing_advice']}")

    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
