"""The settings of a client: the options of `create_sdk()`, then the environment."""

import base64
import hashlib
import os
import re
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path
from types import EllipsisType
from typing import Final

from pydantic import SecretStr, TypeAdapter, ValidationError
from yarl import URL

from dualeai._failures import system_word

# Only `http_transport` imports the encryption, so only it can say whether a root is accepted. It holds the address of
# Duale AI because its key errors read it too.
from dualeai.events.http_transport import DUALE_AI_ENDPOINT, refuses_roots
from dualeai.exceptions import ConfigurationError
from dualeai.models.agent_id import AgentId

_TOKEN_PREFIX: Final = "dualeai_"
_NO_TOKEN: Final = (
    "No service token. Set DUALEAI_TOKEN, or call create_sdk(token=…). An administrator creates the token in the "
    "Platform, on the page of your Agent or of your service account. To test without a token, use create_mock_sdk() "
    "from dualeai.testing."
)
_AGENT_ID: Final = TypeAdapter[str](AgentId)

_ROOTS_VARIABLE: Final = "DUALEAI_TRUSTED_ROOTS_FILE"
_DUALE_AI_ROOTS: Final = "resources/trusted_roots.pem"
"""In the package. Only `make sync-roots` writes it."""
_GET_THE_FILE: Final = (
    "Give the file of the root public keys of your installation, whose blocks start with -----BEGIN PUBLIC KEY-----: "
    "its administrator has it."
)
_ROOTS_WITHOUT_ENDPOINT: Final = (
    "A file of root public keys is set, but no endpoint: the SDK would send your token to Duale AI's own address. Set "
    "DUALEAI_ENDPOINT, or create_sdk(endpoint=…), to the address of the installation whose roots the file holds."
)
_TOKEN: Final = re.compile(rf"{_TOKEN_PREFIX}[A-Za-z0-9_-]+")
"""The form of a service token, which no name of a file of roots has: it holds neither a dot nor a folder."""
_LABEL: Final = re.compile(r"-----BEGIN ([^\r\n]*?)-----")
_ROOT: Final = re.compile(r"-----BEGIN PUBLIC KEY-----(.*?)-----END PUBLIC KEY-----", re.DOTALL)


@dataclass(frozen=True)
class TrustedRoots:
    """The root public keys whose signature makes the key of a service one that the SDK uses."""

    text: str
    """One or more blocks of PEM, as the file holds them."""
    file: Path | None
    """Where they come from. `None` for the roots of Duale AI, which come with the SDK."""
    fingerprints: tuple[str, ...]
    """What `python -m hpke_http.keys` prints for each root, such as `sha256:3f0c…`."""


@dataclass(frozen=True)
class Config:
    """Where the requests go, who sends them, and which keys the SDK uses."""

    endpoint: str
    token: SecretStr
    agent_id: str | None
    """The Agent that does the Tasks. `None` for the ID of the token's service account."""
    roots: TrustedRoots


