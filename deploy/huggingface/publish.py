"""Publish the Nexus allowlist to a Docker Space (may require PRO) or update a known Nexus Space."""

import argparse
import json
import tempfile
from pathlib import Path
from time import monotonic, sleep
from urllib.error import URLError
from urllib.request import urlopen

from huggingface_hub import HfApi, SpaceHardware

from deploy.huggingface.package import package


def publish(update=None):
    api = HfApi()
    repo = update or (api.whoami()["name"] + "/nexus-search")
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp) / "space"
        package(folder)
        if update:
            info = api.space_info(repo)
            if (
                info.private
                or info.sdk != "docker"
                or "dashboard/public.py"
                not in api.list_repo_files(repo, repo_type="space")
            ):
                raise RuntimeError("Expected an existing public Nexus Docker Space")
            runtime = api.get_space_runtime(repo)
            if any(
                h and h != SpaceHardware.CPU_BASIC
                for h in (runtime.hardware, runtime.requested_hardware)
            ):
                raise RuntimeError("Only CPU Basic Spaces are supported")
        else:
            api.create_repo(
                repo,
                repo_type="space",
                space_sdk="docker",
                space_hardware=SpaceHardware.CPU_BASIC,
                private=False,
                exist_ok=False,
            )
        print(f"Space: https://huggingface.co/spaces/{repo}", flush=True)
        if update:
            parent = info.sha
        else:
            parent = api.space_info(repo).sha
        change = api.upload_folder(
            parent_commit=parent,
            repo_id=repo,
            repo_type="space",
            folder_path=folder,
            commit_message="Deploy Nexus public dashboard",
        )
        print("Uploaded", change.oid, flush=True)
    deadline = monotonic() + 1800
    while monotonic() < deadline:
        info = api.space_info(repo)
        runtime = api.get_space_runtime(repo)
        print(runtime.stage, flush=True)
        if info.sha != change.oid:
            raise RuntimeError("A newer deployment superseded this upload")
        if runtime.stage == "RUNNING" and info.host:
            url = info.host.rstrip("/")
            if not url.startswith("https://"):
                url = "https://" + url
            try:
                with urlopen(url + "/healthz", timeout=30) as response:
                    if json.load(response)["ready"]:
                        print("Live demo:", url, flush=True)
                        return
            except (URLError, TimeoutError, ValueError):
                print("Waiting for HTTP readiness", flush=True)
        if runtime.stage in ("BUILD_ERROR", "RUNTIME_ERROR", "CONFIG_ERROR"):
            raise RuntimeError(
                "Space failed to start. Check the build and runtime logs."
            )
        sleep(15)
    raise TimeoutError("Space uploaded but readiness was not confirmed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--update",
        metavar="OWNER/SPACE",
        help="Update a previously published Nexus Space",
    )
    publish(parser.parse_args().update)
