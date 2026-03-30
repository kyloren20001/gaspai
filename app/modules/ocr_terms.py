"""
OCR Term Extractor module

Описание:
- Читает JSON-страницы OCR из указанного каталога
- Для каждой страницы вызывает Ollama (call_ollama) с промптом, чтобы получить
  термины 3-х категорий: reference, topic, fact
- Вносит/обновляет термины в таблицу document_terms
- Логирует каждую обработанную страницу
- Простая дедупликация похожих терминов (SequenceMatcher)
"""

import os
import json
import logging
import argparse
import uuid
import re
from typing import List, Dict, Optional, Tuple, Any
from datetime import datetime
from pathlib import Path
from difflib import SequenceMatcher

from sqlalchemy import (
    Column,
    String,
    Integer,
    Text,
    DateTime,
    JSON,
    func,
)
from sqlalchemy.dialects.postgresql import UUID, JSONB
from sqlalchemy.orm import sessionmaker
from sqlalchemy.types import Enum as SAEnum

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


# импорт вызова Ollama — вы указали этот путь в описании
from app.modules.ocr_title import call_ollama

# Импорт Base и helper-ов для engine/session из вашего общего base
from app.base import Base, get_engine, make_session
# Импорт основных моделей (Document, Page) из вашего общего файла моделей
from app.models import Document, Page, DocumentTerm, AllTerm
from app.config import Config
# --- Настройка логирования ---
logger = logging.getLogger("ocr_term_extractor")
logger.setLevel(logging.INFO)
handler = logging.StreamHandler()
handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
logger.addHandler(handler)




# --- SQLAlchemy models ---
# Оставляем только специфичную для этого модуля модель DocumentTerm.
# Document и Page берём из app.models, чтобы не дублировать таблицы.

# Используем явный список категорий; при необходимости можно удалить native enum и оставить Text.
MENTION_CATEGORIES = ("reference", "topic", "fact")

# --- Утилиты для нормализации и простого лемматизирования ---
def normalize_term(term: str) -> str:
    """
    Нормализует термин: lower(), удаляет лишние пробелы и некоторые знаки.
    Можно заменить на spacy/udpipe для качественной лемматизации.
    """
    t = term or ""
    t = t.strip().lower()
    # удалить кавычки и пунктуацию на краях
    t = re.sub(r'^[\W_]+|[\W_]+$', '', t)
    # уменьшить множественные пробелы
    t = re.sub(r'\s+', ' ', t)
    return t


def simple_lemma(term: str) -> str:
    """
    Очень простая 'лемматизация' — в реальном проекте заменить spacy.
    Возвращает нормализованную строку.
    """
    return normalize_term(term)


def similarity(a: str, b: str) -> float:
    """
    Быстрая оценка похожести двух строк (0..1)
    """
    if not a or not b:
        return 0.0
    return SequenceMatcher(None, a, b).ratio()

def find_similar_global_term(session, normalized_term: str, threshold: float = 0.85) -> Optional[AllTerm]:
    """
    Ищет похожий термин в all_terms (глобальной таблице).
    Возвращает AllTerm или None.
    """
    candidates = session.query(AllTerm).all()
    best = None
    best_score = 0.0
    for c in candidates:
        s = similarity(normalized_term, normalize_term(c.term))
        if s > best_score:
            best_score = s
            best = c
    if best_score >= threshold:
        return best
    return None


def add_page_occurrence(dt_record: DocumentTerm, page_number: int):
    """
    Обновляет list_of_occurrences (список номеров страниц) — добавляет page_number только если ранее не был.
    Возвращает True если добавлено, False если уже было.
    """
    occ = dt_record.list_of_occurrences or []
    if not isinstance(occ, list):
        occ = list(occ)
    if page_number in occ:
        return False
    occ.append(page_number)
    dt_record.list_of_occurrences = occ
    return True


