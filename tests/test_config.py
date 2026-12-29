"""The settings: what is given wins, what is wrong is refused, and no secret is quoted."""

import re
import traceback

import pytest

from dualeai import ConfigurationError, DualeAIConnectionError, DualeAISDK, create_sdk
from tests.support.libraries import ROOT
from tests.support.platform import Platform, Reply
from tests.support.proxy import running_proxy

TOKEN = "dualeai_test-token"


async def identity_of(platform: Platform, sdk: DualeAISDK) -> str:
    """Whom the platform takes a client for."""
    platform.on("libraries", "GET", ROOT, lambda _: Reply(200, {"libraries": []}))
    async with sdk:
        await sdk.libraries.list()
    return platform.received[-1].identity


async def tasks_path_of(platform: Platform, sdk: DualeAISDK) -> str:
    """Give the address where the Task of a client arrives."""
    platform.on("http-bridge", "POST", re.compile("/tasks$"), lambda _: Reply(202))
    async with sdk:
        await sdk.ask("Work.")
    return platform.received[-1].path


async def host_of(monkeypatch: pytest.MonkeyPatch, sdk: DualeAISDK) -> str:
    """Where a client goes, as the proxy of a company sees it."""
    async with running_proxy() as proxy, sdk:
        proxy.refusal = "407 Proxy Authentication Required"
        monkeypatch.setenv("HTTPS_PROXY", f"http://{proxy.address}")
        with pytest.raises(DualeAIConnectionError, match="HTTP 407"):
            await sdk.libraries.list()
    [host] = {head.split()[1] for head in proxy.heads}
    return host


async def refused(sdk: DualeAISDK) -> ConfigurationError:
    async with sdk:
        with pytest.raises(ConfigurationError) as caught:
            await sdk.libraries.list()
    return caught.value


