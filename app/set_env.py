"""Save service env vars without an immediate deploy.

`PUT /v1/services/{id}/env-vars` replaces the service's direct env vars and
does not deploy. This helper reads the current list, merges keys, and writes
the full set back so omitted keys are kept. Per-run Codex config should not
go through this: pass it on the task input and set it as sandbox `env` at
create time. Linked environment-group variables are not listed by this endpoint.
"""

from __future__ import annotations

import argparse
import json
import os
import urllib.parse
import urllib.request
from collections.abc import Callable
from typing import Any, cast

from app.schemas import json_dict

API_ROOT = "https://api.render.com"
Http = Callable[[str, str, str, object | None], object]


def merge_env(existing: list[tuple[str, str]], updates: dict[str, str]) -> list[dict[str, str]]:
    merged = dict(existing)
    merged.update(updates)
    return [{"key": key, "value": value} for key, value in merged.items()]


def update_service_env(
    service_id: str,
    updates: dict[str, str],
    *,
    token: str,
    request: Http | None = None,
    api_root: str = API_ROOT,
    page_size: int = 100,
) -> list[str]:
    http = request or _http
    merged = merge_env(_read_all(service_id, token, http, api_root, page_size), updates)
    http("PUT", f"{api_root}/v1/services/{service_id}/env-vars", token, merged)
    return [item["key"] for item in merged]


def _read_all(
    service_id: str, token: str, http: Http, api_root: str, page_size: int
) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    cursor: str | None = None
    while True:
        query = {"limit": str(page_size)}
        if cursor:
            query["cursor"] = cursor
        url = f"{api_root}/v1/services/{service_id}/env-vars?{urllib.parse.urlencode(query)}"
        page = http("GET", url, token, None)
        rows = cast(list[Any], page) if isinstance(page, list) else []
        if not rows:
            return found
        for item in rows:
            record = json_dict(item)
            if record is None:
                continue
            env = json_dict(record.get("envVar")) or record
            key = env.get("key")
            if isinstance(key, str):
                found.append((key, str(env.get("value", ""))))
        last = json_dict(rows[-1])
        cursor = last.get("cursor") if last is not None else None
        if not isinstance(cursor, str) or not cursor or len(rows) < page_size:
            return found


def _http(method: str, url: str, token: str, body: object | None = None) -> object:
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Authorization", f"Bearer {token}")
    req.add_header("Accept", "application/json")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=30) as response:
        raw = response.read()
    if not raw:
        return None
    parsed: Any = json.loads(raw)
    return parsed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Merge env vars without deploying")
    parser.add_argument("service_id")
    parser.add_argument("pairs", nargs="+", help="KEY=VALUE")
    args = parser.parse_args(argv)
    updates: dict[str, str] = {}
    for item in args.pairs:
        key, sep, value = item.partition("=")
        if not key or not sep:
            parser.error(f"expected KEY=VALUE, got {item!r}")
        updates[key] = value
    keys = update_service_env(args.service_id, updates, token=os.environ["RENDER_API_KEY"])
    print("saved without deploy: " + ", ".join(keys))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
