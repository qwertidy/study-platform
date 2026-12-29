"""Measure lecture search: manage.py evaluate_documents FOLDER [--model NAME]

FOLDER holds PDFs of one course and questions.json, a list of {"question", "file", "pages"}.
Leave file empty for a question that no page answers. Nothing is written to the database.
"""
import json
import os
import time
from pathlib import Path
from django.core.management.base import BaseCommand
from planner.documents import split_page
from planner.embeddings import cosine_distance, embed, embed_model
from planner.pdf_text import read_pages


class Command(BaseCommand):
    help = "Check whether the right lecture page is among the first results"

    def add_arguments(self, parser):
        parser.add_argument("folder", type=Path)
        parser.add_argument("--model", help="embedding model to use instead of EMBED_MODEL")

    def handle(self, *args, folder, model, **options):
        if model:
            os.environ["EMBED_MODEL"] = model
        passages = [(path.name, number, text) for path in sorted(folder.glob("*.pdf")) for number, page in enumerate(read_pages(path), 1) for text in split_page(page)]
        embed(["warm up"])
        started = time.monotonic()
        vectors = embed([text for _, _, text in passages])
        index_seconds = time.monotonic() - started
        questions = json.loads((folder / "questions.json").read_text(encoding="utf-8"))
        hits, seconds, right, unrelated = {1: 0, 3: 0, 5: 0}, [], [], []
        for row in questions:
            started = time.monotonic()
            vector = embed([row["question"]], question=True)[0]
            best = {}
            for (name, page, _), other in zip(passages, vectors):
                best[name, page] = min(cosine_distance(vector, other), best.get((name, page), 2))
            ranked = sorted(best, key=best.get)
            seconds.append(time.monotonic() - started)
            if not row["file"]:
                unrelated.append(best[ranked[0]])
                self.stdout.write(f"no answer, closest {best[ranked[0]]:.3f}: {row['question']}")
                continue
            rank, page = next((place, page) for place, page in enumerate(ranked, 1) if page[0] == row["file"] and page[1] in row["pages"])
            right.append(best[page])
            for top in hits:
                hits[top] += rank <= top
            self.stdout.write(f"rank {rank}, distance {best[page]:.3f}: {row['question']}")
        self.stdout.write(f"model {embed_model()}: {len(passages)} passages indexed in {index_seconds:.1f} s, {sum(seconds) / len(seconds):.2f} s per question")
        for top, count in hits.items():
            self.stdout.write(f"right page in the first {top}: {count}/{len(right)}")
        self.stdout.write(f"farthest right page {max(right):.3f}, closest unrelated page {min(unrelated, default=0):.3f}")
