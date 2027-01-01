"""The root that signs the key of each service of the platform of the tests. A new one for each process."""

import contextlib
import io
import re
import tempfile
from pathlib import Path

from hpke_http.keys import generate_root_key_pair, main, sign_key_record  # noqa: TID251 -- the other end of the encryption
from hpke_http.protocol import KeyPair, generate_key_pair  # noqa: TID251 -- the other end of the encryption

ROOT = generate_root_key_pair()
"""The SDK of every test trusts it, through DUALEAI_TRUSTED_ROOTS_FILE."""
ENDLESS = 2**64 - 1
"""The last second that a key record can name: the key never ends."""


def signed_key(root: KeyPair = ROOT, *, ends_at: int) -> tuple[str, str]:
    """A new key of a service, and its record, which `root` signed. Clients refuse it from `ends_at`, a Unix second."""
    # Always the same ID: a request for another key is refused in the same way, whatever the ID of that key.
    pair = generate_key_pair(1)
    return pair.private_key, sign_key_record(root.private_key, pair.public_key, expires_at=ends_at, use_for_s=3600)


def roots_file(folder: Path, *roots: str) -> Path:
    """A file of root public keys, one after the other, as an installation gives it."""
    file = folder / "roots.public.pem"
    file.write_text("".join(roots))
    return file


def fingerprint_of(root: str) -> str:
    """What `python -m hpke_http.keys show` prints for one root public key."""
    with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(io.StringIO()) as printed:
        file = Path(folder) / "root.public.pem"
        file.write_text(root)
        assert main(["show", str(file)]) == 0
    [fingerprint] = re.findall(r"^root +(sha256:[0-9a-f]{64})$", printed.getvalue(), re.MULTILINE)
    return fingerprint