class Settings:
    """The options of one client.

    A wrong one raises at once, except a token or an Agent without a value: the first call refuses it, so that a module
    that makes a client can be imported without one. The environment is read at the first call of each event loop, and
    when functions are offered.
    """

    def __init__(
        self,
        *,
        token: str | EllipsisType | None,
        agent_id: str | EllipsisType | None,
        endpoint: str | EllipsisType,
        trusted_roots_file: str | os.PathLike[str] | EllipsisType,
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
        if trusted_roots_file is ...:
            self._roots = None
        else:
            self._roots = _roots_in(_path_of(trusted_roots_file, '"trusted_roots_file"'), '"trusted_roots_file"')
        self._files: dict[str, Path] = {}
        """The file that each value of the variable names, found at its first read."""

    def read(self) -> Config:
        """Give the settings, with those of the environment."""
        given_endpoint = os.environ.get("DUALEAI_ENDPOINT")
        endpoint = self._endpoint or _checked_endpoint(given_endpoint or DUALE_AI_ENDPOINT, "DUALEAI_ENDPOINT")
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
        token = _token_of_environment() if self._token is ... else self._token
        agent_id = _agent_id_of_environment() if self._agent_id is ... else self._agent_id
        given_roots = os.environ.get(_ROOTS_VARIABLE)
        if (self._roots is not None or given_roots) and self._endpoint is None and not given_endpoint:
            raise ConfigurationError(_ROOTS_WITHOUT_ENDPOINT)
        # They replace the roots of Duale AI, which would otherwise vouch for the keys of another installation.
        roots = self._roots or (self._roots_of_variable(given_roots) if given_roots else _duale_ai_roots())
        return Config(endpoint=endpoint, token=token, agent_id=agent_id, roots=roots)

    # NOTE: read again in each event loop, so a host and a request can trust two versions of a file that changed. Read
    # it once for each client to close it.
    def _roots_of_variable(self, value: str) -> TrustedRoots:
        """Read the file that the variable names. A relative path is found once, so that a client that changes folder
        reads the same file in each event loop."""
        file = self._files.get(value)
        if file is None:
            file = self._files[value] = _path_of(value, _ROOTS_VARIABLE)
        return _roots_in(file, _ROOTS_VARIABLE)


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
    if isinstance(value, str) and value.startswith(_TOKEN_PREFIX) and all("!" <= letter <= "~" for letter in value):
        return SecretStr(value)
    raise ConfigurationError(
        f'{name} is not a service token, which starts with "{_TOKEN_PREFIX}" and has no space or line end. Copy it '
        "again."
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
    raise ConfigurationError(f'{name} takes an https address and nothing after it, such as "{DUALE_AI_ENDPOINT}".')


def _path_of(value: object, name: str) -> Path:
    """Give the absolute path of the file of root public keys that a setting names. A secret in its place is refused
    without being quoted: the errors that name the file show its path."""
    path = os.fspath(value) if isinstance(value, str | os.PathLike) else None
    if not isinstance(path, str) or not path.strip():
        raise ConfigurationError(f"{name} names no file. {_GET_THE_FILE}")
    if "-----" in path or "\n" in path:
        # Key text in the place of a path, which can be a private key.
        raise ConfigurationError(f"{name} holds key text, not the path of a file. {_GET_THE_FILE}")
    if _TOKEN.fullmatch(path.strip()):
        raise ConfigurationError(f"{name} holds a service token, not the path of a file. {_GET_THE_FILE}")
    return Path(path).absolute()


def _roots_in(file: Path, name: str) -> TrustedRoots:
    """Read the file of root public keys that a setting names. An error shows its path, never what it holds."""
    try:
        text = file.read_bytes().decode(errors="replace")
    except (OSError, ValueError) as error:
        failure = ConfigurationError(f"{name} names {file}, which cannot be read ({system_word(error)}).")
    else:
        problem = _problem_of(text)
        if problem is None:
            return TrustedRoots(text, file, _fingerprints(text))
        failure = ConfigurationError(f"{name} names {file}, which {problem}. {_GET_THE_FILE}")
    # Raised out here: the error of the system would stay on it.
    raise failure


def _duale_ai_roots() -> TrustedRoots:
    """Read the roots of Duale AI, which come with the SDK."""
    try:
        text = files("dualeai").joinpath(_DUALE_AI_ROOTS).read_text()
    except OSError:
        text = ""
    if _problem_of(text) is not None:
        raise ConfigurationError(
            "The roots of Duale AI that come with the SDK are missing or damaged. Install it again."
        )
    return TrustedRoots(text, None, _fingerprints(text))


def _problem_of(text: str) -> str | None:
    """Say what keeps a text from being one or more root public keys, as the end of a sentence. `None` for nothing."""
    labels = _LABEL.findall(text)
    if not labels:
        return "holds no root public key"
    if any("PRIVATE KEY" in label for label in labels):
        return (
            "holds a private key. Whoever reads the private key of a root can sign keys that the SDK trusts: if this "
            "is one, tell the administrator of your installation"
        )
    # The name of a block is never quoted: it is a line of the file, which can hold anything.
    if any("CERTIFICATE" in label for label in labels):
        return "holds a certificate, not a root public key"
    if any(label != "PUBLIC KEY" for label in labels):
        return "holds a block that is not a root public key"
    if refuses_roots(text):
        return "holds a root public key that is damaged, or of another kind"
    return None


def _fingerprints(text: str) -> tuple[str, ...]:
    """Give the SHA-256 of the DER of each root, as `hpke_http.keys` does. The encryption has accepted the text."""
    return tuple(
        f"sha256:{hashlib.sha256(base64.b64decode(''.join(body.split()))).hexdigest()}" for body in _ROOT.findall(text)
    )
