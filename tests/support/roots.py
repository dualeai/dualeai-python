"""The root that signs the key of each service of the platform of the tests. A new one for each process."""

import contextlib
import io
import re
import secrets
import tempfile
from pathlib import Path

from hpke_http.keys import generate_root_key_pair, main, sign_key_record  # noqa: TID251 -- the other end of the encryption
from hpke_http.protocol import Server, generate_key_pair  # noqa: TID251 -- the other end of the encryption

ROOT = generate_root_key_pair()
"""The SDK of every test trusts it, through DUALEAI_TRUSTED_ROOTS_FILE."""
ENDLESS = 2**64 - 1
"""The last second that a key record can name: the key never ends."""


def signed_key(*, ends_at: int) -> Server:
    """A new key of a service, whose record `ROOT` signed. Clients refuse it from `ends_at`, a Unix second."""
    pair = generate_key_pair(secrets.token_bytes(16))
    record = sign_key_record(ROOT.private_key, pair.public_key, expires_at=ends_at, use_for_s=3600)
    return Server(pair.private_key, record)


def record_of(server: Server) -> bytes:
    """The body of the answer that gives the key."""
    record = server.key_record
    assert record is not None, "the server holds a signed record"
    return record


def fingerprint_of(root: str) -> str:
    """What `python -m hpke_http.keys show` prints for one root public key."""
    with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(io.StringIO()) as printed:
        file = Path(folder) / "root.public.pem"
        file.write_text(root)
        assert main(["show", str(file)]) == 0
    [fingerprint] = re.findall(r"^root +(sha256:[0-9a-f]{64})$", printed.getvalue(), re.MULTILINE)
    return fingerprint
