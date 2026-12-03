import io

from PIL import ExifTags, Image


def make_image(fmt: str, width: int = 64, height: int = 48) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), "teal").save(buffer, fmt)
    return buffer.getvalue()


def make_jpeg(width: int, height: int, exif_gps: bool = False) -> bytes:
    if not exif_gps:
        return make_image("JPEG", width, height)
    exif = Image.Exif()
    exif[ExifTags.IFD.GPSInfo] = {
        ExifTags.GPS.GPSLatitudeRef: "N",
        ExifTags.GPS.GPSLatitude: (55.0, 45.0, 0.0),
    }
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), "teal").save(buffer, "JPEG", exif=exif)
    return buffer.getvalue()


def make_png(width: int, height: int) -> bytes:
    return make_image("PNG", width, height)
