"""Create the sandbox group that brokers the OpenAI key. Run once; safe to re-run.

A sandbox group credential makes Render add the key to matching requests from
the group's sandboxes (`api.openai.com`, `/v1/**`), so code in the sandbox never
sees it. Re-running updates the credential, which is how to rotate the key.
Creating or changing a credential's value needs a workspace admin. Use a group
of its own: every sandbox in it that calls OpenAI is billed to this key.
"""

from __future__ import annotations

import argparse
import asyncio
import os

from render import RenderAsync
from render.sandbox import CredentialInjection
from render.sandbox.client import SandboxClient

DEFAULT_GROUP = "pydantic-codex-factory"
CREDENTIAL_ID = "openai"
OPENAI_INJECTION = CredentialInjection(
    type="header", name="Authorization", template="Bearer ${SECRET}"
)


async def ensure_group(
    client: SandboxClient,
    name: str,
    openai_api_key: str,
    *,
    concurrency_limit: int | None = None,
) -> str:
    groups = (await client.list_groups()).groups
    group = next((g for g in groups if g.name == name), None) or await client.create_group(name)
    existing = {c.id for c in await client.credentials.list(sandbox_group_id=group.id)}
    save = client.credentials.update if CREDENTIAL_ID in existing else client.credentials.create
    await save(
        sandbox_group_id=group.id,
        credential_id=CREDENTIAL_ID,
        domain="api.openai.com",
        paths=["/v1/**"],
        injection=OPENAI_INJECTION,
        value=openai_api_key,
    )
    if concurrency_limit is not None:
        await client.update_group(group.id, concurrency_limit=concurrency_limit)
    return group.id


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Create the sandbox group that brokers OpenAI")
    parser.add_argument("--name", default=DEFAULT_GROUP)
    parser.add_argument(
        "--concurrency-limit", type=int, default=None, help="Max sandboxes running at once"
    )
    args = parser.parse_args(argv)
    group_id = asyncio.run(
        ensure_group(
            RenderAsync().sandboxes,
            args.name,
            os.environ["OPENAI_API_KEY"],
            concurrency_limit=args.concurrency_limit,
        )
    )
    print(f"SANDBOX_GROUP_ID={group_id}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
