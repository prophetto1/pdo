from __future__ import annotations

from app.routes import knowledge_bases, library
from app.stores.knowledge_bases_db import SqlAlchemyKnowledgeBaseStore
from app.stores.library_db import SqlAlchemyLibraryStore


KNOWLEDGE_BASE_METHODS = (
    "list_knowledge_bases",
    "create_knowledge_base",
    "get_knowledge_base_detail",
    "add_knowledge_base_document",
)


def test_library_route_module_does_not_own_knowledge_base_handlers():
    for handler_name in KNOWLEDGE_BASE_METHODS:
        assert not hasattr(library, handler_name)
        assert hasattr(knowledge_bases, handler_name)


def test_library_store_does_not_own_knowledge_base_methods():
    for method_name in KNOWLEDGE_BASE_METHODS:
        assert not hasattr(SqlAlchemyLibraryStore, method_name)
        assert hasattr(SqlAlchemyKnowledgeBaseStore, method_name)
