"""EmbeddingEngine tests."""

import importlib.util
import os
from pathlib import Path
import shutil

import pytest
from evolvmem.embedding import EmbeddingEngine


def test_document_tail_inside_context_changes_embedding(test_config, monkeypatch):
    """llama-cpp embed truncates at n_batch, not at the advertised n_ctx."""
    import sys
    from types import SimpleNamespace

    class TokenWindowModel:
        def __init__(self, **kwargs):
            self.limit = min(kwargs['n_batch'], kwargs['n_ctx'])

        def embed(self, text):
            tokens = text.split()[:self.limit]
            return [float('TAIL' in tokens)] + [0.0] * (test_config.embedding_dim - 1)

        def close(self):
            pass

    monkeypatch.setitem(sys.modules, 'llama_cpp', SimpleNamespace(Llama=TokenWindowModel))
    monkeypatch.setattr(type(test_config), 'validate_runtime', lambda *a, **k: [])
    prefix = 'word ' * 100
    with EmbeddingEngine(test_config) as engine:
        assert engine.encode_document(prefix + 'TAIL') != engine.encode_document(prefix + 'OTHER')
        assert engine.encode_query(prefix + 'TAIL') != engine.encode_query(prefix + 'OTHER')


@pytest.fixture
def real_config(test_config):
    """Run the two previously disabled checks under the normal model opt-in."""
    if os.environ.get("EVOLVMEM_RUN_MODEL_TESTS") != "1":
        pytest.skip("set EVOLVMEM_RUN_MODEL_TESTS=1 and EVOLVMEM_TEST_MODEL to opt in")
    if importlib.util.find_spec("llama_cpp") is None:
        pytest.skip("llama-cpp-python is optional")
    model = Path(os.environ.get("EVOLVMEM_TEST_MODEL", "")).expanduser()
    assert model.is_file(), "EVOLVMEM_TEST_MODEL must point to the Nomic GGUF model"
    test_config.model_path.parent.mkdir(exist_ok=True)
    shutil.copyfile(model, test_config.model_path)
    return test_config


class TestEmbeddingEngine:
    def test_initialize_fails_gracefully_without_model(self, test_config):
        """Model file not found should raise a clear error."""
        engine = EmbeddingEngine(test_config)
        with pytest.raises(FileNotFoundError, match="Model file not found"):
            engine.initialize()

    def test_is_loaded_false_before_initialize(self, test_config):
        """is_loaded should be False before initialization."""
        engine = EmbeddingEngine(test_config)
        assert engine.is_loaded is False

    def test_dim_raises_before_initialize(self, test_config):
        """Accessing dim before initialization should raise RuntimeError."""
        engine = EmbeddingEngine(test_config)
        with pytest.raises(RuntimeError, match="not initialized"):
            _ = engine.dim

    def test_encode_raises_before_initialize(self, test_config):
        """Calling encode before initialization should raise RuntimeError."""
        engine = EmbeddingEngine(test_config)
        with pytest.raises(RuntimeError, match="not initialized"):
            engine.encode("hello")

    def test_encode_batch_raises_before_initialize(self, test_config):
        """Calling encode_batch before initialization should raise RuntimeError."""
        engine = EmbeddingEngine(test_config)
        with pytest.raises(RuntimeError, match="not initialized"):
            engine.encode_batch(["hello", "world"])

    def test_context_manager_raises_without_model(self, test_config):
        """Context manager should also raise FileNotFoundError when model is missing."""
        with pytest.raises(FileNotFoundError, match="Model file not found"):
            with EmbeddingEngine(test_config) as engine:
                pass

    def test_close_before_initialize_is_safe(self, test_config):
        """Calling close before initialization should be safe (no-op)."""
        engine = EmbeddingEngine(test_config)
        engine.close()  # should not raise
        assert engine.is_loaded is False

    # ---- Tests below require a real GGUF model + llama-cpp-python ----

    def test_embedding_shape_matches_config(self, real_config):
        """Requires real GGUF model; verifies interface signature."""
        engine = EmbeddingEngine(real_config)
        engine.initialize()
        try:
            vec = engine.encode("test text")
            assert len(vec) == real_config.embedding_dim
            assert all(isinstance(v, float) for v in vec)
        finally:
            engine.close()

    def test_batch_encode_same_as_single(self, real_config):
        """Batch encode results should match single encode results."""
        engine = EmbeddingEngine(real_config)
        engine.initialize()
        try:
            texts = ["hello", "world"]
            batched = engine.encode_batch(texts)
            single = [engine.encode(t) for t in texts]
            assert len(batched) == len(single)
            for b, s in zip(batched, single):
                assert b == s
        finally:
            engine.close()
