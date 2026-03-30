#!/usr/bin/env python3
# coding: utf-8

import argparse
import json
import logging
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import List, Optional, Tuple

from sqlalchemy import Column, DateTime, Integer, String, create_engine, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, declarative_base

import uuid
from app.config import Config
# -----------------------
# Конфигурация логирования
# -----------------------
LOG_LEVEL = os.getenv("OCR_LOG_LEVEL", "INFO")
logging.basicConfig(
    level=LOG_LEVEL,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
)
logger = logging.getLogger("ocr_processor")

# -----------------------
# Конфигурация Ollama и БД
# -----------------------
OLLAMA_CMD = os.getenv("OLLAMA_CMD", "ollama")  # команда, например "ollama"
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", Config.LL_MODEL)  # модель по-умолчанию
METADATA_DB = Config.DATABASE_URL

# -----------------------
# SQLAlchemy модель
# -----------------------

from app.base import Base
from app.models import Document
import hashlib
from pathlib import Path

def norm_storage_path(path: str) -> str:
    return os.path.normpath(os.path.abspath(str(path)))

def compute_dir_checksum(json_dir: str) -> Optional[str]:
    p = Path(json_dir)
    files = sorted([str(x) for x in p.glob("*.json")])
    if not files:
        return None
    sha = hashlib.sha256()
    for fp in files:
        with open(fp, "rb") as fh:
            sha.update(fh.read())
    return sha.hexdigest()



# -----------------------
# Функции работы с БД
# -----------------------
def init_db(db_url: str = METADATA_DB) -> None:
    """
    Инициализирует базу данных (создаёт таблицы при необходимости).
    """
    engine = create_engine(db_url, echo=False, future=True)
    Base.metadata.create_all(engine)
    logger.debug("Database initialized at %s", db_url)


def get_db_session(db_url: str = METADATA_DB) -> Session:
    """
    Возвращает SQLAlchemy Session (контекстный менеджер можно использовать вручную).
    """
    engine = create_engine(db_url, echo=False, future=True)
    return Session(engine)


# -----------------------
# Функции работы с БД
# -----------------------
def save_metadata(title: str, json_dir: str, content_snippet: Optional[str]) -> Optional[str]:
    """
    Сохраняет/обновляет запись в таблице documents.
    Если запись уже есть (по checksum или storage_path) — обновляет title/content_text/checksum.
    Возвращает id (UUID) как строку или None при ошибке.
    """
    try:
        storage_path = norm_storage_path(json_dir)
        checksum = compute_dir_checksum(json_dir)

        with get_db_session() as session:
            # 1) Поиск по checksum (если есть)
            if checksum:
                existing_by_checksum = session.query(Document).filter_by(checksum=checksum).first()
                if existing_by_checksum:
                    logger.info("Найдена запись documents по checksum=%s (id=%s). Обновляем при необходимости.", checksum, existing_by_checksum.id)
                    updated = False
                    if title and existing_by_checksum.title != title:
                        existing_by_checksum.title = title
                        updated = True
                    if content_snippet and existing_by_checksum.content_text != content_snippet:
                        existing_by_checksum.content_text = content_snippet
                        updated = True
                    # storage_path можно обновить, если пустой
                    if storage_path and not existing_by_checksum.storage_path:
                        existing_by_checksum.storage_path = storage_path
                        updated = True
                    if updated:
                        session.add(existing_by_checksum)
                        session.commit()
                        logger.info("Обновлена запись documents(id=%s).", existing_by_checksum.id)
                    return str(existing_by_checksum.id)

            # 2) Поиск по storage_path
            if storage_path:
                existing_by_path = session.query(Document).filter_by(storage_path=storage_path).first()
                if existing_by_path:
                    logger.info("Найдена запись documents по storage_path=%s (id=%s). Обновляем.", storage_path, existing_by_path.id)
                    updated = False
                    if checksum and not existing_by_path.checksum:
                        existing_by_path.checksum = checksum
                        updated = True
                    if title and existing_by_path.title != title:
                        existing_by_path.title = title
                        updated = True
                    if content_snippet and existing_by_path.content_text != content_snippet:
                        existing_by_path.content_text = content_snippet
                        updated = True
                    if updated:
                        session.add(existing_by_path)
                        session.commit()
                        logger.info("Обновлена запись documents(id=%s) по storage_path.", existing_by_path.id)
                    return str(existing_by_path.id)

            # 3) Если не найдено — создаём новую запись
            doc = Document(
                title=title or "UNKNOWN",
                storage_path=storage_path or None,
                checksum=checksum,
                content_text=content_snippet,
            )
            if getattr(doc, "id", None) is None:
                doc.id = uuid.uuid4()
            session.add(doc)
            session.flush()
            try:
                session.refresh(doc)
            except Exception:
                pass
            uid = getattr(doc, "id", None)
            session.commit()
            logger.info("Создан новый документ documents.id=%s storage_path=%s checksum=%s", uid, storage_path, checksum)
            return str(uid) if uid is not None else None

    except SQLAlchemyError as e:
        logger.exception("Ошибка при сохранении/обновлении записи documents: %s", e)
        return None
    except Exception as e:
        logger.exception("Неожиданная ошибка в save_metadata: %s", e)
        return None