# --- Ollama prompt / парсер ---
def build_ollama_prompt(page_text: str, page_number: int, min_facts: int = 4, min_topics: int = 6) -> str:
    """
    Собирает промпт для Ollama. Просит вернуть JSON:
    {
      "reference": [{"term":"...", "context":"..."}],
      "topic": [...],
      "fact": [...]
    }
    Каждый элемент должен содержать 'term' (строка) и опционально 'context' (фрагмент).
    """
    prompt = f"""
Вам дан OCR-текст одной страницы (номер страницы {page_number}). Термин должен быть грамматически верным, если это название, то оно должно быть полным.
Термин - слово или словосочетание - это объект речи, то, о чем идет речь в абзаце (не всегда упоминается напрямую).
Извлеките три группы значимых терминов из этой страницы:
- reference: косвенные упоминания или ссылки (менее важные, второстепенные)
- topic: более важные упоминания / темы (часто предикаты или определения, второстепенные)
- fact: основные, центральные термины (часто субъекты или ключевые объекты)

Верните JSON-объект ровно с ключами "reference", "topic", "fact". Каждому ключу соответствует список объектов со полями:
  - "term": текст термина (короткая фраза)
  - "context": короткий фрагмент (максимум 120 символов), где встречается термин (опционально, но желательно)

Пожалуйста, верните не менее {min_facts} уникальных терминов в списке "fact" и не менее {min_topics} уникальных терминов в списке "topic".
Возвращайте только корректный JSON (без дополнительного комментария).
Текст страницы:
{page_text}
"""

    return prompt.strip()


