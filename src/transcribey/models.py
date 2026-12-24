"""The speech models the app offers, and what this computer has of them."""

import os
from pathlib import Path


def _source(repo, revision, sums):
    """Where a download comes from; sums holds one "sha256  size  name" line per file."""
    lines = (line.split() for line in sums.strip().splitlines())
    files = {name: (int(size), sha256) for sha256, size, name in lines}
    return {"repo": repo, "revision": revision, "files": files}


MODELS = [
    {
        "name": "openthai",
        "title": "OpenThai 2.1",
        "note": "Thai, and writes English words in English. Most accurate for Thai.",
        "quality": "Excellent",
        "size": 1_620_000_000,
        "slow": True,
        "repo": "iapp/OpenThai2.1-ASR-Offline-20261212",
        "source": None,
    },
    {
        "name": "typhoon",
        "title": "Typhoon Large v3",
        "note": "Thai only. Slow on graphics cards with 6 GB.",
        "quality": "Good",
        "size": 3_090_000_000,
        "slow": True,
        "repo": "typhoon-ai/typhoon-whisper-large-v3",
        "source": None,
    },
    {
        "name": "pathumma",
        "title": "Pathumma Large v3",
        "note": "Thai only. Tuned for noisy audio.",
        "quality": "Good",
        "size": 3_090_000_000,
        "slow": True,
        "repo": "PogusTheWhisper/Pathumma-whisper-th-large-v3-natural-noise-finetuned",
        "source": None,
    },
    {
        "name": "large-v3",
        "title": "Whisper Large v3",
        "note": "About 100 languages. Most accurate general model.",
        "quality": "Very good",
        "slow": True,
        "default": "gpu",
        "source": _source(
            "Systran/faster-whisper-large-v3",
            "edaa852ec7e145841d8ffdb056a99866b5f0a478",
            """
    a9306624f5ec14270a014b647e5c316b6e03a662c369758d1b90697a7b0655b9  2394  config.json
    69f74147e3334731bc3a76048724833325d2ec74642fb52620eda87352e3d4f1  3087284237  model.bin
    7ccc62c6f2765af1f3b46c00c9b5894426835a05021c8b9c01eecb6dfb542711  340  preprocessor_config.json
    6d8cbd7cd0d8d5815e478dac67b85a26bbe77c1f5e0c6d76d1ce2abc0e5f21ca  2480617  tokenizer.json
    c69260f2ab26d659b7c398f9a2b2b48ed0df16c3b47d7326782fd9cba71690c1  1068114  vocabulary.json
            """,
        ),
    },
    {
        "name": "large-v3-turbo",
        "title": "Whisper Large v3 Turbo",
        "note": "About 100 languages. Faster than Large v3.",
        "quality": "Good",
        "slow": True,
        "source": _source(
            "mobiuslabsgmbh/faster-whisper-large-v3-turbo",
            "0a363e9161cbc7ed1431c9597a8ceaf0c4f78fcf",
            """
    b0253ea6c0d3bea6b1e19e91a02acfd3b53f4467362efcb5a3e6b16c9b3a9b7e  2263  config.json
    e76620f83d5f5b69efd3d87e3dc180c1bd21df9fbebacfd4335e5e1efcc018da  1617884929  model.bin
    7ccc62c6f2765af1f3b46c00c9b5894426835a05021c8b9c01eecb6dfb542711  340  preprocessor_config.json
    297b13372ac43916285644fb9687add3cc62ee2a1adb60da3dc25cc94c1871fd  2710337  tokenizer.json
    c69260f2ab26d659b7c398f9a2b2b48ed0df16c3b47d7326782fd9cba71690c1  1068114  vocabulary.json
            """,
        ),
    },
    {
        "name": "medium",
        "title": "Whisper Medium",
        "note": "About 100 languages. Slow without a graphics card.",
        "quality": "Fair",
        "slow": True,
        "source": _source(
            "Systran/faster-whisper-medium",
            "08e178d48790749d25932bbc082711ddcfdfbc4f",
            """
    3622a2ddc41ec0e0fd4e68c13c6830f03b90c38d89aaad184de02c8c642cf807  2257  config.json
    9b45e1009dcc4ab601eff815b61d80e60ce3fd8c74c1a14f4a282258286b51ae  1527906378  model.bin
    fb7b63191e9bb045082c79fd742a3106a12c99513ab30df4a0d47fa6cb6fd0ab  2203239  tokenizer.json
    34ce3fe1c5041027b3f8d42912270993f986dbc4bb34cf27f951e34a1e453913  459861  vocabulary.txt
            """,
        ),
    },
    {
        "name": "small",
        "title": "Whisper Small",
        "note": "Smallest download. Works without a graphics card.",
        "quality": "Basic",
        "default": "cpu",
        "source": _source(
            "Systran/faster-whisper-small",
            "536b0662742c02347bc0e980a01041f333bce120",
            """
    b55496ac7940a7ae47d2c01eab40edfd8701feec1229d9cce3b40014383fb828  2370  config.json
    3e305921506d8872816023e4c273e75d2419fb89b24da97b4fe7bce14170d671  483546902  model.bin
    fb7b63191e9bb045082c79fd742a3106a12c99513ab30df4a0d47fa6cb6fd0ab  2203239  tokenizer.json
    34ce3fe1c5041027b3f8d42912270993f986dbc4bb34cf27f951e34a1e453913  459861  vocabulary.txt
            """,
        ),
    },
]
for _model in MODELS:
    if _model["source"]:
        _model["size"] = sum(size for size, _ in _model["source"]["files"].values())
