"""Volume layout, cross-process write lock, current pointer and package store.

Layout (all under the single mounted volume):

  <volume>/
    registry.db          SQLite bookkeeping (WAL)
    .lock                cross-process exclusive lock file (flock)
    current              generation id, e.g. "000001"; the only public switch
    packages/            private immutable ZIP store (never served directly)
      core/<version>/<filename>
      profiles/<id>/<version>/<filename>
    snapshots/<gen>/     immutable generations
      registry.json      the public registry document for this generation
      manifest.json      format version, package map {path: sha256}, reason
    tmp/                 operation staging; orphaned dirs are reclaimable

The current pointer and snapshots are the public contract; SQLite alone can never
switch what is served.
"""
import fcntl
import os
import uuid
from pathlib import Path

from .ack_contract import site_id

from .errors import Unavailable, RecoveryFailed
from .util import digest, fsync_dir, persist_bytes, persist_json, read_json, utcnow

VOLUME_FORMAT = 2
LOCK_TIMEOUT = 30


class WriteLock:
    """Exclusive cross-process lock. Both the service and the offline CLI take it."""

    def __init__(self, volume, *, readonly=False):
        self.volume = Path(volume)
        self.readonly = readonly
        self.fd = None

    def acquire(self, timeout=LOCK_TIMEOUT):
        import errno
        import time
        flags = os.O_RDONLY if self.readonly else os.O_CREAT | os.O_RDWR
        flag = os.open(str(self.volume / ".lock"), flags, 0o600)
        deadline = time.time() + timeout
        while True:
            try:
                mode = fcntl.LOCK_SH if self.readonly else fcntl.LOCK_EX
                fcntl.flock(flag, mode | fcntl.LOCK_NB)
                self.fd = flag
                return self
            except OSError as exc:
                if exc.errno not in (errno.EACCES, errno.EAGAIN):
                    os.close(flag)
                    raise Unavailable("获取写入锁失败: %s" % exc)
                if time.time() >= deadline:
                    os.close(flag)
                    raise Unavailable("写入锁超时，另一进程可能持有锁或曾异常退出")
                time.sleep(0.05)

    def release(self):
        if self.fd is not None:
            fcntl.flock(self.fd, fcntl.LOCK_UN)
            os.close(self.fd)
            self.fd = None

    def __enter__(self):
        return self.acquire()

    def __exit__(self, *exc):
        self.release()


