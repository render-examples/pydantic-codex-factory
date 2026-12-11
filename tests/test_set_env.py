from app.set_env import merge_env, update_service_env


def test_read_merge_write_preserves_unrelated_keys_and_does_not_deploy() -> None:
    calls: list[tuple[str, str, object | None]] = []

    def request(method: str, url: str, token: str, body: object | None) -> object:
        assert token == "rnd_test"
        calls.append((method, url, body))
        if method == "GET" and "cursor=" not in url:
            return [
                {"envVar": {"key": "KEEP", "value": "1"}, "cursor": "c1"},
                {"envVar": {"key": "CHANGE", "value": "old"}, "cursor": "c2"},
            ]
        if method == "GET":
            return [{"envVar": {"key": "PAGE2", "value": "2"}, "cursor": "c3"}]
        if method == "PUT":
            return []
        raise AssertionError(method)

    keys = update_service_env(
        "srv-1",
        {"CHANGE": "new", "ADDED": "3"},
        token="rnd_test",
        request=request,
        api_root="https://api.render.com",
        page_size=2,
    )
    assert keys == ["KEEP", "CHANGE", "PAGE2", "ADDED"]
    methods = [call[0] for call in calls]
    assert methods == ["GET", "GET", "PUT"]
    assert "deploys" not in calls[2][1]
    assert calls[2][2] == [
        {"key": "KEEP", "value": "1"},
        {"key": "CHANGE", "value": "new"},
        {"key": "PAGE2", "value": "2"},
        {"key": "ADDED", "value": "3"},
    ]


def test_merge_env_overwrites_same_key() -> None:
    assert merge_env([("A", "1")], {"A": "2", "B": "3"}) == [
        {"key": "A", "value": "2"},
        {"key": "B", "value": "3"},
    ]
