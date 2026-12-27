"""Build a source overlay and the optional Windows bootstrapper, using only listed inputs."""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import subprocess
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "dist"
MANIFEST = "程序/artifacts/package-manifest.json"
RUNTIME = "程序/artifacts/source-runtime.json"
VERSION = "程序/docs/client-version.json"
NOTICES = ("NOTICE.md", "docs/third-party/FFXIVTools-MIT.txt")
DOCS = ("使用说明.txt", "动作与衣柜使用指南.txt", "Blender 导出说明.txt")
BASE_URL = "https://gitee.com/kilislan-wei/ffxiv_offline_glamour/releases/download/"
REVISION = "r5.11"
NAME = "Glamour-Blender-" + REVISION


def check(value, message):
    if not value:
        raise ValueError(message)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def encode(data):
    return (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode()


def safe(name):
    return bool(name and "\\" not in name and ":" not in name and "\0" not in name
                and all(seg not in ("", ".", "..") and not seg.endswith((" ", "."))
                        for seg in name.split("/")))


def read(name):
    check(safe(name), "Invalid path: " + name)
    src = ROOT / name
    check(src.is_file() and src.resolve() == src, "Missing or linked source: " + name)
    return src.read_bytes()


def source_name(name):
    if name == "LICENSE":
        return name
    if name in DOCS:
        return "docs/" + name
    if name == VERSION or (name.startswith(("程序/demo/", "程序/tools/")) and name.endswith(".py")):
        return "src/" + name.removeprefix("程序/")
    raise ValueError("Unexpected distribution input: " + name)


def overlay():
    settings = json.loads(read("packaging/upstream.json"))
    metadata = settings["template"]
    check(settings["archive"].startswith(BASE_URL + metadata["version"] + "/"), "Unexpected upstream URL")
    base = metadata["files"]
    selected = json.loads(read("packaging/overlay.json"))
    check(len(selected) == len(set(selected)) and not set(selected).intersection(base), "Repeated file")
    check(all(safe(n) for n in [*base, *selected]), "Invalid inventory path")
    files = {key: read(source_name(key)) for key in selected}
    for path, data in files.items():
        if path.endswith(".py"):
            compile(data, path, "exec", dont_inherit=True)
    expected = {source_name(key) for key in selected if key.startswith("程序/")}
    actual = {p.relative_to(ROOT).as_posix() for p in (ROOT / "src").rglob("*")
              if p.is_file() and p.suffix in {".py", ".json"}}
    check(expected == actual, "Files outside the source inventory: " + str(expected ^ actual))
    client = json.loads(files[VERSION])
    check(all(metadata[k] == v for k, v in client.items()), "Version mismatch")
    check("r%d.%d" % (client["build_revision"], client["patch_revision"]) == REVISION, "Wrong revision")
    hashes = {**base, **{k: sha(v) for k, v in files.items()}}
    modules = {k.removeprefix("程序/"): hashes[k] for k in sorted(hashes)
               if k.startswith(("程序/demo/", "程序/tools/")) and k.endswith(".py")}
    files[RUNTIME] = encode(dict(version=1, format="source-py-v1", modules=modules,
                                 profiles=settings["profiles"]))
    hashes[RUNTIME] = sha(files[RUNTIME])
    metadata.update(files=dict(sorted(hashes.items())), code_modules=len(modules),
                    bytes=metadata["bytes"] + sum(map(len, files.values())))
    files[MANIFEST] = encode(metadata)
    # Notices are outside the runtime inventory. They accompany both copies of the software.
    for name in NOTICES:
        files[name] = read(name)
    inventory = {**metadata["files"], **{n: sha(files[n]) for n in (MANIFEST, *NOTICES)}}
    check(len(inventory) == len({k.casefold() for k in inventory}), "Windows path collision")
    return files, inventory, settings


def pack(inputs):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as z:
        for name, content in sorted(inputs.items()):
            check(safe(name), name)
            zi = zipfile.ZipInfo(name, date_time=(2026, 12, 27, 0, 0, 0))
            zi.create_system = 3
            zi.external_attr = 0o100644 << 16
            z.writestr(zi, content, zipfile.ZIP_DEFLATED, compresslevel=9)
    with zipfile.ZipFile(data) as z:
        check(z.testzip() is None and set(z.namelist()) == set(inputs), "ZIP verification failed")
    return data.getvalue()


def note(name):
    data = read("packaging/" + name).decode("utf-8-sig").replace("\r\n", "\n")
    return data.replace("\n", "\r\n").encode("utf-8-sig")


def installer(patch, inventory, settings):
    sdk = Path(os.environ["SystemRoot"]) / "Microsoft.NET/Framework64/v4.0.30319"
    compiler = sdk / "csc.exe"
    check(compiler.is_file(), "The .NET Framework C# compiler is required for Setup.")
    fields = {
        "Name": "幻化柜-Blender-" + REVISION,
        "Revision": REVISION,
        "Upstream": settings["archive"],
        "Prefix": settings["prefix"],
        "Base": settings["template"]["base_archive_sha256"],
        "Overlay": sha(patch),
    }
    values = ["public const string %s = %s;" % (k, json.dumps(v)) for k, v in fields.items()]
    values.extend(["public const long Size = %d;" % settings["archive_size"],
                   "public const int Count = %d;" % len(inventory)])
    with tempfile.TemporaryDirectory(dir=DIST) as folder:
        temp = Path(folder)
        (temp / "Stamp.cs").write_text("namespace GlamourSetup {static class Stamp {" + "\n".join(values)
                                       + "}}", encoding="ascii")
        (temp / "overlay.zip").write_bytes(patch)
        (temp / "files").write_bytes("".join(digest + "  " + path + "\n"
                                            for path, digest in sorted(inventory.items())).encode())
        for name in ("Program.cs", "Install.cs", "setup.manifest"):
            (temp / name).write_bytes(read("installer/" + name))
        refs = ["System.dll", "System.Core.dll", "System.Drawing.dll",
                "System.Windows.Forms.dll", "System.IO.Compression.dll"]
        subprocess.run([str(compiler), "/nologo", "/noconfig", "/target:winexe", "/optimize+",
                        "/debug-", "/codepage:65001", "/warnaserror+", "/out:GlamourSetup.exe",
                        "/win32manifest:setup.manifest", "/resource:files,files",
                        "/resource:overlay.zip,overlay", *["/r:" + str(sdk / f) for f in refs],
                        "Program.cs", "Install.cs", "Stamp.cs"], cwd=temp, check=True)
        return (temp / "GlamourSetup.exe").read_bytes()


def verify_dir(folder, inventory):
    folder = Path(folder).resolve(strict=True)
    for key, digest in inventory.items():
        f = folder / key
        check(f.resolve() == f and f.is_file() and sha(f.read_bytes()) == digest, "Mismatch: " + key)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--update-only", action="store_true", help="Build the manual patch without compiling C#")
    parser.add_argument("--verify-dir", type=Path, help="Read-only verification of a patched program")
    args = parser.parse_args()
    files, inventory, settings = overlay()
    if args.verify_dir:
        verify_dir(args.verify_dir, inventory)
        print("Verified", len(inventory), "files")
        return
    DIST.mkdir(exist_ok=True)
    check(DIST.resolve() == DIST, "Output directory must be local to the repository")
    contents = {"更新文件/" + k: v for k, v in files.items()}
    contents["更新说明.txt"] = note("更新说明.txt")
    patch = pack(contents)
    output = {NAME + "-Update.zip": patch}
    if not args.update_only:
        setup = {"安装幻化柜.exe": installer(patch, inventory, settings), "安装说明.txt": note("安装说明.txt"),
                 **{key: files[key] for key in ("LICENSE", *NOTICES)}}
        output[NAME + "-Setup.zip"] = pack(setup)
    sums = ""
    for filename, content in sorted(output.items()):
        (DIST / filename).write_bytes(content)
        sums += sha(content) + "  " + filename + "\n"
    (DIST / "SHA256SUMS.txt").write_bytes(sums.encode())
    print(sums, end="")


if __name__ == "__main__":
    main()
