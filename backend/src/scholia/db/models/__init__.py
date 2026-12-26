"""Central ORM model registry importing all tables for clean Alembic metadata discovery."""

from scholia.db.models.document import (
    ChunkTopic,
    Document,
    DocumentChunk,
    PastQuestion,
    PastQuestionTopic,
    StoredFile,
)
from scholia.db.models.exam import Exam, SyllabusTopic
from scholia.db.models.operations import (
    AgentExecutionTrace,
    Job,
    LLMResponseCache,
    LLMUsageLog,
    SystemEmbeddingConfig,
)
from scholia.db.models.simulation import (
    QuestionCitation,
    Simulation,
    SimulationAnswer,
    SimulationQuestion,
)

__all__ = [
    "AgentExecutionTrace",
    "ChunkTopic",
    "Document",
    "DocumentChunk",
    "Exam",
    "Job",
    "LLMResponseCache",
    "LLMUsageLog",
    "PastQuestion",
    "PastQuestionTopic",
    "QuestionCitation",
    "Simulation",
    "SimulationAnswer",
    "SimulationQuestion",
    "StoredFile",
    "SyllabusTopic",
    "SystemEmbeddingConfig",
]
