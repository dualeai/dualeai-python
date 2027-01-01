"""What the tests share. The part below runs before any of them, and before aiohttp is imported."""

import atexit
import os
import tempfile

from tests.support.certificate import CA
from tests.support.roots import ROOT

# Python reads this file for every connection, so the SDK trusts the platform of the tests without a word about it, in
# this process and in the ones that a test starts.
with tempfile.NamedTemporaryFile(suffix=".pem", delete=False) as _file:
    _file.write(CA.cert_pem.bytes())
atexit.register(os.unlink, _file.name)
os.environ["SSL_CERT_FILE"] = _file.name

# No test reaches the real service, whatever the shell that starts the suite holds.
_OURS = ("DUALEAI_TOKEN", "DUALEAI_AGENT_ID", "DUALEAI_ENDPOINT")
for _name in (*_OURS, "HTTPS_PROXY", "https_proxy", "NO_PROXY", "no_proxy"):
    os.environ.pop(_name, None)

# The same for the root that signs the keys of the platform. A client that uses it names the endpoint of the platform.
with tempfile.NamedTemporaryFile("w", suffix=".pem", delete=False) as _roots:
    _roots.write(ROOT.public_key)
atexit.register(os.unlink, _roots.name)
os.environ["DUALEAI_TRUSTED_ROOTS_FILE"] = _roots.name