# -----------------------
# Вспомогательные функции для чтения JSON страниц
# -----------------------
def load_json_pages(json_dir: str) -> List[dict]:
    """
    Загружает все .json-файлы из каталога (json_dir), парсит их и возвращает список словарей страниц.
    Ожидается структура файла как в примере: { "page_number": N, "text": "...", ... }
    Нераспознанные/повреждённые файлы логгируются и пропускаются.
    """
    p = Path(json_dir)
    pages = []
    if not p.exists():
        logger.error("Путь не найден: %s", json_dir)
        return pages

    for f in sorted(p.glob("*.json")):
        try:
            with f.open("r", encoding="utf-8") as fh:
                data = json.load(fh)
                # гарантия, что есть page_number и text
                if "page_number" in data and "text" in data:
                    data["_path"] = str(f.resolve())
                    pages.append(data)
                else:
                    logger.warning("Файл %s не содержит ожидаемых полей (page_number, text). Пропускаю.", f)
        except Exception as e:
            logger.exception("Ошибка чтения %s: %s", f, e)
    logger.info("Загружено %d JSON-страниц из %s", len(pages), json_dir)
    return pages


def select_first_n_pages(pages: List[dict], n: int = 7) -> List[dict]:
    """
    Сортирует по page_number и возвращает первые n страниц (если меньше — возвращает все).
    """
    sorted_pages = sorted(pages, key=lambda x: x.get("page_number", 0))
    selected = sorted_pages[:n]
    logger.debug("Выбрано %d страниц для анализа (из %d доступных).", len(selected), len(pages))
    return selected


# -----------------------
# Ollama call (langchain_ollama preferred, subprocess fallback)
# -----------------------
# Попробуем перевключить stdout/stderr на utf-8 (работает в Python 3.7+)
def call_ollama(prompt: str, model: str = OLLAMA_MODEL, timeout: Optional[int] = None) -> Optional[str]:
    """
    Надёжный вызов Ollama:
    1) пытаемся через langchain_ollama, если он доступен
    2) fallback: subprocess (stdin -> positional)
    Возвращает stdout строкой или None.
    """
    if timeout is None:
        try:
            timeout = int(os.getenv("OLLAMA_TIMEOUT", "180"))
        except Exception:
            timeout = 180

    # 1) langchain_ollama (если установлен)
    try:
        from langchain_ollama import OllamaLLM as Ollama  # type: ignore
        logger.debug("langchain_ollama доступен, пробуем использовать OllamaLLM...")
        try:
            llm = Ollama(model=model, )
        except TypeError:
            try:
                llm = Ollama()
            except Exception as e:
                logger.debug("Не удалось инстанцировать OllamaLLM: %s", e)
                llm = None

        if llm is not None:
            try:
                if callable(llm):
                    out = llm(prompt)  # type: ignore
                elif hasattr(llm, "predict"):
                    out = llm.predict(prompt)
                elif hasattr(llm, "generate"):
                    res = llm.generate([prompt])
                    gens = getattr(res, "generations", None)
                    if gens:
                        first = gens[0][0]
                        out = getattr(first, "text", str(first))
                    else:
                        out = str(res)
                else:
                    out = str(llm)
                if out:
                    return str(out).strip()
            except Exception as e:
                logger.debug("langchain_ollama вызов не удался: %s", e)
    except Exception as e:
        logger.debug("langchain_ollama недоступен: %s", e)

    # 2) fallback: subprocess. Применяем encoding="utf-8" и errors="replace"
    candidates = [
        ("stdin", [OLLAMA_CMD, "run", model]),
        ("positional", [OLLAMA_CMD, "run", model, prompt]),
    ]

    for name, cmd in candidates:
        try:
            logger.debug("Попытка Ollama subprocess (%s): %s", name, " ".join(cmd[:3]) + (" ..." if len(cmd) > 3 else ""))
            if name == "stdin":
                proc = subprocess.run(
                    cmd,
                    input=prompt,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=timeout,
                )
            else:
                proc = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=timeout,
                )

            if proc.returncode == 0:
                out = (proc.stdout or "").strip()
                logger.debug("Ollama subprocess (%s) вернул %d chars", name, len(out))
                return out
            else:
                stderr = proc.stderr or ""
                # safe logging: уже в utf-8, errors="replace" гарантирует корректность
                logger.warning("Ollama subprocess (%s) exited %s; stderr: %s", name, proc.returncode, stderr)
        except FileNotFoundError:
            logger.exception("Ollama executable not found: %s", OLLAMA_CMD)
            return None
        except subprocess.TimeoutExpired:
            logger.warning("Ollama subprocess (%s) timed out after %s seconds.", name, timeout)
            continue
        except Exception as e:
            logger.exception("Error running Ollama subprocess (%s): %s", name, e)
            continue

    logger.info("Все методы вызова Ollama неудачны.")
    return None