MODEL_INFO = {m["name"]: m for m in MODELS}
THAI_MODELS = {m["name"]: m["repo"] for m in MODELS if "repo" in m}
MODEL_FILES = (
    "model.bin",
    "config.json",
    "tokenizer.json",
    "preprocessor_config.json",
)  # what faster-whisper reads


def model_dir(data_dir, name):
    return Path(data_dir) / "models" / name


def folder_state(data_dir, name):
    """("installed" | "incomplete" | "missing", the files that are missing) of the model's folder
    in the data folder."""
    source = MODEL_INFO[name]["source"]
    files = tuple(source["files"]) if source else MODEL_FILES
    missing = [f for f in files if not (model_dir(data_dir, name) / f).exists()]
    state = (
        "installed" if not missing else "missing" if len(missing) == len(files) else "incomplete"
    )
    return state, missing


def cached_dir(source):
    """The folder in the Hugging Face cache, shared with other programs, that holds every file of
    the source, or None."""
    try:
        from huggingface_hub import try_to_load_from_cache

        found = [try_to_load_from_cache(source["repo"], file) for file in source["files"]]
        folders = {Path(f).parent for f in found}  # raises for a file that is not there
    except Exception:
        return None
    return folders.pop() if len(folders) == 1 else None


def load_dir(data_dir, name):
    """The folder a listed model loads from, or None when it is not on this computer."""
    if folder_state(data_dir, name)[0] == "installed":
        return model_dir(data_dir, name)
    return None if name in THAI_MODELS else cached_dir(MODEL_INFO[name]["source"])


def model_state(data_dir, name):
    """installed, incomplete or missing. A general model also counts when it is cached."""
    return "installed" if load_dir(data_dir, name) else folder_state(data_dir, name)[0]


def removable(data_dir, name):
    """Whether the model has a folder of its own inside the data folder."""
    folder = model_dir(data_dir, name)
    inside = folder.parent.resolve() == Path(data_dir).resolve() / "models"
    return inside and os.path.lexists(folder)


def model_catalog(data_dir):
    """Every model the app offers, with what this computer has of it."""
    out = []
    for m in MODELS:
        entry = {k: m[k] for k in ("name", "title", "note", "quality", "size")}
        entry.update(
            thai="repo" in m,
            slow=bool(m.get("slow")),
            state=model_state(data_dir, m["name"]),
            removable=removable(data_dir, m["name"]),
            downloadable=m["source"] is not None,
        )
        if m.get("default"):
            entry["default"] = m["default"]
        out.append(entry)
    return out
