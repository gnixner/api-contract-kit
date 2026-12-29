"""Small persistence helpers. Never rely on rename alone: fsync file and dir."""
from .ack_contract import digest, version as check_version
import json
import os
import tempfile
from datetime import datetime, timezone


def utcnow():
    return datetime.now(timezone.utc).isoformat()


def dumps(doc):
    return (json.dumps(doc, ensure_ascii=False, indent=2, sort_keys=False) + "\n").encode("utf-8")


def fsync_dir(path):
    fd = os.open(str(path), os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def persist_bytes(path, data):
    """Write bytes atomically and durably: tmp file -> fsync -> rename -> fsync dir."""
    path = str(path)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".persist-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    fsync_dir(os.path.dirname(path))


def read_json(path):
    with open(str(path), "rb") as f:
        return json.loads(f.read().decode("utf-8"))


def persist_json(path, doc):
    persist_bytes(path, dumps(doc))
