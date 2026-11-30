"""The API client only sends requests to safe, relative backend paths."""

from __future__ import annotations

import pytest

from src.api_client import M8flowAPIClient

BASE_URL = "https://api.test"
AT = chr(64)  # "@" built at runtime so the userinfo case below is not a literal URL


@pytest.fixture
def client():
    return M8flowAPIClient(base_url=BASE_URL)


@pytest.mark.parametrize(
    "path",
    [
        "/v1.0/m8flow/process-models/group:model",
        "/v1.0/m8flow/process-models/group:model/files/form%20schema.bpmn",
        "/v1.0/m8flow/process-instances/42/terminate",
        "/v1.0/tasks/7/claim",
        "/v1.0/m8flow/templates/",
    ],
)
def test_build_url_accepts_backend_paths(client, path):
    assert client._build_url(path) == BASE_URL + path


@pytest.mark.parametrize(
    "path",
    [
        "",
        "v1.0/no-leading-slash",
        AT + "evil.example/x",
        "//evil.example/x",
        "/v1.0/m8flow/process-models/group:model/files/..",
        "/v1.0/m8flow/process-models/group:model/files/..%2Fpublish",
        "/v1.0/m8flow/process-models/group:model/files/a%2Fb.bpmn",
        "/v1.0/m8flow/process-models/group:model/files/a%5Cb.bpmn",
        "/v1.0/m8flow/process-groups/../../admin",
        "/v1.0/m8flow/process-groups/%2e%2E/admin",
        "/v1.0/m8flow/process-groups/.",
        "/v1.0/m8flow/templates/1?include_contents=true",
        "/v1.0/m8flow/templates/1#frag",
        "/v1.0/m8flow/templates/a b",
        "/v1.0\\evil",
        "/v1.0/x\r\nHost: evil",
    ],
)
def test_build_url_rejects_unsafe_paths(client, path):
    with pytest.raises(ValueError):
        client._build_url(path)


async def test_request_with_unsafe_path_is_not_sent(client, monkeypatch):
    def _no_client():
        raise AssertionError("request must not be sent")

    monkeypatch.setattr("src.api_client.get_http_client", _no_client)
    for call in (client.get, client.delete):
        with pytest.raises(ValueError):
            await call("/v1.0/m8flow/process-groups/..", "token")
    for call in (client.post, client.put):
        with pytest.raises(ValueError):
            await call("/v1.0/m8flow/process-groups/..", "token", data={})
