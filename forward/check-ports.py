"""Use only in an isolated loopback namespace, with a disposable exec-local binary."""

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
import socket
import sys
import tempfile


binary = str(Path(sys.argv[1]).resolve())
loopback = "127.0.0.1"


@asynccontextmanager
async def forward(*args):
    p = await asyncio.create_subprocess_exec(binary, *args, stdin=asyncio.subprocess.PIPE,
                                            stderr=asyncio.subprocess.PIPE)
    try:
        ready = await asyncio.wait_for(p.stderr.readline(), 4)
        assert ready.startswith(b"listening "), ready
        yield int(ready.split()[1])
        p.stdin.close()
        await asyncio.wait_for(p.wait(), 4)
        assert p.returncode == 0, await p.stderr.read()
    finally:
        if p.returncode is None:
            p.kill()
            await p.wait()


async def server(reader, writer):
    data = await reader.read()
    writer.write(data[::-1])
    await writer.drain()
    writer.close()


async def socks(reader, writer, port, ok):
    writer.write(b"\x05\x01\x00")
    assert await reader.readexactly(2) == b"\x05\x00"
    writer.write(b"\x05\x01\x00\x01\x7f\0\0\x01" + port.to_bytes(2))
    reply = await reader.readexactly(10)
    assert reply[0] == 5 and (reply[1] == 0) == ok, reply


async def connect(address):
    if isinstance(address, Path):
        return await asyncio.open_unix_connection(str(address))
    return await asyncio.open_connection(loopback, address)


async def transfer(address, index, via=0):
    reader, writer = await connect(address)
    try:
        if via:
            await socks(reader, writer, via, True)
        data = bytes([index]) + bytes(range(256)) * (4096 if index == 0 else 300)
        writer.write(data)
        writer.write_eof()
        await writer.drain()
        if index == 0:
            await asyncio.sleep(.2)
        reply = await reader.read()
        assert reply == data[::-1], (index, len(reply))
    finally:
        writer.close()


async def main():
    assert [name for _, name in socket.if_nameindex()] == ["lo"], "use a private namespace"
    tcp = await asyncio.start_server(server, loopback, 0, backlog=512)
    port = tcp.sockets[0].getsockname()[1]
    with tempfile.TemporaryDirectory() as home:
        root = Path(home)
        source, target = root / "listen", root / "target"
        unix = await asyncio.start_unix_server(server, str(target))
        async with tcp, unix:
            for kind in ("-L", "-R"):
                async with forward(kind, f"0:127.0.0.1:{port}") as listening:
                    await asyncio.gather(*(transfer(listening, i) for i in range(200)))
                    await transfer(listening, 201)
                try:
                    await connect(listening)
                except ConnectionRefusedError:
                    pass
                else:
                    raise AssertionError("listener survived shutdown")
                async with forward(kind, f"{source}:{target}"):
                    await transfer(source, 1)
                assert not source.exists()
                print(kind, "200 concurrent, reuse, half-close, slow reader, Unix and cleanup passed", flush=True)
            async with forward("-D", "0", str(port)) as listening:
                await transfer(listening, 0, port)
                reader, writer = await connect(listening)
                await socks(reader, writer, listening, False)
                writer.close()
                await transfer(listening, 2, port)
            print("SOCKS allow, deny and reuse passed", flush=True)
        async with forward("-L", f"0:localhost:{port}") as listening:
            reader, writer = await connect(listening)
            try:
                await reader.read()
            except ConnectionResetError:
                pass
            else:
                raise AssertionError("a refused target must reset, not report a clean EOF")
            writer.close()
        print("refused target reset the client", flush=True)
    with socket.socket(type=socket.SOCK_DGRAM) as a, socket.socket(type=socket.SOCK_DGRAM) as c:
        for endpoint in (a, c):
            endpoint.bind((loopback, 0))
            endpoint.settimeout(2)
        async with forward("jump", str(a.getsockname()[1]), str(c.getsockname()[1])) as relay:
            for n in (1200, 1532, 16384, 37):
                body = bytes(i % 256 for i in range(n))
                a.sendto(body, (loopback, relay))
                received, peer = c.recvfrom(65535)
                assert received == body
                c.sendto(body[::-1], peer)
                assert a.recv(65535) == body[::-1]
    print("jump relay preserved UDP packet boundaries (no inner QUIC in this test)")


asyncio.run(asyncio.wait_for(main(), 30))