class Volume:
    def __init__(self, path):
        self.path = Path(path)
        self.db_path = self.path / "registry.db"
        self.current_path = self.path / "current"
        self.packages = self.path / "packages"
        self.snapshots = self.path / "snapshots"
        self.tmp = self.path / "tmp"

    @classmethod
    def init(cls, path):
        vol = cls(path)
        if (vol.path / "VOLUME_FORMAT").exists():
            raise Unavailable("卷已初始化: %s" % vol.path)
        for d in (vol.path, vol.packages / "core", vol.packages / "profiles",
                  vol.snapshots, vol.tmp):
            d.mkdir(parents=True, exist_ok=True)
        persist_json(vol.path / "VOLUME_FORMAT", {"format": VOLUME_FORMAT, "siteId": uuid.uuid4().hex})
        persist_bytes(vol.current_path, b"")
        fsync_dir(vol.path)
        return vol

    def require_initialized(self):
        marker = self.path / "VOLUME_FORMAT"
        if not marker.exists():
            raise Unavailable("卷未初始化，先运行 init: %s" % self.path)
        self.format_info()
        for d in (self.packages, self.snapshots, self.tmp):
            if not d.is_dir():
                raise Unavailable("卷目录缺失: %s" % d)
        return self

    def format_info(self):
        marker = read_json(self.path / "VOLUME_FORMAT")
        if not isinstance(marker, dict) or type(marker.get("format")) is not int:
            raise Unavailable("卷格式版本不兼容")
        if marker == {"format": 1}:
            return marker
        if marker.get("format") != VOLUME_FORMAT or set(marker) - {"format", "siteId", "previousSiteId"}:
            raise Unavailable("卷格式版本不兼容")
        try:
            site_id(marker.get("siteId"))
            if marker.get("previousSiteId") is not None:
                site_id(marker["previousSiteId"])
        except ValueError as exc:
            raise RecoveryFailed("卷身份无效") from exc
        return marker

    def begin_upgrade(self, *, fork=False):
        # Called under the volume lock, or on a private restore before exposure.
        marker = self.format_info()
        if marker["format"] == 1 or fork:
            marker = {"format": VOLUME_FORMAT, "siteId": uuid.uuid4().hex,
                      "previousSiteId": marker.get("siteId")}
            persist_json(self.path / "VOLUME_FORMAT", marker)
        return marker

    def finish_upgrade(self, marker):
        if "previousSiteId" in marker:
            persist_json(self.path / "VOLUME_FORMAT", {"format": VOLUME_FORMAT, "siteId": marker["siteId"]})

    # -- current pointer ------------------------------------------------------
    def read_current(self):
        try:
            raw = self.current_path.read_bytes().decode("ascii").strip()
        except FileNotFoundError:
            raise RecoveryFailed("current 指针文件缺失")
        return raw or None

    def validate_current(self):
        """Pointer consistency: run at startup before serving anything."""
        current = self.read_current()
        if current is None:
            return None
        if not current.isdigit():
            raise RecoveryFailed("current 指针内容非法: %r" % current)
        if not (self.snapshots / current).is_dir():
            raise RecoveryFailed("current 指向不存在的代次 %s" % current)
        if read_json(self.snapshots / current / "manifest.json").get("generation") != current:
            raise RecoveryFailed("代次清单与目录名不一致: %s" % current)
        return current

    def write_current(self, generation):
        persist_bytes(self.current_path, (generation + "\n").encode("ascii"))

    # -- snapshots ---------------------------------------------------------------
    def snapshot_dir(self, generation):
        return self.snapshots / generation

    def next_generation(self):
        """Allocate the next generation number from on-disk facts.

        Orphaned snapshot directories (crashed candidates) only consume a number;
        the pointer itself is validated separately so history can never be rewound.
        """
        current = self.validate_current()
        numbers = [int(d.name) for d in self.snapshots.iterdir() if d.name.isdigit()]
        highest = max(numbers) if numbers else 0
        if current and int(current) > highest:
            raise RecoveryFailed("current 代次不在快照目录中: %s" % current)
        return "%06d" % (highest + 1)

    def write_snapshot(self, generation, registry_bytes, manifest_bytes):
        target = self.snapshot_dir(generation)
        if target.exists():
            raise Unavailable("代次目录已存在，拒绝覆盖: %s" % generation)
        target.mkdir()
        persist_bytes(target / "registry.json", registry_bytes)
        persist_bytes(target / "manifest.json", manifest_bytes)
        fsync_dir(target)
        fsync_dir(self.snapshots)

    def read_registry(self, generation):
        return read_json(self.snapshot_dir(generation) / "registry.json")

    def read_manifest(self, generation):
        return read_json(self.snapshot_dir(generation) / "manifest.json")

    # -- package store ---------------------------------------------------------
    def package_path(self, category, *parts):
        return self.packages / category / Path(*parts)

    def store_package(self, category, *parts, data):
        target = self.package_path(category, *parts)
        if target.exists():
            if digest(data) != digest(target.read_bytes()):
                raise Unavailable("私有包库同路径内容不一致: %s" % target)
            return target, False
        target.parent.mkdir(parents=True, exist_ok=True)
        persist_bytes(target, data)
        return target, True

    def package_digest(self, category, *parts):
        target = self.package_path(category, *parts)
        if not target.is_file():
            raise RecoveryFailed("私有包缺失: %s" % target)
        return digest(target.read_bytes())

    # -- staging ---------------------------------------------------------------
    def stage_dir(self, op_id):
        target = self.tmp / op_id
        target.mkdir(parents=True, exist_ok=False)
        return target

    def reclaim_staging(self, keep=()):
        reclaimed = []
        if not self.tmp.is_dir():
            return reclaimed
        for entry in sorted(self.tmp.iterdir()):
            if entry.name not in keep and entry.is_dir():
                import shutil
                shutil.rmtree(entry)
                reclaimed.append(entry.name)
        if reclaimed:
            fsync_dir(self.tmp)
        return reclaimed
