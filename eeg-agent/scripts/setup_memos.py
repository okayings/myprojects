"""Install/verify the frozen I04 local host. No Agent-home or global installs."""
from argparse import ArgumentParser
import base64
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import urllib.request


LAB = Path(__file__).resolve().parents[1]
SUPPORT = LAB/"support/memos"


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def download(url, path, expected_size, expected_hash, integrity=None):
    if path.exists() and path.stat().st_size == expected_size and sha256(path) == expected_hash:
        return
    if expected_size > 500_000_000:
        raise ValueError("Asset exceeds the approved 500 MB bound")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name+".partial")
    request = urllib.request.Request(url, headers={"User-Agent":"EEGAgent-Memory-Lab/I04"})
    total = 0
    with urllib.request.urlopen(request, timeout=45) as response, temporary.open("wb") as stream:
        while block := response.read(256*1024):
            total += len(block)
            if total > expected_size:
                raise ValueError("Downloaded asset exceeds its frozen size")
            stream.write(block)
    if total != expected_size or sha256(temporary) != expected_hash:
        raise ValueError("Asset size/hash differs from the reviewed lock")
    if integrity and integrity != "sha512-"+base64.b64encode(hashlib.sha512(temporary.read_bytes()).digest()).decode():
        raise ValueError("NPM registry integrity mismatch")
    temporary.replace(path)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--node", type=Path, required=True)
    parser.add_argument("--npm-cli", type=Path, help="npm-cli.js, required only for --install")
    parser.add_argument("--root", type=Path, default=LAB/".run/i04")
    parser.add_argument("--install", action="store_true", help="Download locked assets and install only inside root")
    args = parser.parse_args()
    node, root = args.node.resolve(), args.root.resolve()
    lock = json.loads((SUPPORT/"runtime-lock.json").read_text(encoding="utf-8"))
    manifest = json.loads((SUPPORT/"embedding-manifest.json").read_text(encoding="utf-8"))
    version = subprocess.check_output([str(node),"--version"],text=True).strip()
    if version != lock["node"]:
        parser.error("This native binary lock was verified with Node "+lock["node"])
    host = root/"memos-host"
    package = host/"node_modules/@memtensor/memos-local-plugin"
    model_base = root/"embedding-models"
    if args.install:
        if not args.npm_cli or not args.npm_cli.is_file():
            parser.error("Supply the local npm-cli.js with --install")
        root.mkdir(parents=True,exist_ok=True)
        download(lock["url"],root/"memos-local-plugin-2.0.16-beta.1.tgz",lock["bytes"],lock["sha256"],lock["integrity"])
        for file in manifest["files"]:
            download(file["url"],model_base/manifest["id"]/file["name"],file["bytes"],file["sha256"])
        host.mkdir(parents=True,exist_ok=True)
        for name in ("package.json","package-lock.json"):
            shutil.copyfile(SUPPORT/name,host/name)
        environment = {**os.environ,"PATH":str(node.parent)+os.pathsep+os.environ.get("PATH",""),
                       "npm_config_cache":str(root/"npm-cache")}
        subprocess.run([str(node),str(args.npm_cli.resolve()),"ci","--ignore-scripts","--no-audit","--no-fund",
                        "--cache",str(root/"npm-cache")],cwd=host,env=environment,check=True)
        # Only the prebuilt installer is run; no compilation/global installer fallback.
        subprocess.run([str(node),"../prebuild-install/bin.js","--runtime","node","--target",version[1:]],
                       cwd=host/"node_modules/better-sqlite3",env=environment,check=True)
        shutil.copyfile(SUPPORT/"embedding-manifest.json",root/"embedding-manifest.json")
        config = {"node":str(node),"package_root":str(package),"home":str(root/"memos-home"),
                  "model_base":str(model_base),"embedding_manifest":str(root/"embedding-manifest.json"),
                  "experience_db":str(root/"experience.sqlite"),"source_stores":[],"timeout_s":45}
        config_path = root/"memos.json"
        if not config_path.exists():
            config_path.write_text(json.dumps(config,indent=2),encoding="utf-8")
    installed = json.loads((package/"package.json").read_text(encoding="utf-8"))
    if (installed["name"],installed["version"]) != (lock["package"],lock["version"]):
        raise ValueError("Installed MemOS package differs from the lock")
    for file in manifest["files"]:
        path = model_base/manifest["id"]/file["name"]
        if path.stat().st_size != file["bytes"] or sha256(path) != file["sha256"]:
            raise ValueError("Frozen embedding asset changed: "+file["name"])
    binary = host/"node_modules/better-sqlite3/build/Release/better_sqlite3.node"
    if sha256(binary) != lock["native_sqlite"]["sha256"]:
        raise ValueError("Native SQLite prebuilt differs from the reviewed binary")
    print(json.dumps({"verified":True,"node":version,"package":installed["name"],"version":installed["version"],
                      "embedding_bytes":manifest["total_bytes"],"native_sha256":sha256(binary)}))


if __name__ == "__main__":
    main()
