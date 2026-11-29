"""Publish the local cxop-browser Certbot lineage. Run through cxop-browser-tls.service."""
import fcntl
import hashlib
import os
from pathlib import Path
import ssl
import subprocess
import tempfile


def command(*args):
    return subprocess.check_output(args, text=True).strip()


def replace_link(path, target, staging):
    if path.is_symlink() and os.readlink(path) == target:
        return
    link = staging / path.name
    link.symlink_to(target)
    os.replace(link, path)


def publish(lineage, destination):
    chain = (lineage / "fullchain.pem").read_bytes()
    key = (lineage / "privkey.pem").read_bytes()
    digest = hashlib.sha256(chain).hexdigest()
    destination.mkdir(mode=0o700, parents=True, exist_ok=True)
    current = destination / ".le-current"
    live = os.readlink(current) if current.is_symlink() else None
    with tempfile.TemporaryDirectory(dir=destination, prefix=".le-stage-") as temp:
        stage = Path(temp)
        if (live not in (".le-a", ".le-b") or
                not (current / "server.crt").is_file() or not (current / "server.key").is_file() or
                (current / "server.crt").read_bytes() != chain or
                (current / "server.key").read_bytes() != key):
            slot = ".le-b" if live == ".le-a" else ".le-a"
            pair = destination / slot
            pair.mkdir(mode=0o700, exist_ok=True)
            for name, data in (("server.crt", chain), ("server.key", key)):
                (stage / name).write_bytes(data)
            ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(stage / "server.crt", stage / "server.key")
            command("openssl", "x509", "-in", stage / "server.crt", "-checkend", "0", "-noout")
            command("setfacl", "-m", "u:472:rx", destination, pair)
            for name in ("server.crt", "server.key"):
                command("setfacl", "-m", "u:472:r", stage / name)
                os.replace(stage / name, pair / name)
            replace_link(current, slot, stage)
        for name in ("server.crt", "server.key"):
            replace_link(destination / name, ".le-current/" + name, stage)
    return digest


def reload_guides(project, digest, marker):
    containers = command("docker", "ps", "-q", "--filter", "label=com.docker.compose.service=admin-guide",
                         "--filter", f"label=com.docker.compose.project.working_dir={project}").split()
    for container in containers:
        state = f"{container} {digest}"
        if marker.exists() and marker.read_text() == state:
            continue
        command("docker", "exec", container, "nginx", "-t")
        command("docker", "exec", container, "nginx", "-s", "reload")
        marker.write_text(state)


def main():
    os.umask(0o077)
    directory = Path(os.environ.get("SITE", "./site")).resolve() / "grafana"
    lock = os.open(directory.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        digest = publish(Path("/etc/letsencrypt/live/cxop-browser"), directory)
    finally:
        os.close(lock)
    reload_guides(Path.cwd(), digest, Path("/run/cxop-browser-tls/nginx"))


if __name__ == "__main__":
    main()