def summarize_pages_with_ollama(pages: List[dict]) -> Optional[str]:
    """
    Build prompt from first pages and ask Ollama (via call_ollama).
    Keeps the same JSON output expectation as before.
    """
    if not pages:
        return None

    parts = []
    for p in pages:
        pn = p.get("page_number", "?")
        txt = p.get("text", "").strip()
        parts.append(f"--- PAGE {pn} ---\n{txt}\n")
    combined = "\n".join(parts)

    prompt = (
        "Ты — помощник по обработке OCR-документов на русском языке.\n"
        "На основе следующих первых страниц документа (ниже) верни:\n"
        "1) Однострочное название документа (если есть) в кавычках: \"...\"\n"
        "2) Краткое содержание/аннотацию документа 3-6 предложений в формате Markdown (без лишних пояснений).\n\n"
        "Если названия явно нет — придумай краткий описательный заголовок.\n\n"
        "Тексты страниц:\n\n"
        f"{combined}\n\n"
        "Ответ оформь в JSON с полями: title, context_markdown.\n"
        "Пример ответа:\n"
        '{"title":"...","context_markdown":"- ...\\n- ..."}\n'
    )

    logger.debug("Sending prompt to Ollama (len=%d chars)", len(prompt))
    out = call_ollama(prompt)
    if not out:
        logger.info("Ollama не вернул результат.")
        return None
    return out.strip()


# -----------------------
# Основная функция извлечения заголовка/контекста (без эвристик)
# -----------------------
def extract_title_and_context(pages: List[dict]) -> Tuple[Optional[str], Optional[str]]:
    """
    Логика:
    1) Запрос в модель Ollama, которая должна вернуть JSON с полями title и context_markdown.
    2) Если модель вернула JSON — используем его.
    3) Если модель вернула сырой текст — пытаемся извлечь title в кавычках, иначе возвращаем сырой текст как context.
    Возвращает (title, context_markdown).
    """
    ollama_res = summarize_pages_with_ollama(pages)
    if ollama_res:
        # если ollama вернул JSON-строку — попробуем распарсить
        try:
            # иногда модель вставляет текст до/после JSON — попробуем найти фигурные скобки
            start = ollama_res.find("{")
            end = ollama_res.rfind("}") + 1
            if start != -1 and end != -1 and end > start:
                jtxt = ollama_res[start:end]
                parsed = json.loads(jtxt)
                title = parsed.get("title")
                context_md = parsed.get("context_markdown")
                logger.info("Title and context extracted from Ollama (JSON).")
                return title, context_md
        except Exception as e:
            logger.debug("Не удалось распарсить JSON из ответа Ollama: %s", e)
            # продолжим обработку сырого текста ниже

        # raw output handling
        raw = ollama_res.strip()
        if raw:
            import re

            m = re.search(r'\"([^\"]{3,200})\"', raw)
            title_from_raw = m.group(1) if m else None
            title = title_from_raw
            context_md = raw  # вернуть как есть
            logger.info("Parsed raw output from Ollama; extracted title_from_raw=%s", title_from_raw)
            return title, context_md

    # fallback: ничего не получилось
    logger.info("Ollama не вернул полезного результата — title/context отсутствуют.")
    return None, None


