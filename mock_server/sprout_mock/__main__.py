"""Run the Sprout Social mock: ``python -m sprout_mock --port 8080``.

Every option can also come from an environment variable (SPROUT_MOCK_<OPTION>),
which is handier in a container. The command line wins.
"""

from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime

from .data import UTC, Dataset
from .server import Config, make_server


def env(name: str, default: str | None = None) -> str | None:
    return os.environ.get(f"SPROUT_MOCK_{name}", default)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="sprout_mock", description=__doc__.splitlines()[0])
    parser.add_argument("--host", default=env("HOST", "0.0.0.0"))
    parser.add_argument("--port", type=int, default=int(env("PORT", "8080")))
    parser.add_argument("--customer-id", type=int, default=int(env("CUSTOMER_ID", "1234567")))
    parser.add_argument("--api-token", action="append", dest="api_tokens",
                        help="accepted API token; repeat for several (env: comma-separated)")
    parser.add_argument("--client-id", default=env("CLIENT_ID", "mock-client-id"))
    parser.add_argument("--client-secret", default=env("CLIENT_SECRET", "mock-client-secret"))
    parser.add_argument("--token-ttl", type=int, default=int(env("TOKEN_TTL", "3600")),
                        help="lifetime of OAuth access tokens, in seconds")
    parser.add_argument("--rate-limit", type=int, default=int(env("RATE_LIMIT", "60")),
                        help="requests per minute, refilled continuously; 0 disables")
    parser.add_argument("--seed", default=env("SEED", "sprout-mock"))
    parser.add_argument("--history-days", type=int, default=int(env("HISTORY_DAYS", str(3 * 365))))
    parser.add_argument("--volume", type=float, default=float(env("VOLUME", "1.0")),
                        help="multiplies the number of inbox messages per day")
    parser.add_argument("--now", default=env("NOW"),
                        help="freeze the clock at this ISO datetime (default: real time)")
    parser.add_argument("--quiet", action="store_true", default=env("QUIET", "") not in ("", "0", "false"))
    args = parser.parse_args(argv)
    if not args.api_tokens:
        args.api_tokens = [t.strip() for t in env("API_TOKENS", "mock-api-token").split(",") if t.strip()]
    return args


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)
    if args.now:
        frozen = datetime.fromisoformat(args.now.replace("Z", "+00:00"))
        frozen = frozen if frozen.tzinfo else frozen.replace(tzinfo=UTC)
        now = lambda: frozen  # noqa: E731
    else:
        now = lambda: datetime.now(UTC)  # noqa: E731
    dataset = Dataset(customer_id=args.customer_id, seed=args.seed, history_days=args.history_days,
                      volume=args.volume, now=now)
    config = Config(api_tokens=set(args.api_tokens), client_id=args.client_id, client_secret=args.client_secret,
                    token_ttl=args.token_ttl, rate_limit=args.rate_limit, quiet=args.quiet)
    server = make_server(args.host, args.port, dataset, config)
    print(f"Sprout Social mock listening on {args.host}:{server.server_address[1]} "
          f"(customer {args.customer_id})", file=sys.stderr, flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
