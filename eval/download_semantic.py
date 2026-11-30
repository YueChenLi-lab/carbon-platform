"""Explicitly download revision-pinned public evaluation weights to a local directory."""
import argparse
import json
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, required=True)
    args = parser.parse_args()
    from huggingface_hub import snapshot_download

    manifest = json.loads(Path(__file__).with_name("semantic-models.json").read_text("utf-8"))
    for purpose, model in manifest.items():
        snapshot_download(model["repo"], revision=model["revision"], token=False,
                          local_dir=args.directory / purpose, allow_patterns=model["files"])
        print(f"{purpose}: {model['repo']}@{model['revision']}")


if __name__ == "__main__":
    main()
