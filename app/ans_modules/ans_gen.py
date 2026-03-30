# app/ans_modules/ans_gen.py
import re
import logging
from typing import List, Dict, Any, Optional
from pathlib import Path

from langchain_ollama import OllamaLLM
from langchain_core.prompts import PromptTemplate

# SQLAlchemy / project imports (как у вас в ans.py)
import sys
from pathlib import Path as _Path
_current = _Path(__file__).resolve()
project_root = None
for ancestor in _current.parents:
    if (ancestor / "app").is_dir():
        project_root = ancestor
        break
if project_root is None:
    project_root = _Path(__file__).resolve().parents[2]
project_root_str = str(project_root)
if project_root_str not in sys.path:
    sys.path.insert(0, project_root_str)

from app.base import get_engine, make_session
from app.models import Document, Page, DocumentTerm, DocumentMeta
from app.config import Config

# Logging
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
logger = logging.getLogger("ans_gen")

# Конфиг (подхватываем модель/DB из Config, как в ans.py)
CONFIG = {
    "ollama_model": Config.LL_MODEL,
    "database_url": Config.DATABASE_URL
}

def setup_db(db_url: str):
    engine = get_engine(db_url)
    SessionLocal = make_session(db_url)
    return engine, SessionLocal


class AnsGen:
    """
    Класс для поиска страниц по термину и генерации ответа строго по найденным страницам.
    """
    def __init__(self, db_url: str = CONFIG["database_url"], ollama_model: str = CONFIG["ollama_model"], detail_level: str = 'long'  # <-- 'short' | 'long'
                 ):
        self.engine, self.Session = setup_db(db_url)
        self.llm = OllamaLLM(model=ollama_model)
        self.detail_level = detail_level

        # Выбираем промпт в зависимости от требуемой длины/стиля ответа
        if self.detail_level == "long":
            template = (
                "У тебя есть фрагменты текста из документа \"{document_title}\" по термину \"{term}\".\n\n"
                "Фрагменты (формат: [страница номер] -> фрагмент текста):\n"
                "{pages_info}\n\n"
                "Вопрос: {question}\n\n"
                "Инструкция (ВАЖНО):\n"
                "1) Ответь подробно на основе *только* приведённых фрагментов. НИКАКИХ внешних знаний и предположений.\n"
                "2) Дай развёрнутый ответ: 2-4 коротких абзаца (каждый абзац 1-3 предложения) + в конце краткий вывод в 2-3 пунктах.\n"
                "3) После ответа перечисли используемые цитаты в аккуратном виде. Формат цитат:\n"
                "   «<цитата>» — страница N.\n"
                "   Перечисли не более 6 цитат, упорядочи по номеру страницы.\n"
                "4) Если по приведённым фрагментам нельзя дать достоверный ответ — верни ровно строку:\n"
                "   В тексте ответа не найдено.\n"
                "5) Не повторяйся в фактах.\n\n"
                "Отвечай по-русски, не добавляй мета-комментариев (не объясняй промпт), не придумывай цифр/фактов.\n"
            )
        else:
            # прежний короткий строгий промпт (1-3 предложения + цитаты)
            template = (
                "У тебя есть фрагменты текста из документа \"{document_title}\" по термину \"{term}\".\n\n"
                "Фрагменты (формат: [страница номер] -> фрагмент текста):\n"
                "{pages_info}\n\n"
                "Вопрос: {question}\n\n"
                "Задача: Ответь строго на основе только приведённых фрагментов текста. НИКАКИХ дополнительных утверждений извне.\n"
                " - Если ответ можно дать — приведи его кратко (1-3 предложения), затем перечисли используемые цитаты в формате:\n"
                "   «<цитата>» — страница N.\n"
                " - Цитаты должны быть точными (буквально взяты из фрагментов) и заключены в кавычки.\n"
                " - Если в приведённых фрагментах нет информации для ответа — верни ровно строку:\n"
                "   В тексте ответа не найдено.\n"
                " - Не повторяйся в фактах.\n\n"
                "Отвечай только на русском языке и без лишнего текста."
            )

        self.answer_prompt = PromptTemplate(
            input_variables=["question", "document_title", "term", "pages_info"],
            template=template
        )
        self.answer_chain = self.answer_prompt | self.llm

    def find_term_pages(self, document_id: str, term: str) -> List[int]:
        """
        Попытаться найти номера страниц, где встречается term для данного document_id.
        Сначала смотрим в DocumentTerm.list_of_occurrences, потом - fallback: full-text поиск в Page.text.
        Возвращает список уникальных номеров страниц (сортированных).
        """
        session = self.Session()
        try:
            # Попытка через DocumentTerm
            dt = (
                session.query(DocumentTerm)
                .filter(DocumentTerm.document_id == document_id, DocumentTerm.term == term)
                .first()
            )
            if dt and dt.list_of_occurrences:
                # Убедимся, что это список чисел
                pages = [int(p) for p in dt.list_of_occurrences]
                pages = sorted(set(pages))
                logger.info(f"Found pages via DocumentTerm for doc {document_id} term '{term}': {pages}")
                return pages

            # Fallback — поиск в Page.text (регистронезависимый)
            pages_q = (
                session.query(Page.page_number)
                .filter(Page.document_id == document_id, Page.text.ilike(f"%{term}%"))
                .all()
            )
            pages = sorted({int(r[0]) for r in pages_q})
            logger.info(f"Found pages via Page.text search for doc {document_id} term '{term}': {pages}")
            return pages
        finally:
            session.close()

    def get_page_json(self, document_id: str, page_number: int) -> Optional[Dict[str, Any]]:
        """
        Получает JSON-представление страницы: текст, документ-мета и т.п.
        Если страницы нет — возвращает None.
        """
        session = self.Session()
        try:
            page = (
                session.query(Page)
                .filter(Page.document_id == document_id, Page.page_number == page_number)
                .first()
            )
            doc = session.query(Document).filter(Document.id == document_id).first()
            meta = None
            if doc:
                meta = {
                    "document_id": str(doc.id),
                    "document_title": doc.title,
                    "pages_count": doc.pages_count
                }
            if not page:
                return None

            return {
                "document_id": str(document_id),
                "page_number": int(page.page_number),
                "text": page.text or "",
                "ocr_confidence": float(page.ocr_confidence) if page.ocr_confidence is not None else None,
                "meta": meta
            }
        finally:
            session.close()

    def extract_snippets(self, page_text: str, term: str, window: int = 160, max_snippets: int = 3) -> List[str]:
        """
        Извлекает до max_snippets фрагментов вокруг вхождений term.
        Обрезает по window символов слева/справа; пытается не резать слова посередине.
        Возвращает список фрагментов (строк) — они будут использованы как цитаты.
        """
        if not page_text:
            return []
        term_re = re.compile(re.escape(term), re.IGNORECASE)
        snippets = []
        for m in term_re.finditer(page_text):
            start = max(0, m.start() - window)
            end = min(len(page_text), m.end() + window)
            frag = page_text[start:end].strip()

            # Попытка расширить до ближайших границ предложений (точка, вопрос, воскл.) — не обязательная
            # ищем ближайшую точку слева и справа (в разумных пределах)
            left_cut = frag.find(".")
            # не строго — просто убедимся, что не начинаем с середины слова:
            if start > 0:
                # если следующий/предыдущий символ пробел — ок
                pass

            # Сокращение: убираем переводы строк лишние
            frag = " ".join(frag.split())
            snippets.append(frag)
            if len(snippets) >= max_snippets:
                break
        # Если не нашли ни одного вхождения, но term может быть частью (например разные формы) — попробуем слово-границы
        if not snippets:
            # пробуем простой поиск слова
            words = re.findall(r"\b\w+\b", page_text)
            if term.lower() in " ".join(words).lower():
                # возьмём начало текста
                s = page_text[:min(len(page_text), window*2)]
                snippets.append(" ".join(s.split()))
        return snippets

    def build_pages_info_block(self, pages_data: List[Dict[str, Any]]) -> str:
        """
        Формирует текстовый блок pages_info для промпта LLM.
        Формат:
            [страница N] -> "фрагмент1"
            [страница N] -> "фрагмент2"
        """
        lines = []
        for p in pages_data:
            page_no = p["page_number"]
            snippets = p.get("snippets", [])
            if not snippets:
                # если нет фрагментов — можно дать короткую подсказку из начала текста (не более 200 символов)
                txt_preview = (p.get("text") or "")[:200].replace("\n", " ").strip()
                if txt_preview:
                    snippets = [txt_preview]
            for s in snippets:
                # Обрезаем длинные вставки, но позволяем LLM видеть необходимое
                snippet_txt = s.strip()
                lines.append(f"[страница {page_no}] -> {snippet_txt}")
        return "\n".join(lines)

    def answer_from_pages(self, question: str, document_title: str, term: str, pages_data: List[Dict[str, Any]]) -> str:
        """
        Формирует промпт и вызывает Ollama LLM, возвращая текст-ответ.
        Следит за ошибками LLM и возвращает аккуратные сообщения об ошибке.
        """
        pages_info = self.build_pages_info_block(pages_data)
        try:
            response = self.answer_chain.invoke({
                "question": question,
                "document_title": document_title or "Неизвестный документ",
                "term": term,
                "pages_info": pages_info
            })
            # Ollama может вернуть JSON или просто текст — мы возвращаем как есть (строго, не парся)
            return response.strip()
        except Exception as e:
            logger.exception("LLM invocation failed")
            return f"Ошибка генерации ответа LLM: {str(e)}"

    def generate_for_document(self, document_id: str, term: str, question: str) -> Dict[str, Any]:
        """
        Обрабатывает один документ: находит страницы, собирает page_json, snippets, вызывает LLM.
        Возвращает структуру:
        {
            "document_id": "...",
            "document_title": "...",
            "found_pages": [1,2],
            "pages": [
                {"page_number": 1, "snippets":[...], "text_preview": "..."},
                ...
            ],
            "llm_answer": "..."
        }
        """
        result: Dict[str, Any] = {
            "document_id": document_id,
            "document_title": None,
            "found_pages": [],
            "pages": [],
            "llm_answer": None
        }

        pages = self.find_term_pages(document_id, term)
        result["found_pages"] = pages

        pages_data = []
        doc_title = None
        for pnum in pages:
            page_json = self.get_page_json(document_id, pnum)
            if not page_json:
                continue
            if page_json.get("meta") and page_json["meta"].get("document_title"):
                doc_title = page_json["meta"]["document_title"]
            # извлекаем цитаты вокруг термина
            snippets = self.extract_snippets(page_json.get("text", ""), term, window=160, max_snippets=3)
            pages_data.append({
                "page_number": pnum,
                "snippets": snippets,
                "text": page_json.get("text", "")[:1000]  # короткий превью полного текста
            })
            result["pages"].append({
                "page_number": pnum,
                "snippets": snippets,
                "text_preview": page_json.get("text", "")[:600].replace("\n", " ")
            })
        result["document_title"] = doc_title

        # Если нет страниц — LLM не вызывать, вернуть пустой ответ
        if not pages_data:
            result["llm_answer"] = "В тексте ответа не найдено."
            return result

        # Вызываем LLM, строго по найденным фрагментам
        llm_ans = self.answer_from_pages(question, doc_title or "", term, pages_data)
        result["llm_answer"] = llm_ans
        return result

    def generate_for_documents(self, docs: List[Dict[str, Any]], term: str, question: str) -> List[Dict[str, Any]]:
        """
        Обрабатывает *несколько* документов.
        docs: список словарей с ключами хотя бы 'id' или 'document_id'.
        Возвращает список result-словарей (см. generate_for_document).
        """
        results = []
        for d in docs:
            doc_id = d.get("id") or d.get("document_id") or d.get("doc_id")
            if not doc_id:
                logger.warning("Skipping doc without id: %s", d)
                continue
            res = self.generate_for_document(str(doc_id), term, question)
            # добавим краткую мета-информацию из входного doc (если есть)
            if d.get("title") and not res.get("document_title"):
                res["document_title"] = d.get("title")
            results.append(res)
        return results


# --- Пример использования внутри вашего рабочего процесса (не обязывает CLI) ---
def example_usage():
    """
    Пример использования AnsGen в связке с вашим ans.py:
    - Вы получили от ans.py список документов (result['documents'])
    - У вас есть релевантный термин и исходный вопрос.
    """
    from app.config import Config
    # Создаём генератор
    gen = AnsGen(db_url=Config.DATABASE_URL, ollama_model=Config.LL_MODEL)

    # Пример входа: список документов из вашего ans.process_question()
    sample_docs = [
        {"id": "11111111-2222-3333-4444-555555555555", "title": "Договор №1"},
        # ...
    ]
    term = "Комиссия"
    question = "Какова ставка комиссии по этому договору?"
    answers = gen.generate_for_documents(sample_docs, term, question)
    for a in answers:
        print("Документ:", a.get("document_title") or a["document_id"])
        print("Страницы:", a["found_pages"])
        print("Ответ LLM:\n", a["llm_answer"])
        print("-" * 40)


if __name__ == "__main__":
    # Запуск примера (если запустить модуль напрямую)
    example_usage()
