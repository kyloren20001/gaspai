# ocr_document_loader.py
"""
Модуль для регистрации OCR-обработанных документов и их страниц в базе данных PostgreSQL.
Использует SQLAlchemy ORM, логгирование и конфигурацию из app/config.py.
"""

import os
import json
import hashlib
import logging
import shutil
from datetime import datetime

from sqlalchemy import create_engine, Column, String, Text, Integer, Numeric, ForeignKey, JSON, DateTime, BigInteger
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import sessionmaker, declarative_base, relationship
import uuid

# --- гарантируем, что корень проекта (где находится папка "app") в sys.path ---
import sys
from pathlib import Path

# Ищем директорию, содержащую папку "app", идя вверх от текущего файла
_current = Path(__file__).resolve()
project_root = None
for ancestor in _current.parents:
    if (ancestor / "app").is_dir():
        project_root = ancestor
        break

# Фоллбэк: два уровня вверх (т.е. project_root/app/modules/this_file.py)
if project_root is None:
    project_root = Path(__file__).resolve().parents[2]

project_root_str = str(project_root)
if project_root_str not in sys.path:
    sys.path.insert(0, project_root_str)
# -------------------------------------------------------------

from app.base import get_engine, make_session
from app.models import Document, Page, File

from app.config import Config

# ----------------- ЛОГГИРОВАНИЕ -----------------
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s"
)

logger = logging.getLogger(__name__)

# ----------------- SQLALCHEMY НАСТРОЙКИ -----------------
# затем внутри функций:
engine = get_engine(Config.DATABASE_URL)
SessionLocal = make_session(Config.DATABASE_URL)
session = SessionLocal()


# ----------------- ОСНОВНЫЕ ФУНКЦИИ -----------------

def calculate_checksum(file_paths: list[str]) -> str:
    """
    Вычисляет общий SHA256-хэш для всех страниц документа.
    Используется для идентификации документа и предотвращения дубликатов.
    """
    sha = hashlib.sha256()
    for path in sorted(file_paths):
        with open(path, "rb") as f:
            sha.update(f.read())
    return sha.hexdigest()


def register_document(session, title: str, json_paths: list[str], context_text: str = None) -> Document:
    """
    Регистрирует документ в БД. Проверяет по checksum, существует ли он уже.
    Если нет — создаёт новый документ и добавляет страницы и записи в таблицу files.
    ВАЖНО: файлы OCR будут в БД зарегистрированы под именами <docuid>-<seguid>.json,
    где seguid берётся из поля page_number каждой JSON-страницы.

    context_text — (опционально) содержание документа в виде строки в формате Markdown.
    """
    checksum = calculate_checksum(json_paths)
    existing = session.query(Document).filter_by(checksum=checksum).first()
    if existing:
        logger.info(f"Документ '{title}' уже зарегистрирован (checksum={checksum})")
        return existing

    logger.info(f"Создаётся новый документ '{title}'")

    # Загружаем страницы (и сохраняем соответствие исходного пути -> данные)
    pages_data = []
    orig_paths = []
    for path in sorted(json_paths):
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
            pages_data.append(data)
            orig_paths.append(path)

    # Создаём документ с явным id, чтобы использовать doc_id при формировании имён файлов
    doc_id = uuid.uuid4()
    doc = Document(
        id=doc_id,
        title=title,
        storage_path=os.path.dirname(json_paths[0]),
        checksum=checksum,
        pages_count=len(pages_data),
        content_text=context_text,
        raw_metadata={"source_files_original": json_paths}
    )

    # Добавляем страницы и одновременно регистрируем файлы под именами <docuid>-<seguid>.json
    files_registered = []
    for idx, page in enumerate(pages_data):
        page_number = page.get("page_number") or (idx + 1)
        p = Page(
            document_id=doc_id,
            page_number=page_number,
            text=page.get("text"),
            ocr_confidence=page.get("avg_confidence")
        )
        doc.pages.append(p)
        

        # формируем имя файла в формате <docuid>-<seguid>.json
        seguid = page_number
        new_filename = f"{doc_id}-{seguid}.json"
        storage_dir = doc.storage_path or os.path.dirname(orig_paths[idx])
        os.makedirs(storage_dir, exist_ok=True)
        new_path = os.path.join(storage_dir, new_filename)


        # перемещаем оригинальный JSON в новое имя (удаляем оригинал)
        try:
            shutil.move(orig_paths[idx], new_path)
            size = os.path.getsize(new_path)
            logger.info(f"Перемещён файл {orig_paths[idx]} -> {new_path}")
        except Exception as e:
            logger.exception(f"Не удалось переместить {orig_paths[idx]} в {new_path}: {e}")
            size = None

        # создаём запись в таблице files
        file_record = File(
            document_id=doc_id,
            kind="ocr_json",
            page_number=page_number,
            filename=new_filename,
            storage_path=new_path,
            mime_type="application/json",
            size_bytes=size
        )
        files_registered.append(file_record)

    # сохраняем документ, страницы и файлы в базе
    session.add(doc)
    for f in files_registered:
        session.add(f)

    session.commit()
    logger.info(f"Документ '{title}' зарегистрирован. ID: {doc.id}")
    return doc


def process_document(title: str, json_dir: str, context_text: str = None):
    """
    Основная функция для регистрации OCR-документа.
    title — название документа (например, имя PDF)
    json_dir — путь к каталогу, содержащему JSON-файлы страниц OCR
    context_text — (опционально) содержание документа в виде строки в формате Markdown.
    """
    logger.info(f"Начата обработка документа '{title}' из каталога '{json_dir}'")

    # Находим все JSON-файлы
    json_files = [
        os.path.join(json_dir, f)
        for f in os.listdir(json_dir)
        if f.lower().endswith(".json")
    ]

    if not json_files:
        logger.error("Не найдено JSON-файлов для обработки.")
        return

    session = SessionLocal()
    try:
        doc = register_document(session, title, json_files, context_text=context_text)
    except Exception as e:
        session.rollback()
        logger.exception(f"Ошибка при регистрации документа: {e}")
    finally:
        session.close()

    logger.info(f"Обработка документа '{title}' завершена.")
    return doc

# ----------------- ЗАПУСК МОДУЛЯ -----------------
if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Регистрация OCR-документа в базе данных.")
    parser.add_argument("--title", required=True, help="Название документа")
    parser.add_argument("--json_dir", required=True, help="Путь к каталогу с JSON-страницами")
    parser.add_argument("--context_text", required=False, help="Содержание документа в формате Markdown (строка)")
    args = parser.parse_args()

    process_document(args.title, args.json_dir, args.context_text)
