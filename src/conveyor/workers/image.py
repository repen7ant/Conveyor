import asyncio
import signal
from pathlib import Path
from typing import Any

import structlog

from conveyor.core.config import Settings
from conveyor.core.formats import TYPES
from conveyor.core.log import configure_logging
from conveyor.workers.runner import BadInputError, ConversionTimeout, run_worker

CODERS = {
    "jpg": "JPEG",
    "png": "PNG",
    "webp": "WEBP",
    "heic": "HEIC",
    "avif": "AVIF",
    "gif": "GIF",
    "bmp": "BMP",
    "tiff": "TIFF",
    "pdf": "PDF",
}
MAGICK = "magick"
STDERR_LIMIT = 500

log = structlog.get_logger()


def build_command(
    src: Path, src_format: str, dst: Path, dst_format: str, width: int | None
) -> list[str]:
    frame = "" if dst_format == "pdf" else "[0]"
    command = [MAGICK, f"{CODERS[src_format]}:{src}{frame}", "-auto-orient", "-strip"]
    if width:
        command += ["-resize", f"{width}x>"]
    if max_pixels := TYPES["image"].max_pixels.get(dst_format):
        command += ["-resize", f"{max_pixels}@>"]
    if dst_format == "jpg":
        command += ["-background", "white", "-alpha", "remove", "-alpha", "off"]
    return [*command, f"{CODERS[dst_format]}:{dst}"]


async def convert_image(
    src: Path,
    src_format: str,
    dst: Path,
    dst_format: str,
    params: dict[str, Any],
    timeout_s: float,
) -> None:
    command = build_command(src, src_format, dst, dst_format, params.get("width"))
    process = await asyncio.create_subprocess_exec(
        *command, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE
    )
    try:
        async with asyncio.timeout(timeout_s):
            _, stderr = await process.communicate()
    except TimeoutError:
        raise ConversionTimeout(f"magick ran longer than {timeout_s} s") from None
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
    returncode = await process.wait()
    if returncode != 0:
        message = stderr.decode(errors="replace")[:STDERR_LIMIT]
        log.warning("convert.failed", returncode=returncode, stderr=message)
        if returncode < 0:
            raise RuntimeError(f"magick was killed by signal {-returncode}")
        raise BadInputError(message)


async def _main() -> None:
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(signum, stop.set)
    await run_worker(TYPES["image"], convert_image, Settings(), stop)


def main() -> None:
    configure_logging("worker-image")
    asyncio.run(_main())


if __name__ == "__main__":
    main()
