"""Pictures for Instagram: JPEG only, between 4:5 (portrait) and 1.91:1 (landscape) (confirm). Anything else is
refused, or fitted with white borders when asked, never cropped (cropping could cut off text or a logo)."""
import io
from fractions import Fraction

from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from PIL import Image, ImageOps, UnidentifiedImageError

MIN_RATIO = Fraction(4, 5)  # tallest allowed (confirm)
MAX_RATIO = Fraction(191, 100)  # widest allowed (confirm)
LONGEST = 1440  # pixels; Instagram shows at most about this
MAX_UPLOAD = 15 * 1024 * 1024


def prepare(upload, *, fit=False):
    """(prepared JPEG as a ContentFile, width, height) from an uploaded picture."""
    if upload.size > MAX_UPLOAD:
        raise ValidationError(f"{upload.name} is larger than 15 MB.")
    try:
        picture = Image.open(upload)
        picture = ImageOps.exif_transpose(picture)  # phone photos: keep them the right way up
    except (UnidentifiedImageError, OSError):
        raise ValidationError(f"{upload.name} is not a picture Dakdot can read (use JPEG or PNG).")
    picture = _flatten(picture)
    ratio = Fraction(picture.width, picture.height)
    if not MIN_RATIO <= ratio <= MAX_RATIO:
        if not fit:
            shape = "tall" if ratio < MIN_RATIO else "wide"
            raise ValidationError(f"{upload.name} is too {shape} for Instagram (it allows from 4:5 portrait to 1.91:1 "
                                  "landscape). Crop it, or tick “Fit with white borders”.")
        picture = _pad(picture, MIN_RATIO if ratio < MIN_RATIO else MAX_RATIO)
    picture.thumbnail((LONGEST, LONGEST))
    out = io.BytesIO()
    picture.save(out, "JPEG", quality=90, optimize=True)
    name = upload.name.rsplit(".", 1)[0] + ".jpg"
    return ContentFile(out.getvalue(), name=name), picture.width, picture.height


def _flatten(picture):
    """JPEG has no transparency: transparent parts become white."""
    if picture.mode in ("RGBA", "LA", "P"):
        picture = picture.convert("RGBA")
        background = Image.new("RGB", picture.size, "white")
        background.paste(picture, mask=picture.getchannel("A"))
        return background
    return picture.convert("RGB")


def _pad(picture, ratio):
    width, height = picture.size
    if Fraction(width, height) < ratio:  # too tall: widen
        width = int(height * ratio) + 1
    else:  # too wide: heighten
        height = int(width / ratio) + 1
    canvas = Image.new("RGB", (width, height), "white")
    canvas.paste(picture, ((width - picture.width) // 2, (height - picture.height) // 2))
    return canvas
