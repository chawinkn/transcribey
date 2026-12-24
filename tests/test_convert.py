import json
import struct
import tempfile
import unittest
from pathlib import Path

import numpy as np

from transcribey import convert_weights

WIDTH, HEADS, MELS = 8, 2, 80
SPECIAL = [
    "<|endoftext|>",
    "<|startoftranscript|>",
    "<|th|>",
    "<|transcribe|>",
    "<|startofprev|>",
    "<|notimestamps|>",
]


def _safetensors(path, tensors):
    head, body = {}, b""
    for name, x in tensors.items():
        data = x.tobytes()
        dtype = "F16" if x.dtype == np.float16 else "F32"
        head[name] = {
            "dtype": dtype,
            "shape": x.shape,
            "data_offsets": [len(body), len(body) + len(data)],
        }
        body += data
    text = json.dumps(head).encode()
    path.write_bytes(struct.pack("<Q", len(text)) + text + body)


def tiny_whisper(folder):
    """A one-layer Whisper of random weights, in the files a publisher ships. Returns the
    weights."""
    folder.mkdir(parents=True, exist_ok=True)
    words = ["a", "b", "c"]
    vocab = len(words) + len(SPECIAL) + 2  # two timestamps
    rng, tensors = np.random.default_rng(0), {}

    def add(name, *shape, bias=None, dtype=np.float32):
        tensors[f"model.{name}.weight"] = rng.random(shape, dtype=np.float32).astype(dtype)
        if bias:
            tensors[f"model.{name}.bias"] = rng.random(bias, dtype=np.float32).astype(dtype)

    def norm(name):
        add(name, WIDTH, bias=WIDTH)

    def attention(name):
        for part in ("q_proj", "k_proj", "v_proj", "out_proj"):
            add(f"{name}.{part}", WIDTH, WIDTH, bias=None if part == "k_proj" else WIDTH)

    add("encoder.conv1", WIDTH, MELS, 3, bias=WIDTH, dtype=np.float16)
    add("encoder.conv2", WIDTH, WIDTH, 3, bias=WIDTH)
    add("encoder.embed_positions", 1500, WIDTH)
    add("decoder.embed_positions", 448, WIDTH)
    add("decoder.embed_tokens", vocab, WIDTH)
    for side in ("encoder", "decoder"):
        layer = f"{side}.layers.0"
        attention(f"{layer}.self_attn")
        norm(f"{layer}.self_attn_layer_norm")
        add(f"{layer}.fc1", WIDTH * 4, WIDTH, bias=WIDTH * 4)
        add(f"{layer}.fc2", WIDTH, WIDTH * 4, bias=WIDTH)
        norm(f"{layer}.final_layer_norm")
        norm(f"{side}.layer_norm")
    attention("decoder.layers.0.encoder_attn")
    norm("decoder.layers.0.encoder_attn_layer_norm")
    _safetensors(folder / "model.safetensors", tensors)

    ids = {token: len(words) + i for i, token in enumerate(SPECIAL)}
    config = {
        "d_model": WIDTH,
        "encoder_layers": 1,
        "decoder_layers": 1,
        "encoder_attention_heads": HEADS,
        "decoder_attention_heads": HEADS,
        "activation_function": "gelu",
        "normalize_before": True,
        "vocab_size": vocab,
        "decoder_start_token_id": ids["<|startoftranscript|>"],
    }
    generation = {
        "suppress_tokens": [],
        "begin_suppress_tokens": [],
        "lang_to_id": {"<|th|>": ids["<|th|>"]},
    }
    tokenizer = {
        "model": {"vocab": {w: i for i, w in enumerate(words)}},
        "added_tokens": [{"content": t, "id": i} for t, i in ids.items()],
    }
    for name, value in (
        ("config.json", config),
        ("generation_config.json", generation),
        ("tokenizer.json", tokenizer),
        ("preprocessor_config.json", {"feature_size": MELS}),
    ):
        (folder / name).write_text(json.dumps(value), "utf-8")
    return tensors


class ConvertWeightsTest(unittest.TestCase):
    def test_the_converted_model_loads(self):
        import ctranslate2

        with tempfile.TemporaryDirectory() as tmp:
            src, dst = Path(tmp) / "src", Path(tmp) / "dst"
            tensors = tiny_whisper(src)
            read = convert_weights._tensors(src)
            self.assertEqual(set(read), set(tensors))
            for name, x in tensors.items():
                np.testing.assert_array_equal(read[name], x, name)
            del read  # a mapped file cannot be deleted on Windows
            convert_weights.convert(src, dst)
            model = ctranslate2.models.Whisper(str(dst), device="cpu")
            self.assertEqual(model.n_mels, MELS)
            self.assertEqual(
                (dst / "tokenizer.json").read_bytes(), (src / "tokenizer.json").read_bytes()
            )
            del model  # Windows cannot delete the files a loaded model holds


if __name__ == "__main__":
    unittest.main()
