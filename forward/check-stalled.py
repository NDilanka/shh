"""Measure full-slot backpressure in one disposable client+host process."""
import asyncio
import os
from pathlib import Path
import socket
import sys
import tempfile


async def run():
    assert socket.if_nameindex() == [(1, "lo")]
    payload = bytes(range(256)) * 3072
    waiting = asyncio.Event()
    ready = asyncio.Event()
    opened = 0
    completed = 0

    async def stalled(reader, writer):
        nonlocal opened, completed
        opened += 1
        if opened == 256:
            ready.set()
        await waiting.wait()
        if await reader.read() == payload:
            writer.write(b"ok")
            completed += 1
        writer.close()

    with tempfile.TemporaryDirectory() as home:
        target = Path(home) / "target"
        server = await asyncio.start_unix_server(stalled, str(target), backlog=512, limit=4096)
        async with server:
            p = await asyncio.create_subprocess_exec(sys.argv[1], "-L", f"0:{target}",
                                                    stdin=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            try:
                line = await p.stderr.readline()
                assert line.startswith(b"listening "), line
                port = int(line.split()[1])
                proc = Path("/proc") / str(p.pid)
                def cpu():
                    t = (proc / "stat").read_text().split()
                    return (int(t[13]) + int(t[14])) / os.sysconf("SC_CLK_TCK")
                def memory():
                    return {k: int(v.split()[0]) for k, v in
                            (line.split(":", 1) for line in (proc / "status").read_text().splitlines())
                            if k in ("VmRSS", "VmHWM")}

                async def send():
                    reader, writer = await asyncio.open_connection("127.0.0.1", port)
                    writer.write(payload)
                    writer.write_eof()
                    await writer.drain()
                    assert await reader.read() == b"ok"
                    writer.close()

                print("Idle KiB", memory(), flush=True)
                work = asyncio.gather(*(send() for _ in range(256)))
                await ready.wait()
                await asyncio.sleep(2)
                assert not completed and not work.done()
                before = cpu()
                await asyncio.sleep(2)
                print("256 stalled KiB", memory(), "CPU seconds during final 2s", cpu() - before, flush=True)
                waiting.set()
                await work
                assert completed == 256
                print("All payloads matched; drained KiB", memory(), flush=True)
                p.stdin.close()
                assert await p.wait() == 0
            finally:
                if p.returncode is None:
                    p.kill()
                    await p.wait()


asyncio.run(asyncio.wait_for(run(), 70))
