from types import SimpleNamespace

from app.setup_group import CREDENTIAL_ID, ensure_group


class FakeCredentials:
    def __init__(self) -> None:
        self.saved: dict[str, dict[str, object]] = {}
        self.calls: list[str] = []

    async def list(self, *, sandbox_group_id: str) -> list[SimpleNamespace]:
        return [SimpleNamespace(id=cid) for cid in self.saved]

    async def create(self, **kwargs: object) -> None:
        self.calls.append("create")
        self.saved[str(kwargs["credential_id"])] = kwargs

    async def update(self, **kwargs: object) -> None:
        self.calls.append("update")
        self.saved[str(kwargs["credential_id"])] = kwargs


class FakeGroups:
    def __init__(self) -> None:
        self.groups: list[SimpleNamespace] = []
        self.credentials = FakeCredentials()
        self.limits: list[int] = []

    async def list_groups(self) -> SimpleNamespace:
        return SimpleNamespace(groups=self.groups)

    async def create_group(self, name: str) -> SimpleNamespace:
        group = SimpleNamespace(id=f"sbg-{len(self.groups)}", name=name)
        self.groups.append(group)
        return group

    async def update_group(self, sandbox_group_id: str, *, concurrency_limit: int) -> None:
        self.limits.append(concurrency_limit)


async def test_creates_then_rotates_without_a_second_group() -> None:
    fake = FakeGroups()
    first = await ensure_group(fake, "factory", "sk-one")  # type: ignore[arg-type]
    second = await ensure_group(fake, "factory", "sk-two", concurrency_limit=2)  # type: ignore[arg-type]
    assert first == second == "sbg-0"
    assert len(fake.groups) == 1
    assert fake.credentials.calls == ["create", "update"]
    saved = fake.credentials.saved[CREDENTIAL_ID]
    assert saved["value"] == "sk-two"
    assert saved["domain"] == "api.openai.com"
    assert saved["paths"] == ["/v1/**"]
    assert fake.limits == [2]
