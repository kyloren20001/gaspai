#app/ocr_main.py
from __future__ import annotations
import sys
from pathlib import Path
_current = Path(__file__).resolve()
project_root = None
for ancestor in _current.parents:
    if (ancestor / "app").is_dir():
        project_root = ancestor
        break
if project_root is None:
    project_root = Path(__file__).resolve().parents[2]
project_root_str = str(project_root)
if project_root_str not in sys.path:
    sys.path.insert(0, project_root_str)
import argparse
import time
import logging

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app import config as app_config
from app.modules import ocr as ocr_module
from app.modules import ocr_title
from app.models import DocumentMeta  # модель метаданных
from app.base import get_engine
from app.config import Config
from app.modules import ocr_terms
from app.modules import ocr_register


logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO, format='[%(levelname)s] %(message)s')

def json_dir_has_json(json_dir: Path) -> bool:
    """Проверяет, что каталог существует и содержит хотя бы один .json файл."""
    return json_dir.exists() and any(json_dir.glob("*.json"))


def choose_best_meta(metas: list[DocumentMeta]) -> DocumentMeta:
    """Выбирает самую свежую запись по created_at (fallback — первый)."""
    metas_with_date = [m for m in metas if getattr(m, "created_at", None) is not None]
    if metas_with_date:
        return max(metas_with_date, key=lambda m: m.created_at)
    return metas[0]


def find_existing_metadata(db_url: str, stem: str) -> list[DocumentMeta]:
    """
    Ищет записи в таблице document_meta, где json_dir содержит stem.
    Возвращает список найденных записей (может быть пустым).
    """
    engine = get_engine(db_url)
    with Session(engine) as session:
        # простой LIKE-поиск: json_dir LIKE '%<stem>%'
        pattern = f"%{stem}%"
        stmt = select(DocumentMeta).where(DocumentMeta.json_dir.like(pattern))
        rows = session.execute(stmt).scalars().all()
        return rows


def main():
    parser = argparse.ArgumentParser(description="Run OCR then ocr_title registration pipeline.")
    parser.add_argument("input", help="PDF file (or image file or directory with images)")
    parser.add_argument("--out", "-o", help="Output directory for per-page JSONs (default: ./ocr_output/<name>_ts)")
    parser.add_argument("--lang", default="rus+eng", help="Tesseract language (default: rus+eng)")
    parser.add_argument("--dpi", type=int, default=300, help="DPI for PDF -> image conversion (default: 300)")
    parser.add_argument("--poppler", default=Path('C:/Users/User/Documents/my projects/poppler/Library/bin'), help="Poppler bin path (optional, Windows)")
    parser.add_argument("--tesseract", default=Path("C:/Program Files/Tesseract-OCR/tesseract.exe"), help="Tesseract exe path (optional, Windows)")
    parser.add_argument("--prefer_title", default=None, help="(optional) prefer this title instead of auto-detected")
    args = parser.parse_args()


    input_path = Path(args.input)
    if not input_path.exists():
        print(f"ERROR: input path not found: {input_path}", file=sys.stderr)
        sys.exit(1)

    stem = input_path.stem if input_path.is_file() else input_path.name
    db_url = Config.DATABASE_URL

    # 1) Попытка найти существующую запись в metadata DB
    try:
        metas = find_existing_metadata(db_url, stem)
    except Exception as e:
        logger.warning("Не удалось проверить БД метаданных: %s — продолжим обработку как нового документа.", e)
        metas = []

    use_existing = False
    existing_json_dir = None

    if metas:
        best = choose_best_meta(metas)
        logger.info("Найдена запись в metadata DB: id=%s title=%s json_dir=%s created_at=%s", getattr(best, "id", None), getattr(best, "title", None), getattr(best, "json_dir", None), getattr(best, "created_at", None))
        candidate = Path(best.json_dir)
        if json_dir_has_json(candidate):
            use_existing = True
            existing_json_dir = candidate
            logger.info("Будем использовать существующие JSON-страницы в: %s (OCR не будет выполняться).", candidate)
        else:
            logger.warning("json_dir из БД найден, но JSON-файлы отсутствуют на диске: %s. Выполню OCR заново.", candidate)
            use_existing = False

    # 2) Если не используем существующие JSON'ы — выполнить OCR и сохранить в новый каталог
    if not use_existing:
        if args.out:
            out_dir = Path(args.out)
        else:
            ts = int(time.time())
            out_dir = Path("ocr_output") / f"{stem}_{ts}"
        out_dir.mkdir(parents=True, exist_ok=True)

        try:
            saved = ocr_module.ocr_document(
                input_path,
                out_dir,
                lang=args.lang,
                dpi=args.dpi,
                poppler_path=args.poppler,
                tesseract_path=args.tesseract,
            )
            logger.info("[OK] OCR produced %d JSON files in: %s", len(saved), out_dir)
            json_dir_to_process = out_dir
        except Exception as e:
            logger.exception("[ERROR] OCR failed: %s", e)
            sys.exit(2)
    else:
        json_dir_to_process = existing_json_dir

    # 3) Register pages/doc in DB (rename files) BEFORE title extraction
    try:
        title_hint = args.prefer_title or stem
        logger.info("Registering document and pages in DB (ocr_register)...")
        loader_doc = ocr_register.process_document(title=title_hint, json_dir=str(json_dir_to_process), context_text=None)
        if loader_doc is None:
            logger.warning("[WARN] ocr_register returned None (registration may have failed).")
        else:
            logger.info("[INFO] Document registered by loader. id=%s", getattr(loader_doc, "id", None))
    except Exception as e:
        logger.exception("[ERROR] ocr_register failed: %s", e)
        loader_doc = None

    try:
        res = ocr_title.process_document(str(json_dir_to_process), prefer_title=args.prefer_title)
        logger.info("[INFO] ocr_title result: %s", res)
        if not res.get("registered"):
            logger.warning("[WARN] Document was not registered (see logs).")
    except Exception as e:
        logger.exception("[ERROR] ocr_title processing failed: %s", e)
        sys.exit(4)
    logger.info("[INFO] DOC registered.")
    
    #4: - ocr terms command 
    try:
        res = ocr_terms.process_pages_in_dir(
            db_url=Config.DATABASE_URL,
            document_id=res.get("uuid"),
            pages_dir=str(json_dir_to_process),
            ollama_model=Config.LL_MODEL,
        )
        logger.info("[INFO] ocr_terms result: %s", res)

        if not res or not getattr(res, "get", None) or not res.get("registered"):
            logger.warning("[WARN] Document was not processed to terms (see logs).")
    except Exception as e:
        logger.exception("[ERROR] ocr_terms processing failed: %s", e)
        sys.exit(5)


    logger.info("[DONE] Pipeline finished.")
    sys.exit(0)


if __name__ == "__main__":
    main()