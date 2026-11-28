import asyncio
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient

from app import main
from app.parsers.code_parser import ParsedChunk, ParsedFile
from app.rag import embeddings
from app.rag import vector_store
from app.services import processing_service


def test_app_import_does_not_import_heavy_optional_runtimes():
    backend_dir = Path(__file__).resolve().parents[1]
    script = (
        "import sys; import app.main; "
        "assert not any(name in sys.modules for name in "
        "('torch', 'sentence_transformers', 'chromadb', 'firebase_admin', 'neo4j', "
        "'onnxruntime', 'tokenizers'))"
    )
    subprocess.run(
        [sys.executable, "-c", script],
        cwd=backend_dir,
        check=True,
        capture_output=True,
        text=True,
    )


def test_health_and_fastapi_startup_do_not_load_embedding_model(monkeypatch):
    monkeypatch.setattr(embeddings, "_model", None)
    monkeypatch.setattr(main, "create_tables", AsyncMock())

    with TestClient(main.app) as client:
        response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "healthy", "version": "1.0.0"}
    assert embeddings._model is None


def test_first_embedding_request_loads_and_reuses_one_model(monkeypatch):
    class EncodedVectors(list):
        def tolist(self):
            return list(self)

    class FakeModel:
        def __init__(self):
            self.calls = 0

        def encode(self, texts, **kwargs):
            self.calls += 1
            assert kwargs["batch_size"] == embeddings.EMBEDDING_BATCH_SIZE
            return EncodedVectors([[0.1, 0.2] for _ in texts])

    model = FakeModel()
    loads = 0

    def create_model():
        nonlocal loads
        loads += 1
        return model

    monkeypatch.setattr(embeddings, "_model", None)
    monkeypatch.setattr(embeddings, "_create_model", create_model)

    assert embeddings.generate_embeddings(["first"]) == [[0.1, 0.2]]
    assert embeddings.generate_embeddings(["second"]) == [[0.1, 0.2]]
    assert loads == 1
    assert model.calls == 2


def test_concurrent_embedding_requests_share_single_model_initialization(monkeypatch):
    model = object()
    barrier = threading.Barrier(8)
    count_lock = threading.Lock()
    loads = 0

    def create_model():
        nonlocal loads
        with count_lock:
            loads += 1
        time.sleep(0.02)
        return model

    monkeypatch.setattr(embeddings, "_model", None)
    monkeypatch.setattr(embeddings, "_create_model", create_model)

    def get_model_after_barrier():
        barrier.wait()
        return embeddings.get_model()

    with ThreadPoolExecutor(max_workers=8) as executor:
        models = list(executor.map(lambda _: get_model_after_barrier(), range(8)))

    assert loads == 1
    assert all(result is model for result in models)


def test_onnx_encoder_normalizes_vectors_and_processes_bounded_batches():
    import numpy as np

    class FakeEncoding:
        ids = [101, 102]
        attention_mask = [1, 1]
        type_ids = [0, 0]

    class FakeTokenizer:
        def encode_batch(self, texts):
            return [FakeEncoding() for _ in texts]

    class FakeSession:
        def __init__(self):
            self.batch_sizes = []

        def run(self, output_names, inputs):
            self.batch_sizes.append(len(inputs["input_ids"]))
            return [np.tile([[[3.0, 4.0], [3.0, 4.0]]], (len(inputs["input_ids"]), 1, 1))]

    model = embeddings._OnnxEmbeddingModel.__new__(embeddings._OnnxEmbeddingModel)
    model._np = np
    model._tokenizer = FakeTokenizer()
    model._session = FakeSession()
    model._input_names = {"input_ids", "attention_mask", "token_type_ids"}
    model._output_name = "last_hidden_state"
    model._encode_lock = threading.Lock()

    vectors = model.encode(
        ["one", "two", "three"],
        batch_size=2,
        show_progress_bar=False,
        convert_to_numpy=True,
        normalize_embeddings=True,
    )

    assert model._session.batch_sizes == [2, 1]
    assert np.allclose(vectors, [[0.6, 0.8]] * 3)


def test_incremental_vector_batches_reuse_collection_and_unique_ids(monkeypatch):
    class FakeCollection:
        def __init__(self):
            self.ids = []

        def add(self, *, ids, **kwargs):
            self.ids.extend(ids)

    class FakeClient:
        def __init__(self):
            self.collection = FakeCollection()
            self.deleted = 0
            self.created = 0
            self.fetched = 0

        def delete_collection(self, name):
            self.deleted += 1

        def create_collection(self, *, name, metadata):
            self.created += 1
            return self.collection

        def get_collection(self, name):
            self.fetched += 1
            return self.collection

    client = FakeClient()
    monkeypatch.setattr(vector_store, "_client", client)
    chunk = ParsedChunk(
        content="return 1",
        file_path="module.py",
        chunk_type="function",
        name="value",
        language="python",
        start_line=1,
        end_line=1,
    )

    vector_store.store_chunks("repo-id", [chunk], [[0.1]], reset_collection=True)
    vector_store.store_chunks(
        "repo-id",
        [chunk],
        [[0.1]],
        reset_collection=False,
        id_offset=1,
    )

    assert (client.deleted, client.created, client.fetched) == (1, 1, 1)
    assert len(set(client.collection.ids)) == 2


def test_repository_ingestion_embeds_and_stores_bounded_batches(monkeypatch):
    class FakeDatabase:
        def add(self, value):
            pass

        async def commit(self):
            pass

    embed_batch_sizes = []
    stored_batches = []

    def fake_parse_file(file_path, content):
        chunk = ParsedChunk(
            content=content,
            file_path=file_path,
            chunk_type="function",
            name="function",
            language="python",
            start_line=1,
            end_line=1,
        )
        return ParsedFile(file_path, "python", [chunk], [], [], [], content)

    def fake_generate_embeddings(texts):
        embed_batch_sizes.append(len(texts))
        return [[0.1] for _ in texts]

    def fake_store_chunks(repository_id, chunks, vectors, *, reset_collection, id_offset):
        stored_batches.append((len(chunks), reset_collection, id_offset))
        return len(chunks)

    monkeypatch.setattr(processing_service, "_update_repo_status", AsyncMock())
    monkeypatch.setattr(
        processing_service,
        "scan_files",
        lambda repo_dir: ((f"file-{index}.py", "code") for index in range(17)),
    )
    monkeypatch.setattr(processing_service, "parse_file", fake_parse_file)
    monkeypatch.setattr(processing_service, "generate_embeddings", fake_generate_embeddings)
    monkeypatch.setattr(processing_service, "store_chunks", fake_store_chunks)
    monkeypatch.setattr(processing_service, "store_file_relationships", lambda *args: False)
    monkeypatch.setattr(processing_service, "retrieve_chunks", lambda *args, **kwargs: [])
    monkeypatch.setattr(
        processing_service,
        "analyze_architecture",
        lambda chunks: '{"architecture_type":"test","summary":"test"}',
    )
    monkeypatch.setattr(processing_service, "cleanup_repo", lambda repository_id: None)

    asyncio.run(processing_service._run_pipeline(FakeDatabase(), "repo-id", Path("unused")))

    assert stored_batches == [(8, True, 0), (8, False, 8), (1, False, 16)]
    assert embed_batch_sizes == [8, 8, 1, 1]
