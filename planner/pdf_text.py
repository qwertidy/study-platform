"""Read the text of a PDF in a separate process, so a damaged file cannot stop the website."""
import json
import re
import subprocess
import sys
import unicodedata

MAX_PAGES = 200
SECONDS = 60
# Some PDFs store look-alike codes for ordinary Chinese characters and letters, which breaks search.
LOOKALIKES = re.compile("[\u2e80-\u2fdf\uf900-\ufaff\uff10-\uff19\uff21-\uff3a\uff41-\uff5a]")


class PdfError(Exception):
    pass


ERRORS = {
    "password": "這份 PDF 有密碼保護，請先移除密碼再上傳。",
    "pages": f"這份 PDF 超過 {MAX_PAGES} 頁，請分成幾份再上傳。",
    "damaged": "無法讀取這份 PDF，檔案可能已損壞。",
}


def clean(text):
    text = LOOKALIKES.sub(lambda match: unicodedata.normalize("NFKC", match[0]), text.replace("\r", "\n"))
    text = "".join(c for c in text if c == "\n" or (unicodedata.category(c)[0] != "C" and c != "\ufffd"))
    lines = (re.sub(r"\s+", " ", line).strip() for line in text.split("\n"))
    return "\n".join(line for line in lines if line)


def read_pages(path):
    """Return the text of each page, or raise PdfError with a message for the student."""
    try:
        done = subprocess.run([sys.executable, "-m", "planner.pdf_text", str(path)], capture_output=True, timeout=SECONDS)
        result = json.loads(done.stdout)
    except subprocess.TimeoutExpired as exc:
        raise PdfError("讀取這份 PDF 花費太久，請分成幾份再上傳。") from exc
    except ValueError as exc:
        raise PdfError(ERRORS["damaged"]) from exc
    if "error" in result:
        raise PdfError(ERRORS[result["error"]])
    return [clean(page) for page in result["pages"]]


def main(path):
    import pypdfium2 as pdfium
    try:
        pdf = pdfium.PdfDocument(path)
        if len(pdf) > MAX_PAGES:
            return {"error": "pages"}
        return {"pages": [page.get_textpage().get_text_bounded() for page in pdf]}
    except pdfium.PdfiumError as exc:
        return {"error": "password" if "password" in str(exc).lower() else "damaged"}


if __name__ == "__main__":
    print(json.dumps(main(sys.argv[1])))
