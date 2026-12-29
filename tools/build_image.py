"""Build the all-in-one image and, with --save, write it to one file that starts on another computer,
next to the files that start and stop it.

    python tools/build_image.py --save C:/somewhere
    python tools/build_image.py --push ghcr.io/account/study-platform-all:latest

The language model and the recognition models are taken from this computer. The part of Gemma that looks at
pictures (about 1 GB) is left out: the website only gives it text, pictures are read by PaddleOCR.
"""
import argparse
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
IMAGE = "study-platform-all:latest"
MODEL_LINE = "COPY --from=gemma --chown=app . /models\n"
PART = 400_000_000  # GitHub gives each layer ten minutes, so the model is sent in parts that a slow connection can manage
MODEL = "gemma4:e2b"
OCR = ("PP-OCRv5_server_det", "PP-OCRv5_server_rec")
UNUSED = {"application/vnd.ollama.image.projector", "application/vnd.ollama.manifest.list.v2+json", "application/vnd.docker.distribution.manifest.v2+json"}


def share(source, target):
    """A second name for a large file; a copy where that is not possible."""
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.link(source, target)
    except OSError:
        shutil.copy2(source, target)


def gather_gemma(target):
    store = Path(os.getenv("OLLAMA_MODELS") or Path.home() / ".ollama" / "models")
    name, tag = MODEL.split(":")
    place = Path("manifests/registry.ollama.ai/library") / name / tag
    if not (store / place).exists():
        raise SystemExit(f"找不到模型，請先執行 ollama pull {MODEL}")
    manifest = json.loads((store / place).read_text(encoding="utf-8"))
    manifest["layers"] = [layer for layer in manifest["layers"] if layer["mediaType"] not in UNUSED]
    for layer in [manifest["config"], *manifest["layers"]]:
        blob = Path("blobs") / layer["digest"].replace(":", "-")
        share(store / blob, target / blob)
    (target / place).parent.mkdir(parents=True)
    (target / place).write_text(json.dumps(manifest), encoding="utf-8")


def split_gemma(gemma):
    """Move large files into numbered parts, one layer each. docker/start.sh joins them. Returns the Dockerfile to use."""
    rest = gemma / "rest"
    rest.mkdir()
    for name in ("blobs", "manifests"):
        (gemma / name).rename(rest / name)
    lines = ["COPY --from=gemma --chown=app rest /models\n"]
    for blob in [file for file in (rest / "blobs").iterdir() if file.stat().st_size > PART]:
        with blob.open("rb") as source:
            number = 0
            while data := source.read(PART):
                part = gemma / f"part{number:02}" / blob.name / f"{number:02}"
                part.parent.mkdir(parents=True)
                part.write_bytes(data)
                lines.append(f"COPY --from=gemma --chown=app part{number:02} /model-parts\n")
                number += 1
        blob.unlink()  # only the second name made by share()
    dockerfile = (ROOT / "docker" / "all.Dockerfile").read_text(encoding="utf-8")
    if MODEL_LINE not in dockerfile:
        raise SystemExit("docker/all.Dockerfile 裡找不到複製模型的那一行")
    return dockerfile.replace(MODEL_LINE, "".join(lines))


def gather_ocr(target):
    for name in OCR:
        source = Path.home() / ".paddlex" / "official_models" / name
        if not source.is_dir():
            raise SystemExit(f"找不到圖片辨識模型 {name}，請先啟動一次圖片辨識")
        for file in source.rglob("*"):
            if file.is_file() and ".cache" not in file.parts:
                share(file, target / name / file.relative_to(source))


def ollama_image():
    """The Ollama image that is already on this computer, so that Docker does not download 3 GB again."""
    found = subprocess.run(["docker", "image", "inspect", "ollama/ollama:latest", "--format", "{{index .RepoDigests 0}}"], capture_output=True, text=True)
    return found.stdout.strip() or "ollama/ollama:latest"


def save(folder):
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "study-platform-all.tar"  # the layers inside are compressed already
    subprocess.run(["docker", "save", "-o", str(path), IMAGE], check=True)
    for file in (ROOT / "docker" / "package").iterdir():
        shutil.copy2(file, folder / file.name)
    print(f"{path}：{path.stat().st_size / 1e9:.1f} GB")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--save", type=Path, metavar="資料夾")
    parser.add_argument("--push", metavar="名稱", help="上傳到映像檔倉庫，需要先 docker login")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="study-image-", dir=Path.home()) as work:
        gemma, ocr = Path(work, "gemma"), Path(work, "ocr")
        gather_gemma(gemma)
        gather_ocr(ocr)
        image = args.push or IMAGE
        dockerfile = split_gemma(gemma) if args.push else (ROOT / "docker" / "all.Dockerfile").read_text(encoding="utf-8")
        subprocess.run(["docker", "buildx", "build", "-f", "-", "--provenance=false",
                        "--output", f"type=image,name={image},compression=zstd,compression-level=19,force-compression=true,unpack=true",
                        "--build-arg", f"OLLAMA_IMAGE={ollama_image()}", "--build-context", f"gemma={gemma}", "--build-context", f"ocr={ocr}", "."], cwd=ROOT, check=True, input=dockerfile.encode())
    if args.push:
        subprocess.run(["docker", "push", args.push], check=True)
    if args.save:
        save(args.save)


if __name__ == "__main__":
    main()
