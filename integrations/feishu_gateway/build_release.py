"""Package source/templates with a hash manifest, excluding all private state."""
import argparse
import hashlib
import io
import json
import tarfile
from pathlib import Path


def build(directory):
    root = Path(__file__).resolve().parent
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    explicit = {".env.example", ".gitignore", "requirements.txt",
                "directory.example.json", "directory.v2.example.json", "service.example.json"}
    files = sorted(path for path in root.iterdir()
                   if path.is_file() and not path.is_symlink()
                   and (path.suffix in (".py", ".md") or path.name in explicit))
    manifest = {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in files}
    archive = directory / "feishu_frontend.tar.gz"
    with tarfile.open(archive, "w:gz") as bundle:
        for path in files:
            bundle.add(path, arcname="feishu_frontend/" + path.name, recursive=False)
        raw = json.dumps(manifest, ensure_ascii=False, indent=2).encode()
        info = tarfile.TarInfo("feishu_frontend/MANIFEST.json")
        info.size = len(raw)
        info.mode = 0o600
        bundle.addfile(info, io.BytesIO(raw))
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    archive.with_suffix(archive.suffix + ".sha256").write_text(digest + "  " + archive.name + "\n")
    return archive


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", default="dist")
    args = parser.parse_args()
    print(build(args.output).resolve())
