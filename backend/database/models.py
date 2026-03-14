from datetime import datetime
from sqlalchemy import Column, Integer, String, Text, DateTime
from database.db import Base

class Observation(Base):
    __tablename__ = "observations"

    id = Column(Integer, primary_key=True, index=True)
    timestamp = Column(DateTime, default=datetime.utcnow)
    language = Column(String(10), default="en")
    original_text = Column(Text, nullable=True)
    transcribed_text = Column(Text, nullable=True)
    document_context = Column(Text, nullable=True)
    ai_result = Column(Text, nullable=True)
    embedding = Column(Text, nullable=True)
