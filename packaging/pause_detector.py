"""The packaged app's stand-in for onnxruntime, which only ran faster-whisper's pause detector
(Silero VAD). PyInstaller runs this file as a runtime hook, so every process of the app gets it;
Python and Docker installs keep the real onnxruntime. packaging/check_media.py compares the two."""

import sys
import types


def weights(path):
    """The named float arrays of an ONNX file, read without the onnx package."""
    import numpy as np

    def fields(data):
        at = 0

        def varint():
            nonlocal at
            value = shift = 0
            while True:
                byte = data[at]
                at += 1
                value |= (byte & 0x7F) << shift
                shift += 7
                if byte < 0x80:
                    return value

        while at < len(data):
            key = varint()
            kind = key & 7
            if kind == 0:
                yield key >> 3, varint()
                continue
            size = varint() if kind == 2 else {1: 8, 5: 4}[kind]
            yield key >> 3, data[at : at + size]
            at += size

    with open(path, "rb") as file:
        graph = next(value for number, value in fields(memoryview(file.read())) if number == 7)
    found = {}
    for number, tensor in fields(graph):
        if number != 5:  # not an initializer
            continue
        dims, parts = [], {}
        for field, value in fields(tensor):
            if field == 1:
                # one dimension per field, or all of them packed into one
                dims += [value] if isinstance(value, int) else list(value)
            else:
                parts[field] = value
        if parts.get(2) == 1:  # float32
            raw = parts.get(9, parts.get(4))
            found[bytes(parts[8]).decode()] = np.frombuffer(raw, "<f4").reshape(dims)
    return found


class InferenceSession:
    """Silero VAD v6 as faster-whisper calls it: run(None, {"input", "h", "c"})."""

    def __init__(self, path, **_):
        w = weights(path)
        self.basis = w["encoder.feature_extractor.forward_basis_buffer"].reshape(258, 256).T
        self.convs = [
            (
                w[f"encoder.conv_layers.{i}.weight"],
                w[f"encoder.conv_layers.{i}.bias"],
                stride,
            )
            for i, stride in enumerate((1, 2, 2, 1))
        ]
        # ONNX keeps the gates in the order input, output, forget, cell
        self.w = w["onnx::LSTM_209"].reshape(512, 128)
        self.r = w["onnx::LSTM_210"].reshape(512, 128)
        bias = w["onnx::LSTM_211"].reshape(1024)
        self.bias = bias[:512] + bias[512:]
        self.out = w["decoder.conv1d.weight"].reshape(128)
        self.out_bias = w["decoder.conv1d.bias"]

    def run(self, _, feed):
        import numpy as np

        audio, h, c = feed["input"], feed["h"], feed["c"]
        n = len(audio)
        padded = np.pad(audio, ((0, 0), (128, 128)), "reflect")
        # short-time Fourier transform; the model drops the first of its five frames
        frames = np.stack([padded[:, at : at + 256] for at in range(128, 640, 128)], axis=1)
        spectrum = frames.reshape(-1, 256) @ self.basis
        x = np.sqrt(spectrum[:, :129] ** 2 + spectrum[:, 129:] ** 2)
        x = x.reshape(n, 4, 129)  # (windows, time, channels)
        for weight, bias, stride in self.convs:
            x = np.pad(x, ((0, 0), (1, 1), (0, 0)))
            x = np.concatenate([x[:, k : x.shape[1] - 2 + k : stride] for k in range(3)], axis=2)
            kernel = weight.transpose(2, 1, 0).reshape(-1, len(weight))  # (3 * in, out)
            # one large matrix product is much faster than one for each window
            y = x.reshape(-1, x.shape[2]) @ kernel + bias
            x = np.maximum(y, 0).reshape(n, x.shape[1], -1)

        # one LSTM step for each window, in order
        gates = x.reshape(n, 128) @ self.w.T + self.bias
        hidden, cell = h.reshape(128), c.reshape(128)
        states = np.empty((n, 128), np.float32)
        for t in range(n):
            g = gates[t] + self.r @ hidden
            s = 1 / (1 + np.exp(-g[:384]))
            cell = s[256:] * cell + s[:128] * np.tanh(g[384:])
            hidden = s[128:256] * np.tanh(cell)
            states[t] = hidden
        probabilities = 1 / (1 + np.exp(-(np.maximum(states, 0) @ self.out + self.out_bias)))
        return [probabilities, hidden.reshape(1, 1, 128), cell.reshape(1, 1, 128)]


def install():
    module = types.ModuleType("onnxruntime")
    module.SessionOptions = types.SimpleNamespace
    module.InferenceSession = InferenceSession
    sys.modules["onnxruntime"] = module


if getattr(sys, "frozen", False):
    install()
