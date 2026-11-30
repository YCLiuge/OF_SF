"""Read-only mirror of a single, verified TapTap Windows resource release."""
import hashlib
import io
import struct

from client_build_catalog import BUILD, PATCH, NOVEMBER_PATCH, EVENING_PATCH, TAPTAP_RESOURCES
from game_dispatch import Assets, HASH, PREFIX

# Each YooAsset file name is MD5. Pin the original code container independently with SHA-256.
_NOVEMBER_25 = ("adaa81bdf0836775e181b0e8dcfd0df9.bundle",
                "228dbc28c05eb848fd2948b1a31ae007edac571f06307139f7c7b424597ca2ee")
CODE_BUNDLES = {
    PATCH: ("4c88cdb0e3dc2c89ad1eaaac81d23409.bundle",
            "ba6952cdc626e49f6ee09da985609319ae49a8c9455673990c74bead97f103b0"),
    NOVEMBER_PATCH: _NOVEMBER_25,
    EVENING_PATCH: _NOVEMBER_25,
}


class ReleaseMirror:
    """Expose only the active release's original files through the existing /Resources handler."""

    def __init__(self, client_root, release):
        if not client_root or release not in CODE_BUNDLES:
            raise ValueError("Choose an installed TapTap resource release and its client root")
        self._stock = Assets(client_root)
        if self._stock.build != BUILD or self._stock.patch != release:
            raise ValueError("The mounted client's build or active resource release does not match")
        self.build = BUILD
        self.plaza_version = release
        self._code_file, self._code_sha256 = CODE_BUNDLES[release]
        with self._stock.open_stock(PREFIX + ".version") as stream:
            if stream.read().strip() != release.encode("ascii"):
                raise ValueError("Expected the original stock version pointer")
        # Validate the code bundle before advertising the release.
        with self.open(self._code_file):
            pass

    def open(self, name):
        if name != self._code_file:
            return self._stock.open_stock(name)
        # Serve exactly the verified bytes even if the install is concurrently updated.
        with self._stock.open_stock(name) as stream:
            data = stream.read()
        if hashlib.sha256(data).hexdigest() != self._code_sha256:
            raise ValueError("Official code resource SHA-256 does not match this release")
        return io.BytesIO(data)

    def check(self):
        """Read every active bundle through the same allowlist and digest checks used by HTTP."""
        with self.open(f"{PREFIX}_{self.plaza_version}.bytes") as stream:
            manifest = stream.read()
        total = 0
        verified = 0
        for row in HASH.finditer(manifest):
            name = row[1].decode("ascii") + ".bundle"
            with self.open(name):
                verified += 1
            total += struct.unpack("<Q", row[2])[0]
        return {
            "build": self.build, "release": self.plaza_version,
            "base_manifest_sha256": TAPTAP_RESOURCES.base_digest,
            "manifest_sha256": hashlib.sha256(manifest).hexdigest(),
            "code_bundle": self._code_file, "code_sha256": self._code_sha256,
            "verified_bundles": verified, "verified_bytes": total,
        }
