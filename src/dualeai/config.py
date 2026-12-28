"""The settings of a client: the options of `create_sdk()`, then the environment."""

import os
from dataclasses import dataclass
from types import EllipsisType
from typing import Final

from pydantic import SecretStr
from yarl import URL

from dualeai.exceptions import ConfigurationError

_DEFAULT_ENDPOINT: Final = "https://api.beta.duale.ai"
_NO_TOKEN: Final = (
    "No API token. Set DUALEAI_TOKEN, or call create_sdk(token=…). An administrator creates the token with its Agent, "
    "in the Platform. To write and test a program without one, use create_mock_sdk() from dualeai.testing."
)


@dataclass(frozen=True)
class Config:
    """Where the requests go, and who sends them."""

    endpoint: str
    token: SecretStr


class Settings:
    """The options of one client.

    A wrong one raises at once, except a token without a value: the first call refuses it, so that a program can be
    imported and built without one. The environment is read at the first call of each event loop.
    """

    def __init__(self, *, token: str | EllipsisType | None, endpoint: str | EllipsisType) -> None:
        # An empty text is how a missing setting often arrives.
        if token is None or (isinstance(token, str) and not token.strip()):
            self._token = None
        else:
            self._token = token if token is ... else _checked_token(token, '"token"')
        self._endpoint = None if endpoint is ... else _checked_endpoint(endpoint, '"endpoint"')

    def read(self) -> Config:
        """Give the settings, with those of the environment."""
        endpoint = self._endpoint or _checked_endpoint(
            os.environ.get("DUALEAI_ENDPOINT") or _DEFAULT_ENDPOINT, "DUALEAI_ENDPOINT"
        )
        if self._token is None:
            raise ConfigurationError(
                'The option "token" has no value. The SDK does not take DUALEAI_TOKEN in its place, since a client '
                "without a token would then act as your own Agent. Leave the option out to use DUALEAI_TOKEN."
            )
        return Config(endpoint=endpoint, token=_token_of_environment() if self._token is ... else self._token)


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
        f'{name} is not an API token, which starts with "dualeai_" and has no space or line end. Copy it again.'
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
