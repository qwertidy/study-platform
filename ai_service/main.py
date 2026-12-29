"""Local text recognition. Kept apart from the website because PaddleOCR is large and slow to start."""
import hmac
import io
import os
import threading
import time
from contextlib import asynccontextmanager

# Skip the online check when the model files are already on this computer.
if os.path.isdir(os.path.expanduser("~/.paddlex/official_models/PP-OCRv5_server_rec")):
    os.environ.setdefault("PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK", "True")

import cv2
import numpy as np
from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from paddleocr import PaddleOCR
from PIL import Image

MAX_BYTES = 12 * 1024 * 1024
MAX_SIDE = 3000
Image.MAX_IMAGE_PIXELS = 40_000_000
engine = None
lock = threading.Lock()  # PaddleOCR handles one picture at a time


@asynccontextmanager
async def lifespan(app):
    global engine
    engine = PaddleOCR(
        text_detection_model_name="PP-OCRv5_server_det", text_recognition_model_name="PP-OCRv5_server_rec",
        use_doc_orientation_classify=False, use_doc_unwarping=False, use_textline_orientation=False, enable_mkldnn=False,
    )
    yield


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


@app.get("/health")
def health():
    return {"ready": engine is not None}


def table_cells(pixels, boxes):
    """The table cell around each text box as [left, top, right, bottom], or None outside a table."""
    height, width = pixels.shape[:2]
    grey = cv2.cvtColor(pixels, cv2.COLOR_RGB2GRAY)
    if np.median(grey) < 128:  # light lines on a dark page
        grey = 255 - grey
    dark = cv2.adaptiveThreshold(grey, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY_INV, 15, 4)
    # Only strokes much longer than a character are lines of the table.
    across = cv2.morphologyEx(dark, cv2.MORPH_OPEN, np.ones((1, max(30, width // 20)), np.uint8))
    down = cv2.morphologyEx(dark, cv2.MORPH_OPEN, np.ones((max(30, height // 25), 1), np.uint8))
    grid = cv2.dilate(across | down, np.ones((3, 3), np.uint8))
    _, labels, stats, _ = cv2.connectedComponentsWithStats((grid == 0).astype(np.uint8), connectivity=4)
    cells = []
    for left, top, right, bottom in boxes:
        label = labels[min(height - 1, (top + bottom) // 2), min(width - 1, (left + right) // 2)]
        x, y, w, h = (int(value) for value in stats[label][:4])
        cells.append([x, y, x + w, y + h] if label and w < width * 0.7 and h < height * 0.7 else None)
    return cells


def recognise(data):
    try:
        image = Image.open(io.BytesIO(data), formats=["JPEG", "PNG"]).convert("RGB")
    except Exception as exc:
        raise HTTPException(415, "unreadable image") from exc
    image.thumbnail((MAX_SIDE, MAX_SIDE))
    started = time.monotonic()
    with lock:
        page = engine.predict(np.asarray(image)[:, :, ::-1])[0]
    boxes = [[max(0, int(value)) for value in box] for box in page["rec_boxes"]]
    cells = table_cells(np.array(image), boxes)
    lines = [{"text": text, "score": round(float(score), 3), "box": box, "cell": cell} for text, score, box, cell in zip(page["rec_texts"], page["rec_scores"], boxes, cells) if text.strip()]
    return {"lines": lines, "seconds": round(time.monotonic() - started, 2)}


@app.post("/extract")
async def extract(request: Request):
    # Optional: with AI_SERVICE_TOKEN set on both sides, only the website may use this service.
    expected = os.getenv("AI_SERVICE_TOKEN", "")
    if expected and not hmac.compare_digest(request.headers.get("x-service-token", "").encode(), expected.encode()):
        raise HTTPException(403, "wrong token")
    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > MAX_BYTES:
            raise HTTPException(413, "image too large")
    return await run_in_threadpool(recognise, bytes(data))
