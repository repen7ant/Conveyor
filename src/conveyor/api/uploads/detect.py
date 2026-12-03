import magic

from conveyor.core.formats import MIME_TO_FORMAT, normalize_format

_ANY_BINARY = "application/octet-stream"


def detect_format(head: bytes) -> str | None:
    return MIME_TO_FORMAT.get(magic.from_buffer(head, mime=True))


def declared_matches(detected: str, filename: str | None, content_type: str | None) -> bool:
    if filename and "." in filename:
        extension = filename.rsplit(".", 1)[1]
        if normalize_format(extension) != detected:
            return False
    media_type = (content_type or "").split(";")[0].strip().lower()
    return media_type in ("", _ANY_BINARY) or MIME_TO_FORMAT.get(media_type) == detected