def extract_balanced_json(text: str) -> Optional[str]:
    """
    Попытаться найти и вернуть сбалансированную JSON-строку в тексте.
    Ищем первую '{' и затем находим соответствующую '}' по подсчёту.
    Возвращаем подстроку с первого '{' до найденной '}' включительно, либо None.
    """
    if not text:
        return None
    # убираем тройные ``` и пометки ```json ... ``` если есть
    # и также убираем одиночные тройные кавычки в разных вариантах
    text = re.sub(r"```(?:json)?\s*", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s*```$", "", text, flags=re.IGNORECASE)

    start = text.find("{")
    if start == -1:
        return None

    depth = 0
    for i in range(start, len(text)):
        ch = text[i]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start:i+1]
    # не нашли закрывающую скобку — возвращаем None
    return None


def parse_ollama_json(response_text: str) -> Optional[Dict[str, List[Dict[str, str]]]]:
    """
    Попытаться распарсить JSON-ответ от Ollama.
    Используем extract_balanced_json для устойчивого извлечения даже внутри code fences
    или при наличии постфиксов. Если не получилось — возвращаем None.
    """
    if not response_text:
        return None

    # попытка простого парсинга
    try:
        data = json.loads(response_text)
        if isinstance(data, dict):
            return _normalize_ollama_output(data)
    except Exception:
        pass

    # пробуем извлечь сбалансированный JSON из ответа
    jtxt = extract_balanced_json(response_text)
    if jtxt:
        try:
            data = json.loads(jtxt)
            if isinstance(data, dict):
                return _normalize_ollama_output(data)
        except Exception:
            # попробуем ещё один приём: заменить одинарные кавычки на двойные (опасно) — не делаем
            pass

    # ничего не получилось
    return None


def _normalize_ollama_output(data: dict) -> Dict[str, List[Dict[str, str]]]:
    """
    Приведение структуры модели к ожидаемому виду с ключами reference/topic/fact.
    """
    out = {}
    for k in ("reference", "topic", "fact"):
        lst = data.get(k, [])
        if not isinstance(lst, list):
            lst = []
        normalized = []
        for item in lst:
            if not isinstance(item, dict):
                continue
            term = item.get("term") or item.get("name") or ""
            context = item.get("context") or item.get("snippet") or ""
            term = term.strip()
            normalized.append({"term": term, "context": context})
        out[k] = normalized
    return out


# --- DB операции ---
def setup_db(db_url: str):
    """
    Создаёт engine и sessionmaker используя shared helpers из app.base.
    Вернуть (engine, SessionLocal)
    """
    engine = get_engine(db_url)
    SessionLocal = make_session(db_url)
    return engine, SessionLocal


def find_similar_term(session, normalized_term: str, threshold: float = 0.85, document_id: Optional[uuid.UUID] = None) -> Optional[DocumentTerm]:
    """
    Ищет в таблице document_terms запись со схожим (normalized) term.
    Сейчас ограничиваем поиск документом (если document_id передан), чтобы не дедуплицировать
    термины между разными документами.
    Возвращает первый найденный DocumentTerm или None.
    """
    if document_id is not None:
        candidates = session.query(DocumentTerm).filter(DocumentTerm.document_id == document_id).all()
    else:
        candidates = session.query(DocumentTerm).all()

    best = None
    best_score = 0.0
    for c in candidates:
        s = similarity(normalized_term, normalize_term(c.term))
        if s > best_score:
            best_score = s
            best = c
    if best_score >= threshold:
        return best
    return None


def update_or_create_term(
    session,
    document_id: uuid.UUID,
    term: str,
    category: str,
    context_snippet: Optional[str] = None,
    lemma: Optional[str] = None,
    page_number: Optional[int] = None,
) -> Tuple[DocumentTerm, bool]:
    """
    Новая логика:
    - Сначала находим похожий глобальный термин (all_terms). Если найден, используем его канонический текст/lemma.
    - Затем ищем похожий термин в конкретном документе (document_terms) и обновляем/создаём.
    - Поддерживаем all_terms.total_frequency (увеличиваем при каждом обнаружении).
    - Поддерживаем document_terms.list_of_occurrences (добавляем page_number если ещё нет).
    Возвращает (DocumentTerm, created_bool)
    """
    norm = normalize_term(term)
    if not lemma:
        lemma = simple_lemma(term)

    # --- 1) Найти глобальный (канонический) термин ---
    global_term = find_similar_global_term(session, norm, threshold=0.85)
    canonical_term_text = term
    canonical_lemma = lemma
    canonical_category = category

    if global_term:
        # используем канонический текст/лексему/категорию из all_terms
        canonical_term_text = global_term.term
        canonical_lemma = global_term.lemma or lemma
        # если категория в глобальном термине неизвестна — пробуем установить
        if global_term.category:
            canonical_category = global_term.category

    # --- 2) Поиск/создание записи в document_terms (для данного документа) ---
    existing = find_similar_term(session, normalize_term(canonical_term_text), threshold=0.85, document_id=document_id)
    if existing:
        # обновляем существующий документ-термин
        existing.frequency = (existing.frequency or 0) + 1

        # contexts как раньше
        contexts = existing.contexts or []
        contexts = list(contexts) if isinstance(contexts, list) else []
        contexts.append({
            "document_id": str(document_id),
            "added_at": datetime.utcnow().isoformat(),
            "snippet": context_snippet,
        })
        existing.contexts = contexts

        # обновляем list_of_occurrences (если передали page_number)
        added_page = False
        if page_number is not None:
            try:
                added_page = add_page_occurrence(existing, page_number)
            except Exception:
                # защищаемся от некорректного содержимого
                try:
                    existing.list_of_occurrences = [page_number]
                    added_page = True
                except Exception:
                    added_page = False

        session.add(existing)
        session.flush()

        # --- 3) Обновляем глобальную статистику ---
        if global_term:
            global_term.total_frequency = (global_term.total_frequency or 0) + 1
            session.add(global_term)
            session.flush()
        else:
            # Если глобального термина не было (a document-term matched only within doc),
            # создаём global entry, т.к. термин уже встречается хотя бы один раз.
            new_global = AllTerm(
                term=canonical_term_text,
                lemma=canonical_lemma,
                category=canonical_category,
                total_frequency=1,
            )
            session.add(new_global)
            session.flush()
            global_term = new_global

        return existing, False

    # --- 4) Нет похожего в документе — создаём новую запись document_terms ---
    new_dt = DocumentTerm(
        document_id=document_id,
        term=canonical_term_text,
        lemma=canonical_lemma,
        category=canonical_category,
        frequency=1,
        contexts=[{
            "document_id": str(document_id),
            "added_at": datetime.utcnow().isoformat(),
            "snippet": context_snippet,
        }],
        list_of_occurrences=[page_number] if page_number is not None else [],
    )
    session.add(new_dt)
    session.flush()

    # --- 5) Обновляем/создаём глобальную запись (all_terms) ---
    if global_term:
        global_term.total_frequency = (global_term.total_frequency or 0) + 1
        session.add(global_term)
    else:
        new_global = AllTerm(
            term=canonical_term_text,
            lemma=canonical_lemma,
            category=canonical_category,
            total_frequency=1,
        )
        session.add(new_global)
    session.flush()

    return new_dt, True


# --- Обработка страниц ---
def extract_terms_for_page(page_json: Dict[str, Any], ollama_model: str, max_attempts: int = 2) -> Dict[str, List[Dict[str, str]]]:
    """
    Вызывает Ollama (несколько попыток при недостатке терминов).
    Возвращает dict {reference: [...], topic: [...], fact: [...]}
    """
    page_text = page_json.get("text", "")
    page_number = page_json.get("page_number", -1)

    attempt = 0
    while attempt < max_attempts:
        prompt = build_ollama_prompt(page_text, page_number)
        logger.info(f"Calling Ollama for page {page_number} (attempt {attempt + 1})")
        resp = call_ollama(prompt=prompt, model=ollama_model, timeout=180)
        if not resp:
            logger.warning(f"Ollama returned no response for page {page_number} (attempt {attempt + 1})")
            attempt += 1
            continue
        parsed = parse_ollama_json(resp)
        if not parsed:
            # Попробуем извлечь JSON из текста через регулярку
            m = re.search(r"(\{.*\})", resp, flags=re.S)
            if m:
                parsed = parse_ollama_json(m.group(1))
        if not parsed:
            logger.warning(f"Не удалось распарсить JSON из ответа Ollama для страницы {page_number}. Ответ: {resp[:200]}")
            attempt += 1
            continue

        # Проверка минимальных требований
        facts_count = len({normalize_term(x["term"]) for x in parsed.get("fact", [])})
        topics_count = len({normalize_term(x["term"]) for x in parsed.get("topic", [])})
        if facts_count >= 4 and topics_count >= 6:
            return parsed
        else:
            logger.warning(
                f"Недостаточно терминов на странице {page_number}: facts={facts_count}, topics={topics_count}. Повторяем попытку."
            )
            # попробуем дать более жёсткое указание во втором промпте
            attempt += 1
    # Если вышли из цикла — возвращаем то, что есть (будет обработано дальше и залогировано)
    return parsed or {"reference": [], "topic": [], "fact": []}


def snippet_for_term(full_text: str, term: str, max_len: int = 120) -> str:
    """
    Возвращает фрагмент окружения первого вхождения term в full_text.
    Если не найдено — возвращает начало текста (обрезанное).
    """
    if not full_text:
        return ""
    idx = full_text.lower().find(term.lower())
    if idx == -1:
        return (full_text[:max_len] + "...") if len(full_text) > max_len else full_text
    start = max(0, idx - max_len // 3)
    end = min(len(full_text), idx + len(term) + max_len // 3)
    s = full_text[start:end]
    if start > 0:
        s = "..." + s
    if end < len(full_text):
        s = s + "..."
    return re.sub(r'\s+', ' ', s).strip()


def process_page(session, document_id: uuid.UUID, page_json: Dict[str, Any], ollama_model: str):
    """
    Обрабатывает одну страницу:
    - вызывает Ollama для извлечения терминов
    - для каждого термина: проверяет в БД, обновляет/создаёт запись
    - логирует итог по странице
    """
    page_number = page_json.get("page_number", -1)
    logger.info(f"Processing page {page_number} (source: {page_json.get('source')})")

    terms_by_category = extract_terms_for_page(page_json, ollama_model=ollama_model)
    page_text = page_json.get("text", "")

    stats = {"reference": 0, "topic": 0, "fact": 0}
    created = 0
    updated = 0

    for cat in ("reference", "topic", "fact"):
        seen_terms = set()
        for item in terms_by_category.get(cat, []):
            raw_term = item.get("term", "").strip()
            if not raw_term:
                continue
            norm = normalize_term(raw_term)
            if norm in seen_terms:
                continue
            seen_terms.add(norm)
            lemma = simple_lemma(raw_term)
            snippet = item.get("context") or snippet_for_term(page_text, raw_term)
            term_record, was_created = update_or_create_term(
                session=session,
                document_id=document_id,
                term=raw_term,
                category=cat,
                context_snippet=snippet,
                lemma=lemma,
                page_number=page_number,
            )

            if was_created:
                created += 1
            else:
                updated += 1
            stats[cat] += 1

    session.commit()
    logger.info(
        f"Finished page {page_number}: created_terms={created}, updated_terms={updated}, breakdown={stats}"
    )
    # Каждая обработанная страница — выводится в логи (как вы просили)
    logger.info(f"PAGE_PROCESSED: {page_json.get('source')} (page {page_number})")

# --- Основная функция для каталога страниц ---
def process_pages_in_dir(
    db_url: str,
    document_id,
    pages_dir: str,
    ollama_model: str,
):
    """
    Основной цикл: проход по всем json-файлам с OCR-страницами в каталоге pages_dir
    Ожидается, что каждый файл — JSON с {page_number, text, ...}
    """
    engine, SessionLocal = setup_db(db_url)
    # Создаём таблицы при необходимости (в реальной БД это может быть отключено)
    # Base.metadata.create_all(engine)  # отключено по умолчанию, раскомментируйте при необходимости

    # validate / convert document_id to uuid.UUID
    try:
        # Accept both uuid.UUID and string forms; ensure we end up with uuid.UUID
        if isinstance(document_id, uuid.UUID):
            doc_uuid = document_id
        else:
            # if it's bytes or something else, convert via str()
            doc_uuid = uuid.UUID(str(document_id))
    except Exception as e:
        logger.error(f"Invalid document_id passed: {document_id!r} — {e}")
        return


    # Собираем список json-файлов
    p = Path(pages_dir)
    json_files = sorted([str(x) for x in p.glob("*.json")])

    if not json_files:
        logger.warning(f"No json files found in {pages_dir}")
        return

    session = SessionLocal()
    try:
        for jf in json_files:
            try:
                with open(jf, "r", encoding="utf-8") as fh:
                    page_json = json.load(fh)
            except Exception as e:
                logger.exception(f"Failed to read JSON file {jf}: {e}")
                continue
            # попытаемся заполнить поле source, если его нет
            if "source" not in page_json:
                page_json["source"] = Path(jf).name
            try:
                process_page(session, doc_uuid, page_json, ollama_model)
            except Exception as e:
                session.rollback()
                logger.exception(f"Error processing page file {jf}: {e}")
    finally:
        session.close()
        engine.dispose()

# --- CLI ---
def main():
    parser = argparse.ArgumentParser(description="Process OCR json pages and extract terms using Ollama.")
    parser.add_argument("--db-url", default=Config.DATABASE_URL, required=False, help="SQLAlchemy DB URL (postgresql://user:pass@host/dbname)")
    parser.add_argument("--document-id", required=True, help="UUID of document to attach terms to")
    parser.add_argument("--json-dir", required=True, help="Directory containing OCR json page files")
    parser.add_argument("--ollama-model", default=Config.LL_MODEL, help="Ollama model name")
    args = parser.parse_args()

    process_pages_in_dir(
        db_url=args.db_url,
        document_id=args.document_id,
        pages_dir=args.json_dir,
        ollama_model=args.ollama_model,
    )

if __name__ == "__main__":
    main()
