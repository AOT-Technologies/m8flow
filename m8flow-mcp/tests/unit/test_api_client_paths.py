# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""The API client only sends requests to safe, relative backend paths."""

from __future__ import annotations

import httpx
import pytest

from src.api_client import M8flowAPIClient
from src.utils.catalog import file_path, model_path
from src.utils.url import quote_path_segment, to_modified_id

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
        # Encoded "?", "#", "@", "+" stay path data, not query/fragment/userinfo markers.
        "/v1.0/m8flow/process-models/group:model/files/a%3Fb%23c%40d%2Be.bpmn",
        # A literal "%" in a file name encodes to %25; it decodes to nothing route-changing.
        "/v1.0/m8flow/process-models/group:model/files/100%25.bpmn",
    ],
)
def test_build_url_accepts_backend_paths(client, path):
    assert client._build_url(path) == BASE_URL + path


# Ids and file names with every RFC 3986 sub-delim, as the real path builders encode them.
ODD = "x!$&'()*+,;= y@"


@pytest.mark.parametrize(
    "path",
    [
        model_path(f"group/{ODD}"),
        file_path(f"group/{ODD}", f"{ODD}.bpmn"),
        f"/v1.0/m8flow/process-groups/{to_modified_id(f'parent/{ODD}')}",
        f"/v1.0/m8flow/templates/{quote_path_segment(ODD)}",
    ],
)
def test_build_url_accepts_paths_from_real_builders(client, path):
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
        "/v1.0/m8flow/process-groups/%2e",
        "/v1.0/m8flow/process-groups/%2E/",
        "/v1.0/m8flow/process-groups/.%2E/admin",
        # Double- and deeper-encoded dots and separators: a proxy that decodes once before
        # the backend decodes again would turn these into real traversal or separators.
        "/v1.0/m8flow/process-groups/%252e%252e/admin",
        "/v1.0/m8flow/process-groups/%252E%252e/admin",
        "/v1.0/m8flow/process-groups/%252e",
        "/v1.0/m8flow/process-groups/%25252e%25252e/admin",
        "/v1.0/m8flow/process-groups/%25%32%65%25%32%65/admin",
        "/v1.0/m8flow/process-models/group:model/files/..%252fpublish",
        "/v1.0/m8flow/process-models/group:model/files/a%252Fb.bpmn",
        "/v1.0/m8flow/process-models/group:model/files/a%255cb.bpmn",
        "/v1.0/m8flow/process-models/group:model/files/a%2525252fb.bpmn",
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


def test_httpx_sends_encoded_path_unchanged():
    """Documents the boundary: httpx neither decodes nor normalises percent-encoded segments.

    So %252e reaches the first hop as-is; the guard above rejects it in case a proxy
    decodes once before the backend's own decode.
    """
    path = "/v1.0/a/%252e%252e/%2e%2e/b%252fc"
    assert httpx.URL(BASE_URL + path).raw_path == path.encode()
