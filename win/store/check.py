"""Exercise the actual Blood provider, never logging record bytes."""
import concurrent.futures
import ctypes
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import uuid


probe = Path(sys.argv[1]).resolve(strict=True)
path = ctypes.create_unicode_buffer(260)
assert ctypes.windll.shell32.SHGetFolderPathW(None, 28, None, 0, path) == 0
parent = Path(path.value)
root = parent / ("shh-storage-trial-" + uuid.uuid4().hex)
junction = root.with_name(root.name + "-junction")
assert not root.exists() and not junction.exists()


def call(action, name, data=b"", folder=root):
    p = subprocess.run([probe, action, folder, name], input=data, capture_output=True, timeout=15)
    assert not p.stdout and not p.stderr, (action, p.returncode)
    return p.returncode


try:
    assert call("root", "-", folder=parent / "SHH") == 0
    assert call("read", "missing") == 1 and not root.exists()
    for bad in ["..", "a:b", r"..\invalid", "/file", "-x", "z" * 129]:
        assert call("reserve", bad, b"x") == 1
    assert call("reserve", "empty") == 1
    assert call("reserve", "large", bytes(16385)) == 1
    assert call("reserve", "outside", b"x", root / "nested") == 1
    assert not root.exists()
    records = [secrets.token_bytes(16384) for _ in range(6)]
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(lambda data: call("reserve", "box", data), records))
    assert sorted(results) == [0, 1, 1, 1, 1, 1], results
    expected = records[results.index(0)]
    record = root / "alias-box.dpapi"
    stored = record.read_bytes()
    assert expected[:32] not in stored and expected[-32:] not in stored
    assert call("reserve", "Box", b"x") == 1
    assert call("read", "box", expected) == 0
    assert call("read", "Box", expected) == 1
    assert call("read", "other") == 1 and list(root.iterdir()) == [record]
    print("Create-only race, case collision, protected bytes and process restart passed")

    subprocess.run(["cmd", "/d", "/c", "mklink", "/J", junction, root], check=True, capture_output=True)
    assert call("read", "box", expected, junction) == 1
    assert call("reserve", "new", b"x", junction) == 1
    junction.rmdir()
    os.link(record, root / "hardlink")
    assert call("read", "box", expected) == 1
    (root / "hardlink").unlink()
    assert call("read", "box", expected) == 0
    record.write_bytes(stored[:-1])
    assert call("read", "box", expected) == 1
    record.write_bytes(stored)
    assert call("read", "box", expected) == 0
    subprocess.run(["icacls", record, "/grant", "*S-1-5-18:R"], check=True, capture_output=True)
    assert call("read", "box", expected) == 1
    record.unlink()
    assert call("read", "box") == 1 and not record.exists()
    assert call("prepare", "laptop") == 0
    assert call("lookup", "laptop") == 0
    assert call("prepare", "laptop") == 1
    assert call("lookup", "laptop") == 0
    (root / "alias-laptop.dpapi").unlink()
    assert call("lookup", "laptop") == 1
    subprocess.run(["icacls", root, "/grant", "*S-1-5-18:R"], check=True, capture_output=True)
    assert call("reserve", "unsafe", b"x") == 1 and not list(root.iterdir())
    assert call("prepare", "unsafe") == 1 and not list(root.iterdir())
    print("Enrollment reservation, restart lookup without invitation and pre-send refusal passed")
    print("Junction, hardlink, damage, missing record and ACL refusals passed")
finally:
    if junction.exists():
        junction.rmdir()
    if root.exists():
        shutil.rmtree(root)
