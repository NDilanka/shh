"""Run an encrypted fixture in a fresh loopback-only Linux network namespace."""
import fcntl
import os
import socket
import struct
import sys

if os.geteuid() == 0:
    raise SystemExit("use an ordinary account")
if len(sys.argv) < 2:
    raise SystemExit("usage: loopback.py command [arguments]")
if sys.argv[1] != "--inside":
    os.environ["PARENT_NETNS"] = os.readlink("/proc/self/ns/net")
    os.execvp("unshare", ["unshare", "-cn", "--keep-caps", sys.executable, "-I",
                          __file__, "--inside", *sys.argv[1:]])
if os.environ.pop("PARENT_NETNS") == os.readlink("/proc/self/ns/net"):
    raise SystemExit("network namespace was not isolated")
if socket.if_nameindex() != [(1, "lo")]:
    raise SystemExit("expected only a fresh loopback")
with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as ip:
    flags = struct.unpack_from("H", fcntl.ioctl(ip, 0x8913, struct.pack("16s24x", b"lo")), 16)[0]
    if flags & 1:
        raise SystemExit("expected a down interface")
    fcntl.ioctl(ip, 0x8914, struct.pack("16sH22x", b"lo", flags | 1))
os.execv("/usr/bin/setpriv", ["setpriv", "--ambient-caps=-all", "--inh-caps=-all",
                             "--bounding-set=-all", "--no-new-privs", *sys.argv[2:]])