async def test_without_an_option_the_environment_is_read_at_the_first_call(
    platform: Platform, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DUALEAI_ENDPOINT", "not an address")
    sdk = create_sdk()
    monkeypatch.setenv("DUALEAI_ENDPOINT", platform.endpoint)
    monkeypatch.setenv("DUALEAI_TOKEN", platform.token)
    assert await identity_of(platform, sdk) == "service_account:stock-desk"


async def test_the_options_win_over_the_environment(platform: Platform, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DUALEAI_ENDPOINT", "not an address")
    monkeypatch.setenv("DUALEAI_TOKEN", platform.token_of("another-desk"))
    sdk = create_sdk(token=platform.token, endpoint=platform.endpoint)
    assert await identity_of(platform, sdk) == "service_account:stock-desk"


@pytest.mark.parametrize("token", [None, "", " \n"])
async def test_a_token_option_without_a_value_is_refused_and_never_replaced(
    monkeypatch: pytest.MonkeyPatch, token: str | None
) -> None:
    monkeypatch.setenv("DUALEAI_TOKEN", TOKEN)
    assert '"token" has no value' in str(await refused(create_sdk(token=token)))


@pytest.mark.parametrize("agent_id", [None, "", " \n"])
async def test_an_agent_option_without_a_value_is_refused_and_never_replaced(
    monkeypatch: pytest.MonkeyPatch, agent_id: str | None
) -> None:
    monkeypatch.setenv("DUALEAI_AGENT_ID", "invoice-review")
    assert '"agent_id" has no value' in str(await refused(create_sdk(token=TOKEN, agent_id=agent_id)))


@pytest.mark.parametrize("setting", [None, ""])
async def test_without_an_agent_the_tasks_go_to_the_id_of_the_service_account_of_the_token(
    platform: Platform, monkeypatch: pytest.MonkeyPatch, setting: str | None
) -> None:
    # A setting without a value often arrives as an empty text.
    if setting is not None:
        monkeypatch.setenv("DUALEAI_AGENT_ID", setting)
    sdk = create_sdk(token=platform.token_of("night-desk"), endpoint=platform.endpoint)
    assert await tasks_path_of(platform, sdk) == "/v1/hpke/tenants/acme-tenant/agents/night-desk/tasks"


async def test_the_agent_of_the_environment_is_read_at_the_first_call_and_the_option_wins(
    platform: Platform, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DUALEAI_AGENT_ID", "not an ID")
    first = create_sdk(token=platform.token, endpoint=platform.endpoint)
    second = create_sdk(token=platform.token, agent_id="contract-review", endpoint=platform.endpoint)
    monkeypatch.setenv("DUALEAI_AGENT_ID", "invoice-review")
    assert await tasks_path_of(platform, first) == "/v1/hpke/tenants/acme-tenant/agents/invoice-review/tasks"
    assert await tasks_path_of(platform, second) == "/v1/hpke/tenants/acme-tenant/agents/contract-review/tasks"


@pytest.mark.parametrize(
    "agent_id",
    [
        # A token in the wrong place has 128 characters after its prefix.
        f"dualeai_{'x' * 128}",
        "..",
        "stock/desk",
        " stock-desk",
        "agent:stock-desk",
        "stock-desk\n",
        998877665544,
    ],
)
async def test_a_value_that_is_no_agent_id_is_refused_at_once_and_never_quoted(
    monkeypatch: pytest.MonkeyPatch, agent_id: str
) -> None:
    with pytest.raises(ConfigurationError, match=r'^"agent_id" is not the ID of an Agent') as caught:
        create_sdk(token=TOKEN, agent_id=agent_id)
    monkeypatch.setenv("DUALEAI_AGENT_ID", str(agent_id))
    error = await refused(create_sdk(token=TOKEN))
    assert str(error).startswith("DUALEAI_AGENT_ID is not the ID of an Agent")
    for one in (caught.value, error):
        # A part of the value is enough: an error can shorten a long one.
        assert not re.search("dualeai_x|stock|998877", "".join(traceback.format_exception(one)))


async def test_without_any_token_the_first_call_says_what_to_set() -> None:
    text = str(await refused(create_sdk()))
    assert "Set DUALEAI_TOKEN" in text
    assert "create_mock_sdk" in text


@pytest.mark.parametrize(
    "token", ["sk-another-product", "dualeai_two words", "dualeai_line-end\n", "dualeai_clé", 998877665544, {}]
)
async def test_a_value_that_is_no_service_token_is_refused_at_once_and_never_quoted(
    monkeypatch: pytest.MonkeyPatch, token: str
) -> None:
    with pytest.raises(ConfigurationError, match=r'^"token" is not a service token') as caught:
        create_sdk(token=token)
    assert str(token) not in "".join(traceback.format_exception(caught.value))
    monkeypatch.setenv("DUALEAI_TOKEN", str(token))
    error = await refused(create_sdk())
    assert str(error).startswith("DUALEAI_TOKEN is not a service token")
    assert str(token) not in "".join(traceback.format_exception(error))


@pytest.mark.parametrize(
    ("given", "host"),
    [
        ("https://duale.example.com", "duale.example.com:443"),
        ("https://duale.example.com:8443", "duale.example.com:8443"),
        ("https://[::1]:8443", "[::1]:8443"),
    ],
)
async def test_an_endpoint_is_an_https_address(monkeypatch: pytest.MonkeyPatch, given: str, host: str) -> None:
    assert await host_of(monkeypatch, create_sdk(token=TOKEN, endpoint=given)) == host


async def test_the_last_slash_of_an_endpoint_changes_no_address(platform: Platform) -> None:
    sdk = create_sdk(token=platform.token, endpoint=f"{platform.endpoint}/")
    assert await identity_of(platform, sdk) == "service_account:stock-desk"


@pytest.mark.parametrize("setting", [None, ""])
async def test_without_an_endpoint_the_service_of_duale_ai_answers(
    monkeypatch: pytest.MonkeyPatch, setting: str | None
) -> None:
    # A setting without a value often arrives as an empty text.
    if setting is not None:
        monkeypatch.setenv("DUALEAI_ENDPOINT", setting)
    # The address that the README gives.
    assert await host_of(monkeypatch, create_sdk(token=TOKEN)) == "api.beta.duale.ai:443"


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://duale.example.com",
        "duale.example.com",
        "",
        "https://user:password@duale.example.com",
        "https://duale.example.com/password",
        "https://duale.example.com/?password",
        "https://duale.example.com/#password",
        "https://[duale.example.com",
        12,
    ],
)
async def test_an_endpoint_with_anything_after_it_is_refused_and_never_quoted(
    monkeypatch: pytest.MonkeyPatch, endpoint: str
) -> None:
    with pytest.raises(ConfigurationError, match=r'^"endpoint" takes an https address') as caught:
        create_sdk(token=TOKEN, endpoint=endpoint)
    texts = [str(caught.value)]
    if endpoint:
        monkeypatch.setenv("DUALEAI_ENDPOINT", str(endpoint))
        texts.append(str(await refused(create_sdk(token=TOKEN))))
        assert texts[1].startswith("DUALEAI_ENDPOINT takes an https address")
    assert not any(word in text for text in texts for word in ("password", "duale.example"))
