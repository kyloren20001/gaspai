#!/usr/bin/env python3
"""
Главный CLI (app/main.py)
- режим Q/A (-q/--question): интерактивный цикл вопросов; по завершении обработки всех документов/терминов
  собираются все найденные фрагменты и один итоговый вызов LLM компонует единый ответ с процитированными
  фрагментами и номерами страниц/документов.
- режим PROCESS (-p/--process): запускает ocr_main как скрипт (safe fallback на runpy, чтобы избежать circular imports).
"""
import argparse
import sys
import logging
import importlib
import runpy
from pathlib import Path
from typing import List, Dict, Any

# Настройка логирования
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
logger = logging.getLogger("app.main")

# Поддержка корректного sys.path (как в других модулях)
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

# Импорты внутренних модулей
try:
    from app.ans_modules.ans import DatabaseQA, CONFIG as ANS_CONFIG
    from app.ans_modules.ans_gen import AnsGen
    from app.config import Config
    from langchain_ollama import OllamaLLM
    from langchain_core.prompts import PromptTemplate
except Exception as e:
    logger.exception("Не удалось импортировать необходимые модули (ans, ans_gen, Config, Ollama).")
    raise


def run_ocr_process(path_to_doc: str):
    """
    Запустить app.ocr_main. Пытаемся импортировать и вызвать main(), иначе выполняем модуль как скрипт через runpy.
    Подменяем sys.argv на [prog, path_to_doc] для корректной работы argparse внутри ocr_main.
    """
    old_argv = sys.argv[:]
    try:
        sys.argv = [old_argv[0], path_to_doc]
        logger.info("Запуск ocr_main с аргументом: %s", path_to_doc)
        try:
            mod = importlib.import_module("app.ocr_main")
            try:
                importlib.reload(mod)
            except Exception:
                pass
            main_fn = getattr(mod, "main", None)
            if callable(main_fn):
                logger.info("Вызов app.ocr_main.main()")
                return main_fn()
            else:
                logger.warning("app.ocr_main.main не найден — запускаем модуль через runpy")
                return runpy.run_module("app.ocr_main", run_name="__main__")
        except Exception:
            logger.exception("Ошибка при импорте/вызове app.ocr_main — fallback через runpy")
            return runpy.run_module("app.ocr_main", run_name="__main__")
    finally:
        sys.argv = old_argv


def build_combiner_prompt_template() -> PromptTemplate:
    """
    Возвращает PromptTemplate, который используется для объединения всех найденных фрагментов
    в единый структурированный ответ.
    """
    template = (
        "У тебя есть задача: ответить на вопрос пользователя строго на основании только приведённых фрагментов текста."
        " Не использовать никаких внешних знаний или предположений.\n\n"
        "Вопрос: {question}\n\n"
        "Приведённые фрагменты (каждый фрагмент предваряется меткой [Документ:Title|ID | страница N]):\n"
        "{aggregated_fragments}\n\n"
        "Инструкция к составлению ответа (ВАЖНО):\n"
        "1) Сформируй единый сжатый, но информативный ответ на вопрос: 2-4 коротких абзаца (каждый 1-3 предложения).\n"
        "2) Затем дай краткий вывод/рекомендацию (1-3 пункта) — если это уместно.\n"
        "3) В конце обязательно перечисли все использованные цитаты в формате: «<цитата>» — Документ: <title> (ID: <id>) — страница N.\n"
        "   Упорядочи цитаты по документу и номеру страницы. Не приводи более 12 цитат.\n"
        "4) Если по приведённым фрагментам нельзя дать ответ — верни ровно строку: В тексте ответа не найдено.\n\n"
        "Формат вывода (строго):\n"
        "<Синтезированный ответ (2-4 абзаца)>\n\n"
        "Вывод:\n- пункт 1\n- пункт 2\n\n"
        "Использованные цитаты:\n{quotes_block}\n\n"
        "Отвечай на русском языке. Никаких дополнительных пояснений о промпте или внутренних шагах."
    )
    return PromptTemplate(input_variables=["question", "aggregated_fragments", "quotes_block"], template=template)


