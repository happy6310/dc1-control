"""Build a script-only OpenWrt opkg package using the Python standard library."""
import argparse
import gzip
import io
from pathlib import Path
import tarfile
import re

SOURCE = Path(__file__).resolve().parent
VERSION = "1.2.8-1"

def versioned(name):
    text = (SOURCE / name).read_text()
    return re.sub(r'1\.2\.\d+', VERSION.split('-')[0], text).encode()


def tar_bytes(files, include_dirs=True):
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w", format=tarfile.USTAR_FORMAT) as archive:
        directories = {parent for name, _, _ in files for parent in Path(name).parents}
        for directory in sorted(directories) if include_dirs else ():
            item = tarfile.TarInfo("." if directory == Path(".") else "./" + directory.as_posix())
            item.type = tarfile.DIRTYPE
            item.mode = 0o755
            archive.addfile(item)
        for name, mode, content in files:
            item = tarfile.TarInfo("./" + name)
            item.mode = mode
            item.size = len(content)
            archive.addfile(item, io.BytesIO(content))
    return stream.getvalue()


def maintainer_script(action):
    return ('#!/bin/sh\n. "${IPKG_INSTROOT}/lib/functions.sh"\n'
            'default_' + action + ' "$0" "$@"\n').encode()


def build(destination):
    data = tar_bytes([
        ("usr/lib/dc1-control/controller.py", 0o644, versioned("controller.py")),
        ("usr/lib/dc1-control/index.html", 0o644, versioned("index.html")),
        ("etc/init.d/dc1-control", 0o755, (SOURCE / "dc1-control.init").read_bytes()),
        ("www/luci-static/resources/view/dc1-control.js", 0o644, (SOURCE / "luci/dc1-control.js").read_bytes()),
        ("www/luci-static/resources/dc1-control/index.html", 0o644, versioned("index.html")),
        ("usr/share/luci/menu.d/dc1-control.json", 0o644, (SOURCE / "luci/menu.json").read_bytes()),
        ("usr/share/rpcd/acl.d/dc1-control.json", 0o644, (SOURCE / "luci/acl.json").read_bytes()),
        ("usr/libexec/rpcd/dc1-control", 0o755, (SOURCE / "luci/rpc.py").read_bytes()),
        ("etc/config/dc1control", 0o644, b"config service 'main'\n    option interface 'lan'\n    option lan_web '1'\n"),
    ])
    control = f"""Package: dc1-control
Version: {VERSION}
Architecture: all
Depends: python3, python3-sqlite3, luci-base, rpcd
Section: net
Priority: optional
Maintainer: DC1 Control
Installed-Size: {len(data)}
Description: Local Phicomm DC1 control panel with device discovery and schedules.
""".encode()
    metadata = tar_bytes([
        ("control", 0o644, control),
        ("conffiles", 0o644, b"/etc/config/dc1control\n"),
        ("postinst", 0o755, maintainer_script("postinst")),
        ("postinst-pkg", 0o755, b'#!/bin/sh\n[ -z "$IPKG_INSTROOT" ] || exit 0\nrm -f /tmp/luci-indexcache*\n/etc/init.d/rpcd reload\n'),
        ("prerm", 0o755, maintainer_script("prerm")),
    ])
    package = tar_bytes([
        ("debian-binary", 0o644, b"2.0\n"),
        ("control.tar.gz", 0o644, gzip.compress(metadata, mtime=0)),
        ("data.tar.gz", 0o644, gzip.compress(data, mtime=0)),
    ], include_dirs=False)
    path = destination / f"dc1-control_{VERSION}_all.ipk"
    path.write_bytes(gzip.compress(package, mtime=0))
    return path


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output_directory", nargs="?", type=Path, default=Path.cwd())
    print(build(parser.parse_args().output_directory))
