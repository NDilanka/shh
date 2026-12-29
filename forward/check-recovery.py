"""Reset the first transport, not the application, inside a private net namespace."""

import asyncio
from pathlib import Path
import socket
import sys
import tempfile


binary = str(Path(sys.argv[1]).resolve())
loopback = "127.0.0.1"
seen = []


async def server(reader, writer):
    try:
        while data := await reader.read(1024):
            seen.append(data)
            writer.write(data[::-1])
            await writer.drain()
    except ConnectionResetError:
        pass
    finally:
        writer.close()


async def exchange(address, payload, via):
    if isinstance(address, Path):
        pair = await asyncio.open_unix_connection(str(address))
    else:
        pair = await asyncio.open_connection(loopback, address)
    reader, writer = pair
    if via:
        writer.write(b"\x05\x01\x00")
        assert await reader.readexactly(2) == b"\x05\x00"
        writer.write(b"\x05\x01\x00\x01\x7f\0\0\x01" + via.to_bytes(2))
        assert (await reader.readexactly(10))[:2] == b"\x05\x00"
    writer.write(payload)
    await writer.drain()
    assert await reader.readexactly(len(payload)) == payload[::-1]
    return pair


async def check(args, unix=None, via=0, deny=False):
    seen.clear()
    mode = "recover-deny" if deny else "recover"
    p = await asyncio.create_subprocess_exec(binary, mode, *args, stdin=asyncio.subprocess.PIPE,
                                            stderr=asyncio.subprocess.PIPE)
    try:
        first = await asyncio.wait_for(p.stderr.readline(), 5)
        assert first.startswith(b"listening "), first
        address = unix or int(first.split()[1])
        reader, writer = await exchange(address, b"before", via)
        p.stdin.write(b"cut")
        await p.stdin.drain()
        try:
            assert not await asyncio.wait_for(reader.read(), 4)
        except ConnectionResetError:
            pass
        writer.close()
        next_line = await asyncio.wait_for(p.stderr.readline(), 7)
        if deny:
            assert not next_line.startswith(b"listening "), next_line
            assert await asyncio.wait_for(p.wait(), 4) == 255
            assert seen == [b"before"]
        else:
            assert first == next_line, (first, next_line)
            reader, writer = await exchange(address, b"fresh", via)
            writer.write_eof()
            assert not await reader.read()
            writer.close()
            assert seen == [b"before", b"fresh"], seen
            p.stdin.close()
            assert await asyncio.wait_for(p.wait(), 6) == 0, await p.stderr.read()
        if unix:
            assert not unix.exists()
        else:
            try:
                await asyncio.open_connection(loopback, address)
            except ConnectionRefusedError:
                pass
            else:
                raise AssertionError("listener left open")
        print(args[0], "Unix" if unix else "TCP", "grant change denied" if deny else "fresh request only", flush=True)
    finally:
        if p.returncode is None:
            p.kill()
            await p.wait()


async def main():
    assert [name for _, name in socket.if_nameindex()] == ["lo"]
    with socket.socket(type=socket.SOCK_DGRAM) as a, socket.socket(type=socket.SOCK_DGRAM) as c:
        for endpoint in (a, c):
            endpoint.bind((loopback, 0))
            endpoint.settimeout(3)
        p = await asyncio.create_subprocess_exec(binary, "recover-deny", "jump",
                                                str(a.getsockname()[1]), str(c.getsockname()[1]),
                                                stdin=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        try:
            ready = await asyncio.wait_for(p.stderr.readline(), 5)
            assert ready.startswith(b"listening "), ready
            a.sendto(b"first", (loopback, int(ready.split()[1])))
            assert c.recv(64) == b"first"
            p.stdin.write(b"cut")
            await p.stdin.drain()
            assert await asyncio.wait_for(p.wait(), 6) == 255
            assert b"listening" not in await p.stderr.read()
            print("jump grant change denied", flush=True)
        finally:
            if p.returncode is None:
                p.kill()
                await p.wait()
    with tempfile.TemporaryDirectory() as home:
        source, target = Path(home) / "source", Path(home) / "target"
        tcp = await asyncio.start_server(server, loopback, 0)
        unix = await asyncio.start_unix_server(server, str(target))
        async with tcp, unix:
            port = tcp.sockets[0].getsockname()[1]
            for flag in ("-L", "-R"):
                await check([flag, f"0:127.0.0.1:{port}"])
                await check([flag, f"{source}:{target}"], unix=source)
                await check([flag, f"0:localhost:{port}"], deny=True)
            await check(["-D", "0", str(port)], via=port)
            await check(["-D", "0", str(port)], via=port, deny=True)


asyncio.run(asyncio.wait_for(main(), 50))
