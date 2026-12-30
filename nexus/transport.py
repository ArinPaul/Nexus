"""Optional mutual TLS for a gRPC client or listener."""

from pathlib import Path

import grpc


def credentials(directory):
    folder = Path(directory)
    return tuple(
        (folder / name).read_bytes() for name in ("trust.pem", "key.pem", "cert.pem")
    )


def channel(target, directory=None):
    if directory is None:
        return grpc.insecure_channel(target)
    roots, key, cert = credentials(directory)
    return grpc.secure_channel(target, grpc.ssl_channel_credentials(roots, key, cert))


def listen(server, address, directory=None):
    if directory is None:
        return server.add_insecure_port(address)
    roots, key, cert = credentials(directory)
    identity = grpc.ssl_server_credentials(
        [(key, cert)], root_certificates=roots, require_client_auth=True
    )
    return server.add_secure_port(address, identity)
