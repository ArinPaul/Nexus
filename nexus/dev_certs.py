"""Bootstrap private Docker demo volumes. Never overwrite existing credentials."""

import os
import subprocess
from pathlib import Path

ROLES = ("gateway", "outbound", "replicas", "writer", "reader")


def issue(base, *, local=False):
    dirs = {role: base / role for role in ROLES}
    expected = [
        folder / name
        for folder in dirs.values()
        for name in ("key.pem", "cert.pem", "trust.pem")
    ]
    if all(path.is_file() for path in expected):
        return
    if any(path.exists() for path in expected):
        raise RuntimeError("partial certificate set, refusing to overwrite it")
    if not local:
        os.umask(0o077)
    for role, folder in dirs.items():
        folder.mkdir(exist_ok=True, parents=True)
        sans = "DNS:gateway,IP:127.0.0.1"
        if role == "replicas" and not local:
            sans = ",".join(
                "DNS:" + name for name in ("east1", "east2", "west1", "west2")
            )
        subprocess.run(
            [
                "openssl",
                "req",
                "-x509",
                "-newkey",
                "rsa:2048",
                "-nodes",
                "-days",
                "30",
                "-subj",
                f"/CN={role}",
                "-addext",
                "subjectAltName=" + sans,
                "-keyout",
                str(folder / "key.pem"),
                "-out",
                str(folder / "cert.pem"),
            ],
            check=True,
            stderr=subprocess.PIPE,
        )
    for role, peers in {
        "gateway": ["writer", "reader"],
        "writer": ["gateway"],
        "reader": ["gateway"],
        "outbound": ["replicas"],
        "replicas": ["outbound"],
    }.items():
        folder = dirs[role]
        (folder / "trust.pem").write_bytes(
            b"".join((dirs[peer] / "cert.pem").read_bytes() for peer in peers)
        )
        for item in [folder, *folder.glob("*.pem")]:
            if not local:
                os.chown(item, 10001, 10001)


if __name__ == "__main__":
    issue(Path("/identities"))
