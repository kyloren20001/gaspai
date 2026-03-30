import argparse
import asyncio
from typing import List, Tuple, Dict, Any
from langchain_ollama import OllamaLLM
from langchain_core.prompts import PromptTemplate
import json
import json
import logging
import argparse
import uuid 
from typing import List, Dict, Optional, Tuple, Any
from pathlib import Path
from difflib import SequenceMatcher
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import relationship
from langchain_core.runnables import RunnableSequence

from sqlalchemy import func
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

 #Настройка логирования в начале файла (после импортов)
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

# импорт вызова Ollama — вы указали этот путь в описании
from app.modules.ocr_title import call_ollama

# Импорт Base и helper-ов для engine/session из вашего общего base
from app.base import Base, get_engine, make_session
# Импорт основных моделей (Document, Page) из вашего общего файла моделей
from app.models import Document, Page, DocumentTerm, AllTerm
from app.config import Config
# Импорт Base и helper-ов для engine/session из вашего общего base
from app.base import Base, get_engine, make_session
# Конфигурация
CONFIG = {
    "operator_contacts": ["ТЕЛ.4444", "support@company.com", "Иван Иванов +7-xxx-xxx-xx-xx"],
    "ollama_model": Config.LL_MODEL,
    "database_url": Config.DATABASE_URL
}
def setup_db(db_url: str):
        """
        Создаёт engine и sessionmaker используя shared helpers из app.base.
        Вернуть (engine, SessionLocal)
        """
        engine = get_engine(db_url)
        SessionLocal = make_session(db_url)
        return engine, SessionLocal

class DatabaseQA:
    def __init__(self, db_url: str, ollama_model: str = Config.LL_MODEL):
        self.engine, self.Session = setup_db(db_url)
        self.llm = OllamaLLM(model=ollama_model)
        
        # Промпт для определения необходимости оператора
        self.operator_prompt = PromptTemplate(
            input_variables=["question"],
            template="""
            Пользователь задает вопрос: {question}
            Сильно ли пользователь просит переключить его на оператора? Ответь только YES или NO.
            """
        )
        
        # Промпт для поиска релевантных терминов
        self.terms_prompt = PromptTemplate(
            input_variables=["question", "terms"],
            template="""
            Вопрос пользователя: {question}
            
            Список доступных терминов:
            {terms}
            
            Выбери 3-5 наиболее релевантных терминов из списка. Верни только JSON массив строк.
            """
        )
        
        self.operator_chain = self.operator_prompt | self.llm
        self.terms_chain = self.terms_prompt | self.llm

    def check_operator_request(self, question: str) -> bool:
        """Проверяет, нужен ли оператор"""
        logger.info(f"Checking if operator needed for question: {question}")
        # ЗАМЕНА: используем invoke вместо run
        response = self.operator_chain.invoke({"question": question})
        logger.info(f"Operator check response: {response}")
        return "YES" in response.upper()

    def get_all_terms(self) -> List[str]:
        """Получает все термины из базы"""
        session = self.Session()
        try:
            terms = session.query(AllTerm.term).all()
            return [term[0] for term in terms]
        finally:
            session.close()

    def find_relevant_terms(self, question: str, terms_list: List[str]) -> List[str]:
        """Находит релевантные термины с помощью LLM"""
        # Ограничиваем количество терминов для промпта
        terms_str = "\n".join(terms_list[:500])  # Берем первые 500 для примера
        
        # ЗАМЕНА: используем invoke вместо run
        response = self.terms_chain.invoke({
            "question": question,
            "terms": terms_str
        })
        
        try:
            # Пытаемся распарсить JSON ответ
            return json.loads(response)
        except:
            # Если не JSON, ищем термины в текстовом ответе
            found_terms = []
            for term in terms_list:
                if term.lower() in response.lower():
                    found_terms.append(term)
            return found_terms[:5]  # Ограничиваем 5 терминами

    def search_documents_by_terms(self, terms: List[str], limit: int = 5) -> List[Tuple[Any, int]]:
        """Ищет документы по терминам"""
        session = self.Session()
        try:
            # Подсчет количества совпадающих терминов для каждого документа
            query = (
                session.query(
                    DocumentTerm.document_id,
                    func.count(DocumentTerm.term.distinct()).label('term_count')
                )
                .filter(DocumentTerm.term.in_(terms))
                .group_by(DocumentTerm.document_id)
                .order_by(func.count(DocumentTerm.term.distinct()).desc())
                .limit(limit)
            )
            
            return query.all()
        finally:
            session.close()

    def get_document_details(self, document_ids: List[str]) -> List[Dict]:
        """Получает детальную информацию о документах"""
        session = self.Session()
        try:
            documents = (
                session.query(Document)
                .filter(Document.id.in_(document_ids))
                .all()
            )
            
            result = []
            for doc in documents:
                result.append({
                    'id': str(doc.id),
                    'title': doc.title,
                    'pages_count': doc.pages_count,
                    'content_preview': doc.content_text[:400] + '...' if doc.content_text else ''
                })
            
            return result
        finally:
            session.close()

    def process_question(self, question: str) -> Dict[str, Any]:
        """Основной метод обработки вопроса"""
        logger.info(f"Starting to process question: {question}")
        # Шаг 0: Проверка на оператора
        if self.check_operator_request(question):
            logger.info("Question requires operator assistance")
            return {
                "needs_operator": True,
                "contacts": CONFIG["operator_contacts"],
                "relevant_terms": [],
                "documents": []
            }
        
        # Шаг 1: Поиск релевантных терминов
        all_terms = self.get_all_terms()
        relevant_terms = self.find_relevant_terms(question, all_terms)
        
        # Здесь должен быть шаг 2-3 (уточнение у пользователя)
        # Пропускаем по условию задачи
        
        # Шаг 4-5: Поиск документов
        if relevant_terms:
            document_matches = self.search_documents_by_terms(relevant_terms)
            document_ids = [str(doc[0]) for doc in document_matches]
            documents = self.get_document_details(document_ids)
            logger.info(f"Found {len(documents)} relevant documents")
        else:
            documents = []
            logger.info("No relevant documents found")
        
        result = {
            "needs_operator": False,
            "relevant_terms": relevant_terms,
            "documents": documents,
            "question": question
        }
        
        logger.info("Question processing completed successfully")
        return result

def main():
    parser = argparse.ArgumentParser(description='QA System for Database')
    parser.add_argument('--question', '-q', type=str, required=True, 
                       help='Question to process')
    parser.add_argument('--db-url', type=str, default=CONFIG['database_url'],
                       help='Database connection URL')
    parser.add_argument('--model', type=str, default=CONFIG['ollama_model'],
                       help='Ollama model to use')
    
    args = parser.parse_args()
    
    # Инициализация системы
    qa_system = DatabaseQA(args.db_url, args.model)
    
    # Обработка вопроса
    result = qa_system.process_question(args.question)
    
    # Вывод результатов
    if result['needs_operator']:
        print("Пожалуйста, обратитесь к оператору:")
        for contact in result['contacts']:
            print(f"  - {contact}")
    else:
        print(f"Вопрос: {result['question']}")
        print("\nРелевантные темы:")
        for term in result['relevant_terms']:
            print(f"  - {term}")
        
        print("\nНайденные документы:")
        for doc in result['documents']:
            print(f"  - {doc['title']} (страниц: {doc['pages_count']})")
            print(f"    Предпросмотр: {doc['content_preview']}")


if __name__ == "__main__":
    main()