# app/models.py
from datetime import datetime
import uuid
from sqlalchemy import (
    Column,
    Integer,
    String,
    DateTime,
    Text,
    ForeignKey,
    JSON,
    BigInteger,
    Numeric,
)
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import relationship

from app.base import Base


# -----------------------
# локальная metadata таблица (использует sqlite в ocr_title по умолчанию)
# -----------------------
class DocumentMeta(Base):
    __tablename__ = "document_meta"
    id = Column(Integer, primary_key=True)
    title = Column(String(1024), nullable=False)
    json_dir = Column(String(2048), nullable=False, unique=True)
    content_snippet = Column(String(4000), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)


# -----------------------
# основные модели для хранения в PostgreSQL (ocr_register)
# -----------------------
class Document(Base):
    __tablename__ = "documents"
    id = Column(PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    title = Column(Text, nullable=False)
    storage_path = Column(Text)
    checksum = Column(Text, unique=True)
    created_at = Column(DateTime(timezone=True), default=datetime.utcnow)
    pages_count = Column(Integer)
    content_text = Column(Text)
    raw_metadata = Column(JSON)
    processing_status = Column(Text, default="pending")

    pages = relationship("Page", back_populates="document", cascade="all, delete-orphan")


class Page(Base):
    __tablename__ = "pages"
    id = Column(PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    document_id = Column(PG_UUID(as_uuid=True), ForeignKey("documents.id"), nullable=False)
    page_number = Column(Integer, nullable=False)
    text = Column(Text)
    ocr_confidence = Column(Numeric)
    created_at = Column(DateTime(timezone=True), default=datetime.utcnow)

    document = relationship("Document", back_populates="pages")


class File(Base):
    __tablename__ = "files"
    id = Column(PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    document_id = Column(PG_UUID(as_uuid=True), ForeignKey("documents.id"), nullable=False)
    kind = Column(Text, nullable=False)
    page_number = Column(Integer)
    filename = Column(Text, nullable=False)
    storage_path = Column(Text, nullable=False)
    mime_type = Column(Text)
    size_bytes = Column(BigInteger)
    created_at = Column(DateTime(timezone=True), default=datetime.utcnow)

# -----------------------
# глобальная таблица всех терминов и per-document terms
# -----------------------
from sqlalchemy import Text, Integer, JSON 

class AllTerm(Base):
    __tablename__ = "all_terms"
    id = Column(PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    term = Column(Text, nullable=False, unique=True)   
    lemma = Column(Text, nullable=True)
    category = Column(Text, nullable=True)            
    total_frequency = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime(timezone=True), default=datetime.utcnow)


class DocumentTerm(Base):
    __tablename__ = "document_terms"
    id = Column(PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    document_id = Column(PG_UUID(as_uuid=True), ForeignKey("documents.id"), nullable=False)
    term = Column(Text, nullable=False)
    lemma = Column(Text, nullable=True)
    category = Column(Text, nullable=False)
    frequency = Column(Integer, nullable=False, default=1)
    contexts = Column(JSON, nullable=True)            
    list_of_occurrences = Column(JSON, nullable=False, default=list)  
    created_at = Column(DateTime(timezone=True), default=datetime.utcnow)


