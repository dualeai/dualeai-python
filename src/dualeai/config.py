"""The settings of a client: the options of `create_sdk()`, then the environment."""

import os
from dataclasses import dataclass
from types import EllipsisType
from typing import Final

from pydantic import SecretStr, TypeAdapter, ValidationError
from yarl import URL

from dualeai.exceptions import ConfigurationError
from dualeai.models.agent_id import AgentId

_DEFAULT_ENDPOINT: Final = "https://api.beta.duale.ai"
_NO_TOKEN: Final = (
    "No service token. Set DUALEAI_TOKEN, or call create_sdk(token=…). An administrator creates the token in the "
    "Platform, on the page of your Agent or of your service account. To test without a token, use create_mock_sdk() "
    "from dualeai.testing."
)
_AGENT_ID: Final = TypeAdapter[str](AgentId)


@dataclass(frozen=True)
class Config:
    """Where the requests go, and who sends them."""

    endpoint: str
    token: SecretStr
    agent_id: str | None
    """The Agent that does the Tasks. `None` for the ID of the token's service account."""


class Settings:
    """The options of one client.

    A wrong one raises at once, except a token or an Agent without a value: the first call refuses it, so that a module
    that makes a client can be imported without one. The environment is read at the first call of each event loop.
    """

    def __init__(
        self, *, token: str | EllipsisType | None, agent_id: str | EllipsisType | None, endpoint: str | EllipsisType
    ) -> None:
        if _has_no_value(token):
            self._token = None
        else:
            self._token = token if token is ... else _checked_token(token, '"token"')
        if _has_no_value(agent_id):
            self._agent_id = None
        else:
            self._agent_id = agent_id if agent_id is ... else _checked_agent_id(agent_id, '"agent_id"')
        self._endpoint = None if endpoint is ... else _checked_endpoint(endpoint, '"endpoint"')

    def read(self) -> Config:
        """Give the settings, with those of the environment."""
        endpoint = self._endpoint or _checked_endpoint(
            os.environ.get("DUALEAI_ENDPOINT") or _DEFAULT_ENDPOINT, "DUALEAI_ENDPOINT"
        )
        if self._token is None:
            raise ConfigurationError(
                'The option "token" has no value. The SDK does not take DUALEAI_TOKEN in its place, since the calls '
                "would then come from another service account. Leave the option out to use DUALEAI_TOKEN."
            )
        if self._agent_id is None:
            raise ConfigurationError(
                'The option "agent_id" has no value. The SDK does not take DUALEAI_AGENT_ID in its place, since the '
                "Tasks would then go to another Agent. Leave the option out to use DUALEAI_AGENT_ID."
            )
        return Config(
            endpoint=endpoint,
            token=_token_of_environment() if self._token is ... else self._token,
            agent_id=_agent_id_of_environment() if self._agent_id is ... else self._agent_id,
        )


def _has_no_value(option: object) -> bool:
    """Tell an option that is there without a value. An empty text is how a missing setting often arrives."""
    return option is None or (isinstance(option, str) and not option.strip())


def _token_of_environment() -> SecretStr:
    token = os.environ.get("DUALEAI_TOKEN")
    if not token:
        raise ConfigurationError(_NO_TOKEN)
    return _checked_token(token, "DUALEAI_TOKEN")


def _checked_token(value: object, name: str) -> SecretStr:
    """Refuse a character that a header refuses: its error would quote the token."""
    # The space, and what comes before it, stand below "!".
    if isinstance(value, str) and value.startswith("dualeai_") and all("!" <= letter <= "~" for letter in value):
        return SecretStr(value)
    raise ConfigurationError(
        f'{name} is not a service token, which starts with "dualeai_" and has no space or line end. Copy it again.'
    )


def _agent_id_of_environment() -> str | None:
    agent_id = os.environ.get("DUALEAI_AGENT_ID")
    return _checked_agent_id(agent_id, "DUALEAI_AGENT_ID") if agent_id else None


def _checked_agent_id(value: object, name: str) -> str:
    """Refuse what is no ID: it is one step of the address of a Task, where another text would name something else."""
    try:
        return _AGENT_ID.validate_python(value)
    except ValidationError:
        pass
    # The value can be a token in the wrong place, so the text does not quote it.
    raise ConfigurationError(
        f'{name} is not the ID of an Agent, such as "invoice-review". Copy it from the page of the Agent, in the '
        "Platform."
    )


def _checked_endpoint(value: object, name: str) -> str:
    if isinstance(value, str):
        try:
            address = URL(value)
            if address.scheme == "https" and address.host and address == address.origin() / "":
                return str(address.origin())
        except ValueError:
            pass
    # The value can hold a password, so the text does not quote it.
    raise ConfigurationError(f'{name} takes an https address and nothing after it, such as "{_DEFAULT_ENDPOINT}".')
