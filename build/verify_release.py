"""Verify the stable installer and write public checksums/build metadata."""
import hashlib
from importlib import metadata
import json
from pathlib import Path
import struct
import sys

import pefile
from PyInstaller.archive.readers import CArchiveReader

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app_metadata import APP_NAME, APP_VERSION


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def verify_icon(executable, icon):
    data = icon.read_bytes()
    expected = []
    for index in range(struct.unpack_from("<H", data, 4)[0]):
        entry = struct.unpack_from("<BBBBHHII", data, 6 + 16 * index)
        expected.append(sha256(data[entry[-1]:entry[-1] + entry[-2]]))
    pe = pefile.PE(str(executable))
    try:
        actual = []
        for group in pe.DIRECTORY_ENTRY_RESOURCE.entries:
            if group.id == 3:
                for entry in group.directory.entries:
                    for language in entry.directory.entries:
                        resource = language.data.struct
                        actual.append(sha256(pe.get_data(resource.OffsetToData, resource.Size)))
        assert sorted(actual) == sorted(expected), executable.name + ": icon differs"
        strings = {}
        for group in pe.FileInfo:
            for entry in group:
                for table in getattr(entry, "StringTable", []):
                    strings.update({key.decode(): value.decode() for key, value in table.entries.items()})
        assert strings["ProductName"] == APP_NAME, executable.name + ": product name differs"
        assert strings["ProductVersion"] == APP_VERSION + ".0", executable.name + ": version differs"
        assert strings["FileVersion"] == APP_VERSION + ".0", executable.name + ": file version differs"
        assert strings["FileDescription"].startswith(APP_NAME + " · ")
    finally:
        pe.close()


def main():
    dist = ROOT / "release-dist"
    installer = dist / ("aTrustAutoLogin_Setup-v%s.exe" % APP_VERSION)
    payload = ("atrust_autologin.exe", "config_gui.exe", "config_cli.exe", "uninstall.exe")
    setup_archive = CArchiveReader(str(installer))
    archives = {}
    hashes = {}
    forbidden = {"config.json", "atrust.log", "atrust.log.1", "atrust.pid",
                 "atrust.pid.identity", "config_gui.pid"}
    for name in (*payload, installer.name):
        path = dist / name
        hashes[name] = sha256(path.read_bytes())
        archive = CArchiveReader(str(path))
        archives[name] = archive
        assert not any(key.replace("\\", "/").split("/")[-1] in forbidden for key in archive.toc)
        assert "app_metadata" in archive.open_embedded_archive("PYZ.pyz").toc
        kind = "setup" if path == installer else "uninstall" if name == "uninstall.exe" else "app"
        verify_icon(path, ROOT / "build" / (kind + "_icon.ico"))
        if name in payload:
            key = next(key for key in setup_archive.toc
                       if key.replace("\\", "/") == "payload/" + name)
            assert sha256(setup_archive.extract(key)) == hashes[name], name + ": payload differs"
    for name in ("config_gui.exe", "uninstall.exe", installer.name):
        archive = archives[name]
        assert "desktop_ui" in archive.open_embedded_archive("PYZ.pyz").toc
        for asset in ("app_icon.ico", "setup_icon.ico", "uninstall_icon.ico", "app_icon_64.png",
                      "app_icon_96.png", "app_icon_128.png", "app_icon_256.png"):
            key = next(key for key in archive.toc if key.replace("\\", "/") == "assets/" + asset)
            assert archive.extract(key) == (ROOT / "build" / asset).read_bytes(), asset + ": asset differs"
    sources = sorted([*ROOT.glob("*.py"), *(ROOT / "build").glob("*.py"),
                      ROOT / "requirements.txt", ROOT / "config.example.json"])
    manifest = {
        "product": APP_NAME, "version": APP_VERSION,
        "installer": installer.name, "sha256": hashes,
        "source_hash_format": "UTF-8 bytes with CRLF normalized to LF",
        "source_sha256": {path.relative_to(ROOT).as_posix(): sha256(
            path.read_bytes().replace(b"\r\n", b"\n")) for path in sources},
        "build_environment": {"python": sys.version.split()[0], **{
            name: metadata.version(name) for name in ("PyInstaller", "customtkinter", "Pillow", "pefile")}},
        "checks": ["embedded payload matches", "product name and versions match", "icons match",
                   "branding resources match", "shared modules embedded", "no user config/log/PID files"],
    }
    manifest_path = dist / "release-manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    sums = "".join("%s  %s\n" % (hashes[name], name) for name in (*payload, installer.name))
    sums += "%s  %s\n" % (sha256(manifest_path.read_bytes()), manifest_path.name)
    (dist / "SHA256SUMS.txt").write_text(sums, encoding="utf-8")
    print("Verified stable installer, four embedded programs, five version resources/icons, and GUI assets.")
    print("No user config, log or PID files are embedded.")
    print("Installer SHA256: " + hashes[installer.name])


if __name__ == "__main__":
    main()
