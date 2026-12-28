"""The authority that signs the certificate of the platform of the tests. A new one for each process."""

import ssl

import trustme

CA = trustme.CA()


def server_context(authority: trustme.CA) -> ssl.SSLContext:
    """Give the TLS settings of a server on `localhost`, whose certificate this authority signed."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    authority.issue_cert("localhost", "127.0.0.1").configure_cert(context)
    return context
