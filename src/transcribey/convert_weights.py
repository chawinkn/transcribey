"""Convert a downloaded Hugging Face Whisper model to the CTranslate2 float16 model that
faster-whisper loads, without torch or transformers.

Run: python -m transcribey.convert_weights SRC DST
"""

import argparse
import json
import shutil
import struct
from pathlib import Path
from types import SimpleNamespace


def _tensors(folder):
    """Every tensor of the folder's safetensors files, mapped from disk."""
    import numpy as np

    dtypes = {"F32": np.float32, "F16": np.float16}
    out = {}
    for path in sorted(folder.glob("*.safetensors")):
        with open(path, "rb") as f:
            size = struct.unpack("<Q", f.read(8))[0]
            head = json.loads(f.read(size))
        data = np.memmap(path, np.uint8, "r", offset=8 + size)
        for name, t in head.items():
            if name != "__metadata__":
                start, end = t["data_offsets"]
                out[name] = data[start:end].view(dtypes[t["dtype"]]).reshape(t["shape"])
    return out


class _Module:
    """The tensors under a dotted name as attributes, which is how the converter reads a model."""

    def __init__(self, tensors, name):
        self._tensors, self._name = tensors, name

    def _has(self, name):
        return any(n.startswith(name + ".") for n in self._tensors)

    def __getattr__(self, key):
        import numpy as np

        name = f"{self._name}.{key}"
        if name in self._tensors:
            return np.asarray(self._tensors[name], np.float16)
        if not self._has(name):
            raise AttributeError(name)
        return _Module(self._tensors, name)

    def __iter__(self):
        i = 0
        while self._has(f"{self._name}.{i}"):
            yield _Module(self._tensors, f"{self._name}.{i}")
            i += 1


def convert(src, dst):
    """The model in the folder src, written to the folder dst."""
    from ctranslate2.converters import transformers

    # newer CTranslate2 versions write the class name into config.json
    class WhisperLoader(transformers.WhisperLoader):
        def set_linear(self, spec, module, *_):  # the inherited one needs the transformers package
            spec.weight = module.weight
            if hasattr(module, "bias"):
                spec.bias = module.bias

    src, dst = Path(src), Path(dst)

    def read(name):
        return json.loads((src / name).read_text("utf-8"))

    tensors = _tensors(src)
    # Whisper ties the output projection to the token embeddings, so no file has to hold it
    tensors.setdefault("proj_out.weight", tensors["model.decoder.embed_tokens.weight"])
    model = SimpleNamespace(
        config=SimpleNamespace(**read("config.json")),
        generation_config=SimpleNamespace(**read("generation_config.json")),
        model=_Module(tensors, "model"),
        proj_out=_Module(tensors, "proj_out"),
    )
    tokenizer = read("tokenizer.json")
    ids = {
        **tokenizer["model"]["vocab"],
        **{t["content"]: t["id"] for t in tokenizer["added_tokens"]},
    }
    spec = WhisperLoader()(model, SimpleNamespace(get_vocab=lambda: ids))
    spec.validate()
    spec.optimize(quantization="float16")
    dst.mkdir(parents=True, exist_ok=True)
    spec.save(str(dst))
    for name in ("tokenizer.json", "preprocessor_config.json"):
        shutil.copyfile(src / name, dst / name)


def main():
    ap = argparse.ArgumentParser(
        prog="python -m transcribey.convert_weights",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument("src", help="folder with the safetensors model")
    ap.add_argument("dst", help="folder for the converted model")
    args = ap.parse_args()
    convert(args.src, args.dst)


if __name__ == "__main__":
    main()
