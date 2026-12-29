"""Check and clean uploaded pictures before anything else touches them."""
import hashlib
import io
import warnings
from django import forms
from PIL import Image, ImageOps

MAX_BYTES = 10 * 1024 * 1024
MAX_PIXELS = 40_000_000
MAX_SIDE = 3000


def clean_image(upload):
    """Return a JPEG copy without metadata such as location, or raise a form error."""
    if upload.size > MAX_BYTES:
        raise forms.ValidationError("圖片超過 10 MB，請縮小後再上傳")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", Image.DecompressionBombWarning)
            image = Image.open(upload, formats=["JPEG", "PNG", "WEBP"])
        if image.width * image.height > MAX_PIXELS:
            raise forms.ValidationError("圖片的長寬太大，請縮小後再上傳")
        image = ImageOps.exif_transpose(image).convert("RGBA")
    except forms.ValidationError:
        raise
    except Exception as exc:  # Pillow raises many types for damaged files
        raise forms.ValidationError("無法讀取這個檔案，請上傳 JPG、PNG 或 WebP 圖片") from exc
    page = Image.new("RGB", image.size, "white")
    page.paste(image, mask=image.getchannel("A"))
    page.thumbnail((MAX_SIDE, MAX_SIDE))
    output = io.BytesIO()
    page.save(output, "JPEG", quality=92)
    return output.getvalue()


MAX_PDF_BYTES = 30 * 1024 * 1024


def check_pdf(upload):
    """Return the SHA-256 of an uploaded PDF, or raise a form error."""
    if upload.size > MAX_PDF_BYTES:
        raise forms.ValidationError("檔案超過 30 MB，請分成幾份再上傳")
    digest = hashlib.sha256()
    for number, part in enumerate(upload.chunks()):
        if number == 0 and b"%PDF-" not in part[:1024]:
            raise forms.ValidationError("這不是 PDF 檔。簡報請先另存為 PDF")
        digest.update(part)
    upload.seek(0)
    return digest.hexdigest()
