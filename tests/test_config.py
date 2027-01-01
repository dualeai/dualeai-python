"""The settings: what is given wins, what is wrong is refused, and no secret is quoted."""

import asyncio
import logging
import re
import traceback
from collections.abc import Callable
from importlib.resources import files
from pathlib import Path

import pytest
from hpke_http.keys import generate_root_key_pair  # noqa: TID251 -- the roots of another installation
from hpke_http.protocol import generate_key_pair  # noqa: TID251 -- a key that is no root

from dualeai import ConfigurationError, DualeAIConnectionError, DualeAISDK, create_sdk
from tests.support.certificate import CA
from tests.support.libraries import ROOT as LIBRARIES
from tests.support.platform import BRIDGE, Platform, Reply
from tests.support.proxy import running_proxy
from tests.support.roots import ROOT, fingerprint_of, roots_file

TOKEN = "dualeai_test-token"
ELSEWHERE = "https://duale.example.com"


async def identity_of(platform: Platform, sdk: DualeAISDK) -> str:
    """Whom the platform takes a client for."""
    platform.on("libraries", "GET", LIBRARIES, lambda _: Reply(200, {"libraries": []}))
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


@pytest.mark.parametrize("most", [0, -1, 1.5, True, "10", None])
def test_the_calls_at_once_are_a_whole_number_from_1(most: int) -> None:
    with pytest.raises(ConfigurationError, match=r'^"max_concurrent_tools" takes a whole number from 1\.$'):
        create_sdk(max_concurrent_tools=most)
    assert isinstance(create_sdk(max_concurrent_tools=1), DualeAISDK)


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
    # A setting without a value often arrives as an empty text. An empty file of roots is none either: the roots of
    # Duale AI then need no endpoint.
    if setting is None:
        monkeypatch.delenv("DUALEAI_TRUSTED_ROOTS_FILE")
    else:
        monkeypatch.setenv("DUALEAI_ENDPOINT", setting)
        monkeypatch.setenv("DUALEAI_TRUSTED_ROOTS_FILE", setting)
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


# The roots that sign the key of each service


def quotes(error: BaseException, text: str) -> bool:
    """Tell an error that shows a line of a file, or the service token, its traceback included."""
    shown = "".join(traceback.format_exception(error))
    # The errors say how a root public key starts.
    lines = [line for line in text.splitlines() if line and line != "-----BEGIN PUBLIC KEY-----"]
    return any(one in shown for one in [*lines, TOKEN])


def duale_ai_roots() -> str:
    """The fingerprints of the roots of Duale AI that come with the SDK, as `hpke_http.keys` prints them, in order."""
    text = files("dualeai").joinpath("resources/trusted_roots.pem").read_text()
    # `hpke_http.keys` reads one root a file, and the package holds them one after the other.
    packaged = [f"{block}-----END PUBLIC KEY-----" for block in text.split("-----END PUBLIC KEY-----")[:-1]]
    assert packaged, "the package holds the roots of Duale AI"
    return ", ".join(fingerprint_of(root) for root in packaged)


@pytest.mark.parametrize("platform_first", [True, False])
async def test_a_file_of_several_roots_accepts_a_key_that_any_of_them_signed(
    platform: Platform, tmp_path: Path, *, platform_first: bool
) -> None:
    roots = [ROOT.public_key, generate_root_key_pair().public_key]
    file = roots_file(tmp_path, *(roots if platform_first else reversed(roots)))
    sdk = create_sdk(token=platform.token, endpoint=platform.endpoint, trusted_roots_file=file)
    assert await identity_of(platform, sdk) == "service_account:stock-desk"


async def test_a_key_that_no_root_of_the_file_signed_ends_a_call_and_the_reading_of_a_task_with_no_new_try(
    platform: Platform, tmp_path: Path
) -> None:
    # The suite trusts the root of the platform through the environment: the option replaces it.
    other = generate_root_key_pair().public_key
    file = roots_file(tmp_path, other)
    async with create_sdk(token=platform.token, endpoint=platform.endpoint, trusted_roots_file=str(file)) as sdk:
        with pytest.raises(ConfigurationError) as call:
            await sdk.libraries.list()
        with pytest.raises(ConfigurationError) as reading:
            await sdk.open_task("order-1042").result()
    for error in (call.value, reading.value):
        assert str(error) == (
            f"The key of the service at {platform.endpoint} is signed by none of the roots in {file} "
            f"({fingerprint_of(other)}). "
            "Ask the administrator of the installation at this address for the file of its root public keys. If that "
            "is done, something on the way, such as a proxy, changes the key or gives an old one: check it. If it "
            "replaced the key, it could read the service token too: replace the token."
        )
        assert not error.retryable
    assert (platform.outer_count("GET", "/libraries/v1/hpke"), platform.outer_count("GET", BRIDGE)) == (1, 1)


