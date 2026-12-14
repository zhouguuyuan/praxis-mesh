"""Offline ONNX: tiny synthetic graphs verify actual library connections, not BGE-M3 quality."""
import json
import math
from pathlib import Path
import socket
from types import SimpleNamespace

import pytest

from praxismesh.vectors import BGEM3ONNXEmbedder


@pytest.fixture
def placeholders(tmp_path):
    for name in ('config.json', 'tokenizer_config.json', 'special_tokens_map.json', 'tokenizer.json',
                 'onnx/model.onnx', 'onnx/model.onnx_data'):
        path = tmp_path / name
        path.parent.mkdir(exist_ok=True)
        path.write_text('fixture')
    return tmp_path


@pytest.mark.parametrize('options', [dict(batch_size=0), dict(batch_size=9), dict(batch_size=True),
                                     dict(threads=0), dict(threads=9), dict(threads=True)])
def test_onnx_budget_rejected_before_dependency_or_inference(placeholders, options):
    with pytest.raises(ValueError, match='from 1 to 8'):
        BGEM3ONNXEmbedder(placeholders, **options)


def test_onnx_missing_file_is_actionable(placeholders):
    (placeholders / 'onnx/model.onnx_data').unlink()
    with pytest.raises(FileNotFoundError, match='model.onnx_data'):
        BGEM3ONNXEmbedder(placeholders)


def test_onnx_model_file_cannot_escape_directory(placeholders, tmp_path_factory):
    outside = tmp_path_factory.mktemp('outside') / 'weights'
    outside.write_text('unrelated data')
    path = placeholders / 'onnx/model.onnx_data'
    path.unlink()
    path.symlink_to(outside)
    with pytest.raises(ValueError, match='selected directory'):
        BGEM3ONNXEmbedder(placeholders)
    assert outside.read_text() == 'unrelated data'


@pytest.fixture
def tiny_model(tmp_path):
    onnx = pytest.importorskip('onnx')
    np = pytest.importorskip('numpy')
    pytest.importorskip('fastembed')
    tokenizers = pytest.importorskip('tokenizers')
    root = tmp_path / 'tiny-model'
    (root / 'onnx').mkdir(parents=True)
    tokenizer = tokenizers.Tokenizer(tokenizers.models.WordLevel(
        {'[UNK]': 0, '[PAD]': 1, '[CLS]': 2, 'hello': 3, 'world': 4}, unk_token='[UNK]'))
    tokenizer.pre_tokenizer = tokenizers.pre_tokenizers.Whitespace()
    tokenizer.post_processor = tokenizers.processors.TemplateProcessing(
        single='[CLS] $A', pair='[CLS] $A $B', special_tokens=[('[CLS]', 2)])
    tokenizer.save(str(root / 'tokenizer.json'))
    (root / 'config.json').write_text(json.dumps({'model_type': 'xlm-roberta', 'pad_token_id': 1}))
    (root / 'tokenizer_config.json').write_text(json.dumps({'model_max_length': 32, 'pad_token': '[PAD]'}))
    (root / 'special_tokens_map.json').write_text(json.dumps({'pad_token': '[PAD]', 'unk_token': '[UNK]', 'cls_token': '[CLS]'}))
    weights = onnx.numpy_helper.from_array(np.linspace(0.001, 1, 1024, dtype=np.float32).reshape(1, 1, 1024), name='weights')
    axes = onnx.numpy_helper.from_array(np.array([2], dtype=np.int64), name='axes')
    graph = onnx.helper.make_graph([
        onnx.helper.make_node('Cast', ['input_ids'], ['float_ids'], to=onnx.TensorProto.FLOAT),
        onnx.helper.make_node('Unsqueeze', ['float_ids', 'axes'], ['expanded']),
        onnx.helper.make_node('Add', ['expanded', 'weights'], ['token_embeddings']),
    ], 'explicit-synthetic-fixture', [
        onnx.helper.make_tensor_value_info('input_ids', onnx.TensorProto.INT64, ['batch', 'sequence']),
        onnx.helper.make_tensor_value_info('attention_mask', onnx.TensorProto.INT64, ['batch', 'sequence']),
    ], [onnx.helper.make_tensor_value_info('token_embeddings', onnx.TensorProto.FLOAT, ['batch', 'sequence', 1024])],
        initializer=[weights, axes])
    model = onnx.helper.make_model(graph, opset_imports=[onnx.helper.make_opsetid('', 13)])
    model.ir_version = 10
    onnx.save_model(model, root / 'onnx/model.onnx', save_as_external_data=True,
                    all_tensors_to_one_file=True, location='model.onnx_data', size_threshold=1024)
    return root


def test_actual_fastembed_cpu_offline_cls_and_normalization(tiny_model, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError('Explicit local models must not access the network')
    monkeypatch.setattr(socket.socket, 'connect', forbidden)
    embedder = BGEM3ONNXEmbedder(tiny_model, threads=1, batch_size=1)
    vectors = embedder.encode(['hello world', 'world'])
    assert len(vectors) == 2 and all(len(row) == 1024 for row in vectors)
    assert all(math.isclose(sum(item * item for item in row), 1, rel_tol=1e-5) for row in vectors)
    # Synthetic CLS token ID is 2; compute independent per-dimension references, not semantic scores.
    expected = [2 + (0.001 + i * 0.999 / 1023) for i in range(1024)]
    length = math.sqrt(sum(item * item for item in expected))
    assert vectors[0] == pytest.approx([item / length for item in expected], rel=1e-5)
    assert vectors[1] == pytest.approx(vectors[0], rel=1e-5)
    assert embedder.model_id == 'BAAI/bge-m3:onnx:dense'


@pytest.mark.parametrize('location', ['../outside', '/tmp/outside', 'https://example.invalid/weights'])
def test_external_weight_reference_rejected_before_runtime(tiny_model, location, monkeypatch):
    import onnx
    from fastembed import TextEmbedding
    path = tiny_model / 'onnx/model.onnx'
    graph = onnx.load(path, load_external_data=False)
    next(item for item in graph.graph.initializer[0].external_data if item.key == 'location').value = location
    path.write_bytes(graph.SerializeToString())
    monkeypatch.setattr(TextEmbedding, '__init__', lambda *args, **kwargs: pytest.fail('Invalid graph paths must not initialize Runtime'))
    with pytest.raises(ValueError, match='external weights'):
        BGEM3ONNXEmbedder(tiny_model)


def test_nested_constant_external_path_is_checked(tiny_model):
    import onnx
    graph = onnx.load(tiny_model / 'onnx/model.onnx', load_external_data=False).graph
    tensor = onnx.TensorProto(name='unsafe-attribute', data_type=onnx.TensorProto.FLOAT, dims=[1])
    tensor.data_location = onnx.TensorProto.EXTERNAL
    tensor.external_data.add(key='location', value='../unrelated')
    graph.node.append(onnx.helper.make_node('Constant', [], ['unused'], value=tensor))
    with pytest.raises(ValueError, match='external weights'):
        BGEM3ONNXEmbedder._check_external_data(graph)


@pytest.mark.parametrize('texts', [[], [''], [' '], 'not-list', [None], ['x' * 64001]])
def test_onnx_encode_rejects_invalid_input_before_inference(texts):
    embedder = BGEM3ONNXEmbedder.__new__(BGEM3ONNXEmbedder)
    embedder.batch_size = 1
    embedder.model = SimpleNamespace(embed=lambda *args, **kwargs: pytest.fail('Invalid input must not infer'))
    with pytest.raises(ValueError, match='Embedding input'):
        embedder.encode(texts)
