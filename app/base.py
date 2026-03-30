# app/base.py
from sqlalchemy.orm import declarative_base, sessionmaker
from sqlalchemy import create_engine
from typing import Optional

Base = declarative_base()


def get_engine(db_url: str, echo: bool = False):
    """Создаёт SQLAlchemy engine (лениво)."""
    return create_engine(db_url, echo=echo, future=True)


def make_session(db_url: str):
    """Возвращает Session (экземпляр sessionmaker()).
    Вызов: with make_session(url)() as session: ...  или s = make_session(url)
    """
    engine = get_engine(db_url)
    return sessionmaker(bind=engine, future=True)
