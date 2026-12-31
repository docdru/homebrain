"""The text of a PDF, read in a process of its own.

A PDF comes from outside and can be built to take endless time or memory. The process gets nothing
but the file, has a memory limit, and is stopped when its time is up.
"""

import asyncio
import io
import json
import resource
import sys

from pypdf import PdfReader

SECONDS = 30
MAX_MEMORY = 1024 * 1024 * 1024
_slots = asyncio.Semaphore(2)


class PdfTooSlow(Exception):
    pass


async def read(data: bytes, max_chars: int) -> str | None:
    """Slightly more than `max_chars` if there is more. None: it can't be read."""
    async with _slots:
        # -I: nothing from the environment or the current folder changes what runs.
        child = await asyncio.create_subprocess_exec(
            sys.executable, "-I", "-m", "gateway.pdftext", str(max_chars), env={}, cwd="/",
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL)
        try:
            out, _ = await asyncio.wait_for(child.communicate(data), SECONDS)
        except TimeoutError as exc:
            raise PdfTooSlow from exc
        finally:
            if child.returncode is None:
                child.kill()
                await child.wait()
    return json.loads(out) if child.returncode == 0 else None


def extract(data: bytes, max_chars: int) -> str:
    parts: list[str] = []
    for page in PdfReader(io.BytesIO(data)).pages:
        parts.append(page.extract_text() or "")
        if sum(map(len, parts)) > max_chars:
            break
    return "\n".join(parts)[:max_chars + 1]


def main() -> None:
    try:
        resource.setrlimit(resource.RLIMIT_AS, (MAX_MEMORY, MAX_MEMORY))
    except (ValueError, OSError):  # macOS has no such limit; the containers run Linux
        pass
    text = extract(sys.stdin.buffer.read(), int(sys.argv[1]))
    sys.stdout.write(json.dumps(text))


if __name__ == "__main__":
    main()
