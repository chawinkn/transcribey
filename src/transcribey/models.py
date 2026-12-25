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
        "slow": True,
        "repo": "iapp/OpenThai2.1-ASR-Offline-20261212",
        # characters of vocabulary the model takes before it garbles its text
        "vocabulary_max": 100,
        "terms": {
            "text": (
                "Free for commercial use only if your group earns USD 10 million a year or less."
            ),
            "url": "https://huggingface.co/chawinkn/thai-whisper-turbo-ct2/blob/main/LICENSE",
        },
        "source": _source(
            "chawinkn/thai-whisper-turbo-ct2",
            "a609641deb3f86f26576a5feb9a5fcdd72821060",
            """
    15addcf5cd86cc603d919446b9d67e0b64a460657b45cd017fd6faf61e72604a  13428  LICENSE
    62b5c8e3c34973958134f9bcddbf2bce324fe4c5633a6b7f516b212311940b5a  3413  NOTICE
    e4a880c46c1fe958c51c7de30a5f42578415c2acf107e122adec08b6cb121581  1468  config.json
    fa5bf0efbbf577cba707e8861500b5806d18c34074c9935568ace5ae4c1f888f  1617884929  model.bin
    02051956d42fbab481cba9b17d28c2019c5e15cefde01699a0253e75a130d648  316  preprocessor_config.json
    5c1bf30c9e716e1477bedef846b01be0013daecb89e9e3ef7ab89b23c178df1b  3930645  tokenizer.json
    c69260f2ab26d659b7c398f9a2b2b48ed0df16c3b47d7326782fd9cba71690c1  1068114  vocabulary.json
            """,
        ),
    },
    {
        "name": "typhoon",
        "title": "Typhoon Large v3",
        "note": "Thai only. Slow on graphics cards with 6 GB.",
        "quality": "Good",
        "size": 3_092_284_945,  # converted; the download is bigger
        "slow": True,
        "repo": "typhoon-ai/typhoon-whisper-large-v3",
        "vocabulary_max": 0,
        "convert": True,
        "terms": {
            "text": (
                "Downloads 6.2 GB, then converts it to 3.1 GB on this computer. "
                "By downloading, you accept the terms of its publisher."
            ),
            "url": "https://opentyphoon.ai/tac",
        },
        "source": _source(
            "typhoon-ai/typhoon-whisper-large-v3",
            "748e8a418697d5920e62bced10590072dce90da5",
            """
    f981dd6576ca8173526d62b24adb0f6876d373ff7f303074bc91183bcdefd765  1233  config.json
    77f60c25bef4e2222c512db8b552eb83cd357dbfa6bc70570b3097f3401eedb4  3040  generation_config.json
    a3367c3cf8e03b4ffe44bf87344aa3a6de76b0f49e68bd716f58c6e466173443  4993448880  model-00001-of-00002.safetensors
    0298e1257b3766b3a9a11bcaa13c778b755410f874ebadcf660aaf4f28b2ebed  1180663192  model-00002-of-00002.safetensors
    654cf18d3e163b948ceaf9766da56ce0b52de265d58673cf61c9376f126bd499  357  preprocessor_config.json
    5c1bf30c9e716e1477bedef846b01be0013daecb89e9e3ef7ab89b23c178df1b  3930645  tokenizer.json
            """,  # noqa: E501
        ),
    },
    {
        "name": "pathumma",
        "title": "Pathumma Large v3",
        "note": "Thai only. Tuned for noisy audio.",
        "quality": "Good",
        "slow": True,
        "repo": "PogusTheWhisper/Pathumma-whisper-th-large-v3-natural-noise-finetuned",
        "vocabulary_max": 100,
        "source": _source(
            "chawinkn/pathumma-large-v3-noise-ct2",
            "5e7effab3149ea854add8826d4d648f30109f319",
            """
    cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30  11358  LICENSE
    dbea55c449d5b59a198045b82e8e1228a76557905d704cf5e3b1d884c35e09f7  2457  config.json
    e1076ed6e8582d5137fa3170891bb6281ca497bd917dce354e7a9efa0c0933e7  3087286797  model.bin
    02051956d42fbab481cba9b17d28c2019c5e15cefde01699a0253e75a130d648  316  preprocessor_config.json
    095e97557a6e63dda81d6d4e36ed2e3f4493ad2747358e3cd2246aa164bc4da8  3930826  tokenizer.json
    dfd89a06a3701e0e2f856803d8e6714bbe82c68eff4c272ea67d8c2d3baa6690  1068125  vocabulary.json
            """,
        ),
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


def download_size(model):
    return sum(size for size, _ in model["source"]["files"].values())


for _model in MODELS:  # a size already there is that of a converted model
    _model.setdefault("size", download_size(_model))
MODEL_INFO = {m["name"]: m for m in MODELS}
THAI_MODELS = {m["name"]: m["repo"] for m in MODELS if "repo" in m}
MODEL_FILES = (
    "model.bin",
    "config.json",
    "tokenizer.json",
    "preprocessor_config.json",
)  # what faster-whisper reads


def listed_name(source):
    """The name of the listed model that loads from source, or None for one typed into the advanced
    box. A listed folder is a full path; in the Hugging Face cache, a general model's folder is
    named after its revision."""
    # "someone/small" typed into the box is a repository, not a folder of ours
    name = Path(source).name if Path(source).is_absolute() else source
    for m in MODELS:
        if name in (m["name"], m["source"]["revision"] if "repo" not in m else None):
            return m["name"]
    return None


def model_dir(data_dir, name):
    return Path(data_dir) / "models" / name


def folder_state(data_dir, name):
    """("installed" | "incomplete" | "missing", the files that are missing) of the model's folder
    in the data folder."""
    # a Thai folder made by convert_model or convert_weights holds only what faster-whisper reads
    files = MODEL_FILES if name in THAI_MODELS else tuple(MODEL_INFO[name]["source"]["files"])
    missing = [f for f in files if not (model_dir(data_dir, name) / f).exists()]
    state = (
        "installed" if not missing else "missing" if len(missing) == len(files) else "incomplete"
    )
    return state, missing


def cached_dir(source):
    """The folder in the Hugging Face cache, shared with other programs, that holds every file of
    the source, or None."""
    try:
        from huggingface_hub.constants import HF_HUB_CACHE

        if not Path(HF_HUB_CACHE, "models--" + source["repo"].replace("/", "--")).is_dir():
            return None
        # this import is slow, and the page asks for this at its start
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
        )
        if entry["removable"] and "repo" not in m:  # a delete leaves a copy in the shared cache
            entry["cached"] = bool(cached_dir(m["source"]))
        entry.update({k: m[k] for k in ("default", "terms", "vocabulary_max") if k in m})
        out.append(entry)
    return out