async def test_without_a_file_the_sdk_trusts_the_roots_of_duale_ai_that_come_with_it(
    platform: Platform, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("DUALEAI_TRUSTED_ROOTS_FILE")
    # No root of Duale AI signs the key of the platform of the tests, at an address of its own.
    error = await refused(create_sdk(token=platform.token, endpoint=platform.endpoint))
    assert str(error) == (
        f"The key of the service at {platform.endpoint} is signed by none of the roots of Duale AI that this release "
        f"of the SDK knows ({duale_ai_roots()}). Install its latest release. For an installation of your own, set "
        "DUALEAI_TRUSTED_ROOTS_FILE, or create_sdk(trusted_roots_file=…), to the file of its root public keys. If "
        "that is done, something on the way, such as a proxy, changes the key or gives an old one: check it. If it "
        "replaced the key, it could read the service token too: replace the token."
    )


async def test_a_key_that_no_root_of_duale_ai_signed_at_its_own_address_is_never_corrected_by_a_file(
    platform: Platform, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("DUALEAI_TRUSTED_ROOTS_FILE")
    async with running_proxy() as proxy:
        # Something on the way leads the address of Duale AI to the platform of the tests.
        proxy.towards = platform.endpoint.removeprefix("https://")
        monkeypatch.setenv("HTTPS_PROXY", f"http://{proxy.address}")
        error = await refused(create_sdk(token=platform.token))
    assert str(error) == (
        "The key of the service at https://api.beta.duale.ai is signed by none of the roots of Duale AI that this "
        f"release of the SDK knows ({duale_ai_roots()}). Install its latest release. If that is done, something on "
        "the way, such as a proxy, changes the key or gives an old one: check it. If it replaced the key, it could "
        "read the service token too: replace the token."
    )


async def test_a_client_logs_the_roots_that_it_trusts_when_it_connects(
    platform: Platform, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    roots = [ROOT.public_key, generate_root_key_pair().public_key]
    file = roots_file(tmp_path, *roots)
    caplog.set_level(logging.DEBUG, logger="dualeai")
    await identity_of(platform, create_sdk(token=platform.token, endpoint=platform.endpoint, trusted_roots_file=file))
    fingerprints = ", ".join(fingerprint_of(root) for root in roots)
    assert (
        f"The SDK uses a key of {platform.endpoint} only when one of these roots signed it: {fingerprints}."
        in caplog.text
    )


def _damaged() -> str:
    lines = ROOT.public_key.splitlines()
    return "\n".join([*lines[:5], lines[-1]]) + "\n"


@pytest.mark.parametrize(
    ("place", "content", "words"),
    [
        (lambda folder: folder / "roots.public.pem", None, "cannot be read (No such file or directory)"),
        (lambda folder: folder, None, "cannot be read (Is a directory)"),
        (None, "", "holds no root public key"),
        (None, CA.cert_pem.bytes().decode(), "holds a certificate, not a root public key"),
        (None, generate_key_pair(1).public_key, "holds a block that is not a root public key"),
        (None, f"-----BEGIN {TOKEN}-----\nAAAA\n-----END {TOKEN}-----\n", "holds a block that is not a root"),
        (None, generate_root_key_pair().private_key, "holds a private key"),
        (None, ROOT.public_key + generate_root_key_pair().private_key, "holds a private key"),
        (None, _damaged(), "holds a root public key that is damaged, or of another kind"),
    ],
    ids=[
        "missing",
        "folder",
        "empty",
        "certificate",
        "key of a service",
        "secret in the name of a block",
        "private key",
        "root and private key",
        "damaged",
    ],
)
async def test_a_file_that_holds_anything_but_root_public_keys_is_refused_at_once_and_never_quoted(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    place: Callable[[Path], Path] | None,
    content: str | None,
    words: str,
) -> None:
    file = place(tmp_path) if place is not None else roots_file(tmp_path, content or "")
    with pytest.raises(ConfigurationError) as caught:
        create_sdk(endpoint=ELSEWHERE, trusted_roots_file=file)
    assert str(caught.value).startswith(f'"trusted_roots_file" names {file}, which {words}')
    monkeypatch.setenv("DUALEAI_TRUSTED_ROOTS_FILE", str(file))
    error = await refused(create_sdk(token=TOKEN, endpoint=ELSEWHERE))
    assert str(error).startswith(f"DUALEAI_TRUSTED_ROOTS_FILE names {file}, which {words}")
    for one in (caught.value, error):
        assert not quotes(one, content or "")


@pytest.mark.parametrize(
    ("value", "words"),
    [
        (ROOT.public_key, "holds key text, not the path of a file"),
        (TOKEN, "holds a service token, not the path of a file"),
        ("", "names no file"),
    ],
)
async def test_a_setting_that_is_no_path_is_refused_at_once_and_never_quoted(
    monkeypatch: pytest.MonkeyPatch, value: str, words: str
) -> None:
    with pytest.raises(ConfigurationError) as caught:
        create_sdk(endpoint=ELSEWHERE, trusted_roots_file=value)
    assert str(caught.value).startswith(f'"trusted_roots_file" {words}')
    errors = [caught.value]
    # An empty variable is one that is not set.
    if value:
        monkeypatch.setenv("DUALEAI_TRUSTED_ROOTS_FILE", value)
        errors.append(await refused(create_sdk(token=TOKEN, endpoint=ELSEWHERE)))
        assert str(errors[1]).startswith(f"DUALEAI_TRUSTED_ROOTS_FILE {words}")
    assert not any(quotes(one, value) for one in errors)


async def test_an_error_shows_the_whole_path_of_a_relative_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ConfigurationError) as caught:
        create_sdk(endpoint=ELSEWHERE, trusted_roots_file="roots.public.pem")
    monkeypatch.setenv("DUALEAI_TRUSTED_ROOTS_FILE", "roots.public.pem")
    error = await refused(create_sdk(token=TOKEN, endpoint=ELSEWHERE))
    file = tmp_path / "roots.public.pem"
    assert str(caught.value).startswith(f'"trusted_roots_file" names {file}, which cannot be read')
    assert str(error).startswith(f"DUALEAI_TRUSTED_ROOTS_FILE names {file}, which cannot be read")


async def test_a_relative_file_of_the_environment_stays_the_one_of_the_first_call_when_the_process_changes_folder(
    platform: Platform, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, later = tmp_path / "first", tmp_path / "later"
    first.mkdir()
    later.mkdir()
    roots_file(first, ROOT.public_key)
    roots_file(later, generate_root_key_pair().public_key)
    monkeypatch.setenv("DUALEAI_TRUSTED_ROOTS_FILE", "roots.public.pem")
    monkeypatch.chdir(first)
    platform.on("libraries", "GET", LIBRARIES, lambda _: Reply(200, {"libraries": []}))
    async with create_sdk(token=platform.token, endpoint=platform.endpoint) as sdk:
        listed = await sdk.libraries.list()
        monkeypatch.chdir(later)
        # Another event loop reads the environment again.
        assert await asyncio.to_thread(lambda: asyncio.run(sdk.libraries.list())) == listed


@pytest.mark.parametrize("given", ["option", "environment"])
async def test_roots_without_an_endpoint_are_refused_before_anything_leaves(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, given: str
) -> None:
    if given == "option":
        monkeypatch.delenv("DUALEAI_TRUSTED_ROOTS_FILE")
        sdk = create_sdk(token=TOKEN, trusted_roots_file=roots_file(tmp_path, ROOT.public_key))
    else:
        sdk = create_sdk(token=TOKEN)
    async with running_proxy() as proxy:
        monkeypatch.setenv("HTTPS_PROXY", f"http://{proxy.address}")
        error = await refused(sdk)
    assert str(error).startswith("A file of root public keys is set, but no endpoint")
    assert proxy.heads == []
