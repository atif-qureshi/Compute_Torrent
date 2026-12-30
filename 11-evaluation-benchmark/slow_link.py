"""Emulated network delay and bandwidth between processes on one computer.

Every provider is reached through a small TCP proxy that finds out which
process is calling and holds each byte back for that pair's one-way delay. All
of Petals' own networking stays real; only distance is emulated.
"""
import asyncio
import os
import threading
from pathlib import Path


def session_of_port(port):
    """Process session that owns the local TCP connection from this port."""
    wanted = f"0100007F:{port:04X}"
    inode = next((line.split()[9] for line in Path("/proc/net/tcp").read_text().splitlines()[1:]
                  if line.split()[1] == wanted), None)
    for folder in Path("/proc").glob("[0-9]*/fd") if inode else ():
        try:
            for link in folder.iterdir():
                if os.readlink(link) == f"socket:[{inode}]":
                    return os.getsid(int(folder.parent.name))
        except OSError:
            continue
    return None


class SlowLinks:
    """`delay(a, b)` gives the one-way seconds between two names ("client" included)."""

    def __init__(self, delay, megabits=None):
        self.delay, self.rate = delay, megabits * 125_000 if megabits else None
        self.names = {}  # process session -> provider name
        self.seen, self.bytes = set(), {}
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, daemon=True).start()

    def expose(self, name, target_port):
        """A public port that leads to this provider's real one."""
        async def serve():
            async def accept(reader, writer):
                source = writer.get_extra_info("peername")[1]
                session = await self.loop.run_in_executor(None, session_of_port, source)
                caller = self.names.get(session, "client")
                try:
                    onward_reader, onward_writer = await asyncio.open_connection("127.0.0.1", target_port)
                except OSError:
                    writer.close()
                    return
                self.seen.add((caller, name))
                await asyncio.gather(self._pump(reader, onward_writer, caller, name),
                                     self._pump(onward_reader, writer, name, caller))
            return await asyncio.start_server(accept, "127.0.0.1", 0)
        server = asyncio.run_coroutine_threadsafe(serve(), self.loop).result(10)
        return server.sockets[0].getsockname()[1]

    async def _pump(self, reader, writer, source, target):
        waiting, free_at = asyncio.Queue(), 0.0

        async def deliver():
            while True:
                due, data = await waiting.get()
                await asyncio.sleep(max(0, due - self.loop.time()))
                if not data:
                    break
                writer.write(data)
                await writer.drain()
        task = asyncio.ensure_future(deliver())
        try:
            while True:
                data = await reader.read(65536)
                now = self.loop.time()
                free_at = max(free_at, now) + (len(data) / self.rate if self.rate else 0)
                self.bytes[source, target] = self.bytes.get((source, target), 0) + len(data)
                waiting.put_nowait((free_at + self.delay(source, target), data))
                if not data:
                    break
                if free_at - now > .25:  # A full pipe pushes back on its sender.
                    await asyncio.sleep(free_at - now - .25)
            await task
        except OSError:
            task.cancel()
        finally:
            writer.close()
