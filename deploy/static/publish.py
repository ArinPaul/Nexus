"""Build a free, self-contained Static Space from an offline Nexus export."""

import argparse
import json
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent


def build(folder):
    data = json.loads((ROOT / "data/space-export.json").read_text())
    if len(data["catalog"]) != 2048 or len(data["trace"]) != 4:
        raise ValueError("Incomplete sample export")
    data["benchmarks"] = {
        n: json.loads((ROOT / f"benchmarks/{n}.json").read_text())
        for n in ("replicated-load", "snapshot-load", "quality", "ann", "ann-ef96")
    }
    folder.mkdir(exist_ok=False)
    (folder / "python-license.txt").write_text(data.pop("license"))
    (folder / "collection.json").write_text(json.dumps(data, separators=(",", ":")))
    html = (ROOT / "dashboard/index.html").read_text()
    html = (
        html.replace('href="/style.css"', 'href="./style.css"')
        .replace(
            '<script src="/app.js" defer></script>',
            '<script src="./browser.js" defer></script>\n    <script src="./app.js" defer></script>',
        )
        .replace("Local demo", "Browser demo")
        .replace("Connecting to Nexus…", "Loading the Nexus sample index…")
    )
    (folder / "index.html").write_text(html)
    for file in (
        HERE / "README.md",
        HERE / "browser.js",
        ROOT / "dashboard/app.js",
        ROOT / "dashboard/style.css",
    ):
        shutil.copyfile(file, folder / file.name)


def publish(repo):
    from huggingface_hub import HfApi

    api = HfApi()
    info = api.space_info(repo)
    if info.private or info.sdk != "static":
        raise ValueError("Expected a public static Space")
    with TemporaryDirectory() as tmp:
        folder = Path(tmp) / "space"
        build(folder)
        commit = api.upload_folder(
            repo_id=repo,
            repo_type="space",
            folder_path=folder,
            parent_commit=info.sha,
            commit_message="Publish Nexus in-browser search and recorded gRPC exercise",
        )
        print(commit.oid, api.space_info(repo).host)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--output", type=Path)
    target.add_argument("--space")
    args = parser.parse_args()
    if args.space:
        publish(args.space)
    else:
        build(args.output)
