import logging
import numpy as np
import faiss
from services.ollama_service import generate_embedding, chunk_text
from core.config import RAG_TOP_K

logger = logging.getLogger(__name__)

class VectorStore:
    def __init__(self, dimension: int = 768):
        self.dimension = dimension
        self.index = faiss.IndexFlatL2(dimension)
        self.chunks = []

    def add_texts(self, texts: list[str]):
        if not texts:
            return
        embeddings = [generate_embedding(t) for t in texts]
        embeddings_np = np.array(embeddings, dtype=np.float32)
        self.index.add(embeddings_np)
        self.chunks.extend(texts)

    def search(self, query: str, top_k: int = RAG_TOP_K) -> list[str]:
        if not self.chunks:
            return []
        query_emb = np.array([generate_embedding(query)], dtype=np.float32)
        distances, indices = self.index.search(query_emb, min(top_k, len(self.chunks)))
        results = []
        for idx in indices[0]:
            if 0 <= idx < len(self.chunks):
                results.append(self.chunks[idx])
        return results

def get_relevant_context(query: str, text: str) -> str:
    logger.info("Building FAISS index for document retrieval.")
    chunks = chunk_text(text)
    if not chunks:
        return ""
    
    try:
        sample_emb = generate_embedding(chunks[0])
        dim = len(sample_emb)
        store = VectorStore(dimension=dim)
        store.add_texts(chunks)
        relevant = store.search(query, top_k=RAG_TOP_K)
        return "\n\n".join(relevant)
    except Exception as e:
        logger.error(f"Vector search failed, using naive chunks: {e}")
        return "\n\n".join(chunks[:RAG_TOP_K])