def run_qa_loop(initial_question: str = None, db_url: str = None, model: str = None):
    """
    Интерактивный цикл Q/A. Для каждого вопроса:
      - DatabaseQA определяет релевантные термины и документы;
      - AnsGen собирает фрагменты/цитаты по документам и терминам;
      - в конце всех обработок один объединённый вызов LLM компонует единый ответ на основе всех найденных фрагментов.
    """
    db_url = db_url or ANS_CONFIG.get("database_url")
    model = model or ANS_CONFIG.get("ollama_model")

    qa = DatabaseQA(db_url=db_url, ollama_model=model)
    # AnsGen с long-detail по умолчанию для более содержательного подбора фрагментов
    gen = AnsGen(db_url=db_url, ollama_model=model, detail_level="long")

    # LLM-комбайнер
    combiner_prompt = build_combiner_prompt_template()
    combiner_llm = OllamaLLM(model=model)
    combiner_chain = combiner_prompt | combiner_llm

    prompt = initial_question
    while True:
        try:
            if not prompt:
                prompt = input("\nВведите вопрос (или /q для выхода): ").strip()
            if not prompt:
                prompt = None
                continue
            if prompt == "/q":
                logger.info("Выход из режима Q/A по команде пользователя.")
                break

            logger.info("Обработка вопроса: %s", prompt)
            qa_result = qa.process_question(prompt)

            if qa_result.get("needs_operator"):
                print("Вопрос требует оператора. Контакты:")
                for c in qa_result.get("contacts", []):
                    print(" -", c)
                prompt = None
                continue

            relevant_terms = qa_result.get("relevant_terms", [])
            documents = qa_result.get("documents", [])

            if not relevant_terms or not documents:
                print("Не найдено релевантных терминов или документов для данного вопроса.")
                prompt = None
                continue

            # Сбор всех фрагментов по всем терминам и документам
            aggregated_fragments_lines: List[str] = []
            quotes_list: List[Dict[str, Any]] = []  # для формирования quotes_block с уникализацией

            for term in relevant_terms:
                logger.info("Обработка термина: %s", term)
                answers = gen.generate_for_documents(documents, term, prompt)

                for a in answers:
                    doc_title = a.get("document_title") or a.get("document_id")
                    doc_id = a.get("document_id") or a.get("document_id")
                    for page in a.get("pages", []):
                        pnum = page.get("page_number")
                        snippets = page.get("snippets") or []
                        for sn in snippets:
                            # Каждая строка: [Документ:Title|ID | страница N] -> «snippet»
                            label = f"[Документ:{doc_title}|ID:{doc_id} | страница {pnum}]"
                            # Обрезаем слишком длинные фрагменты (но оставляем достаточно контекста)
                            snippet = sn.strip()
                            if len(snippet) > 1000:
                                snippet = snippet[:1000].rsplit(' ', 1)[0] + '...'
                            aggregated_fragments_lines.append(f"{label} -> {snippet}")
                            quotes_list.append({"doc_title": doc_title, "doc_id": doc_id, "page": pnum, "quote": snippet})

            if not aggregated_fragments_lines:
                print("В тексте ответа не найдено.")
                prompt = None
                continue

            # Уникализируем цитаты по тексту+doc+page
            seen = set()
            unique_quotes = []
            for q in quotes_list:
                key = (q["doc_id"], q["page"], q["quote"])
                if key in seen:
                    continue
                seen.add(key)
                unique_quotes.append(q)

            # Формируем блокы для промпта комбинирования
            aggregated_fragments = "\n".join(aggregated_fragments_lines)

            # Формируем quotes_block, упорядоченный по документ/страница
            unique_quotes_sorted = sorted(unique_quotes, key=lambda x: (str(x["doc_title"]), int(x["page"])))
            quotes_lines = []
            max_quotes = 12
            for q in unique_quotes_sorted[:max_quotes]:
                # покороче: первая строка цитаты (если длинная, обрежем для списка цитат, но полная цитата есть в aggregated_fragments)
                quote_short = q["quote"].replace('\n', ' ').strip()
                if len(quote_short) > 400:
                    quote_short = quote_short[:400].rsplit(' ', 1)[0] + '...'
                quotes_lines.append(f"«{quote_short}» — Документ: {q['doc_title']} (ID: {q['doc_id']}) — страница {q['page']}")
            quotes_block = "\n".join(quotes_lines)

            # Вызываем комбинирующий LLM
            logger.info("Вызов комбинирующего LLM для финального ответа")
            try:
                combined_response = combiner_chain.invoke({
                    "question": prompt,
                    "aggregated_fragments": aggregated_fragments,
                    "quotes_block": quotes_block
                })
                combined_text = combined_response.strip()
            except Exception as e:
                logger.exception("Ошибка при вызове комбинирующего LLM")
                combined_text = f"Ошибка генерации объединённого ответа: {e}"

            # Выводим объединённый ответ
            print("\n" + "=" * 80)
            print("Итоговый объединённый ответ:\n")
            print(combined_text)
            print("\n" + "=" * 80)

            # Сброс для следующего цикла
            prompt = None

        except KeyboardInterrupt:
            print("\nПрерывание пользователем. Выход.")
            break
        except Exception as e:
            logger.exception("Непредвиденная ошибка в QA loop")
            print("Ошибка:", e)
            prompt = None


def build_arg_parser():
    p = argparse.ArgumentParser(description="Главный CLI для OCR и QA")
    group = p.add_mutually_exclusive_group(required=True)
    group.add_argument("-q", "--question", help="Запустить режим вопрос-ответ (если указан, будет использован как первый вопрос).")
    group.add_argument("-p", "--process", help="Запустить OCR-процесс (путь к PDF/файлу/папке).")
    p.add_argument("--db-url", help="URL базы данных (перезаписать конфиг).", default=None)
    p.add_argument("--model", help="Модель Ollama (перезаписать конфиг).", default=None)
    return p


def main():
    parser = build_arg_parser()
    args = parser.parse_args()

    if args.question:
        run_qa_loop(initial_question=args.question, db_url=args.db_url, model=args.model)
    elif args.process:
        run_ocr_process(args.process)
    else:
        logger.error("Используйте -q или -p.")


if __name__ == "__main__":
    main()