# -----------------------
# Вызов стороннего модуля ocr_register
# -----------------------
def call_ocr_register(title: str, json_dir: str, context_text: Optional[str] = None) -> bool:
    """
    Пытается импортировать app.modules.ocr_register и вызвать process_document(title, json_dir)
    Если импорт невозможен — делает subprocess вызов: python -m app.modules.ocr_register --title "..." --json_dir "..."
    Возвращает True при успехе, False при неудаче.
    """
    module_name = "app.modules.ocr_register"
    try:
        logger.debug("Попытка импортировать %s", module_name)
        spec = __import__(module_name, fromlist=["process_document"])
        if hasattr(spec, "process_document"):
            func = getattr(spec, "process_document")
            # try call with 3 args if possible (some versions may accept context_text)
            try:
                if context_text is not None:
                    logger.info("Вызов process_document(title, json_dir, context_text) через импорт.")
                    func(title, json_dir, context_text)
                else:
                    logger.info("Вызов process_document(title, json_dir) через импорт.")
                    func(title, json_dir)
                return True
            except TypeError:
                # функция ожидает 2 аргумента
                logger.info("process_document ожидает 2 аргумента — вызов без context_text.")
                func(title, json_dir)
                return True
        else:
            logger.warning("%s не содержит process_document. Попробую запустить как модуль.", module_name)
    except Exception as e:
        logger.debug("Импорт не удался: %s", e)

    # fallback: subprocess
    try:
        cmd = [sys.executable, "-m", module_name, "--title", title, "--json_dir", json_dir]
        if context_text:
            cmd.extend(["--context_text", context_text])
        logger.info("Запуск subprocess: %s", " ".join(cmd))
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        if proc.returncode == 0:
            logger.info("ocr_register выполнен успешно (subprocess).")
            return True
        else:
            logger.error("ocr_register завершился с кодом %s. stdout: %s stderr: %s", proc.returncode, proc.stdout, proc.stderr)
            return False
    except Exception as e:
        logger.exception("Не удалось запустить ocr_register через subprocess: %s", e)
        return False


# -----------------------
# Главная функция процесса документа
# -----------------------
def process_document(json_dir: str, prefer_title: Optional[str] = None) -> dict:
    """
    Основная обёртка:
    - загружает страницы,
    - выбирает первые 7,
    - извлекает title и context,
    - сохраняет метаданные в локальную БД,
    - вызывает ocr_register.
    Возвращает словарь с результатами (title, context, registered(bool), uuid).
    """
    init_db()
    pages = load_json_pages(json_dir)
    if not pages:
        logger.error("Нет страниц для обработки.")
        return {"title": None, "context": None, "registered": False, "uuid": None}

    first_pages = select_first_n_pages(pages, n=7)
    title, context_md = extract_title_and_context(first_pages)

    # если передан prefer_title — используем его в приоритете
    if prefer_title:
        logger.info("Используется предпочитаемое название: %s", prefer_title)
        title = prefer_title

    # сохраняем метаданные и получаем uuid (если есть)
    snippet = None
    if context_md:
        snippet = (context_md[:2000] + "...") if len(context_md) > 2000 else context_md

    doc_uuid = save_metadata(title or "UNKNOWN", json_dir, snippet)
    if doc_uuid:
        logger.info("Document UUID: %s", doc_uuid)

    # вызов регистрации
    registered = False
    if title:
        registered = call_ocr_register(title, json_dir, context_md)
    else:
        logger.warning("Не удалось определить название документа — регистрация пропущена.")

    return {"title": title, "context": context_md, "registered": registered, "uuid": doc_uuid}



# -----------------------
# CLI
# -----------------------
def main():
    parser = argparse.ArgumentParser(description="Регистрация OCR-документа в базе данных и предварительный анализ.")
    parser.add_argument("--title", required=False, help="(опционально) Название документа; если не указано — определяется автоматически")
    parser.add_argument("--json_dir", required=True, help="Путь к каталогу с JSON-страницами")
    args = parser.parse_args()

    res = process_document(json_dir=args.json_dir, prefer_title=args.title)
    logger.info("Результат обработки: %s", res)
    # при запуске как скрипт можно вернуть код ошибки если регистрация не удалась
    if not res["registered"]:
        sys.exit(2)


if __name__ == "__main__":
    main()
