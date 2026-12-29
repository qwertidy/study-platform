"""Index lecture PDFs, and find the pages that fit a question."""
import logging
import re
from django.db import connection, transaction
from pgvector.django import CosineDistance
from .embeddings import EmbedError, cosine_distance, embed, embed_model
from .models import Document, DocumentChunk
from .pdf_text import PdfError, read_pages

logger = logging.getLogger(__name__)
CHUNK = 450
OVERLAP = 70
RESULTS = 5
# Farther than this counts as "nothing found". Measured per model with evaluate_documents.
MAX_DISTANCE = {"embeddinggemma": 0.71}


def split_page(text):
    """Cut one page into passages of about CHUNK characters at line or sentence ends."""
    pieces = []
    for part in re.split(r"(?<=[。！？；\n])", text):
        pieces += [part[i:i + CHUNK] for i in range(0, len(part), CHUNK)]
    chunks, current = [], ""
    for piece in pieces:
        if current and len(current) + len(piece) > CHUNK:
            chunks.append(current)
            current = current[-OVERLAP:] if len(piece) + OVERLAP <= CHUNK else ""
        current += piece
    return [chunk.strip() for chunk in [*chunks, current] if chunk.strip()]


def index_document(document):
    """Read, split and embed a lecture. The outcome is stored on the document."""
    changes = {"status": "failed", "error": ""}
    chunks = []
    try:
        pages = read_pages(document.file.path)
        changes.update(page_count=len(pages), empty_pages=sum(not page for page in pages))
        parts = [(number, part) for number, page in enumerate(pages, 1) for part in split_page(page)]
        if sum(len(text) for _, text in parts) < 20:
            raise PdfError("這份 PDF 沒有可搜尋的文字，可能是掃描檔。請改用含文字的版本。")
        model = embed_model()
        vectors = embed([text for _, text in parts])
        chunks = [DocumentChunk(document=document, page=page, text=text, embedding=vector, embedding_model=model) for (page, text), vector in zip(parts, vectors)]
        changes["status"] = "ready"
    except (PdfError, EmbedError) as exc:
        changes["error"] = str(exc)
    with transaction.atomic():
        # Lock the row: the student may have pressed retry twice or deleted the lecture meanwhile.
        if not Document.objects.select_for_update().filter(pk=document.pk).exists():
            return False
        if chunks:
            document.chunks.all().delete()
            DocumentChunk.objects.bulk_create(chunks)
        Document.objects.filter(pk=document.pk).update(**changes)
    logger.info("Document %s: %s, %s passages", document.pk, changes["status"], len(chunks))
    return True


def search(user, course, question):
    """Best passage of each page in this course, closest first. Raises EmbedError."""
    chunks = DocumentChunk.objects.filter(document__user=user, document__course=course, document__status="ready", embedding_model=embed_model()).select_related("document")
    if not chunks.exists():
        return []
    vector = embed([question], question=True)[0]
    if connection.vendor == "postgresql":
        ranked = list(chunks.annotate(distance=CosineDistance("embedding", vector)).order_by("distance")[:RESULTS * 4])
    else:
        ranked = list(chunks)
        for chunk in ranked:
            chunk.distance = cosine_distance(chunk.embedding, vector)
        ranked.sort(key=lambda chunk: chunk.distance)
    limit = MAX_DISTANCE.get(embed_model().split(":")[0], 1)
    found, pages = [], set()
    for chunk in ranked:
        if chunk.distance <= limit and (chunk.document_id, chunk.page) not in pages:
            pages.add((chunk.document_id, chunk.page))
            found.append(chunk)
    return found[:RESULTS]
