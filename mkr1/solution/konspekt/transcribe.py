"""Крок 1: аудіо → сегменти тексту з таймкодами.

Бекенди:
  * mlx           — mlx-whisper на Apple Silicon (GPU Mac), модель whisper-large-v3-turbo;
  * faster-whisper — CTranslate2 на CPU/CUDA (Windows, Linux, Intel Mac);
  * готові субтитри — .vtt / .srt / .txt (наприклад, автосубтитри Google Meet чи Zoom), без розпізнавання.
"""
from __future__ import annotations

import json
import platform
import re
import time
from dataclasses import asdict, dataclass
from pathlib import Path

AUDIO_EXT = {".m4a", ".mp3", ".wav", ".ogg", ".opus", ".flac", ".webm", ".mp4", ".mkv", ".aac"}
TEXT_EXT = {".vtt", ".srt", ".txt"}

# Поріг впевненості Whisper: сегменти з низьким середнім log-prob або «зацикленим» текстом
# позначаємо для ручної перевірки (типові галюцинації Whisper на тиші та шумі).
LOW_LOGPROB = -1.0
HIGH_COMPRESSION = 2.4


@dataclass
class Segment:
    start: float
    end: float
    text: str
    low_conf: bool = False


@dataclass
class Transcript:
    segments: list[Segment]
    duration_sec: float
    backend: str
    model: str
    seconds: float  # скільки тривало розпізнавання

    @property
    def text(self) -> str:
        return " ".join(s.text for s in self.segments)

    @property
    def low_conf_count(self) -> int:
        return sum(s.low_conf for s in self.segments)

    def save(self, path: Path) -> None:
        data = asdict(self)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")

    @classmethod
    def load(cls, path: Path) -> "Transcript":
        data = json.loads(path.read_text(encoding="utf-8"))
        data["segments"] = [Segment(**s) for s in data["segments"]]
        return cls(**data)


def fmt_ts(sec: float) -> str:
    sec = int(round(sec))
    return f"{sec // 3600:02d}:{sec % 3600 // 60:02d}:{sec % 60:02d}"


def default_backend() -> str:
    if platform.system() == "Darwin" and platform.machine() == "arm64":
        return "mlx"
    return "faster-whisper"


def _is_low_conf(avg_logprob: float | None, compression_ratio: float | None) -> bool:
    return (avg_logprob is not None and avg_logprob < LOW_LOGPROB) or (
        compression_ratio is not None and compression_ratio > HIGH_COMPRESSION
    )


def transcribe(path: Path, backend: str | None = None, model: str | None = None,
               initial_prompt: str | None = None, language: str = "uk") -> Transcript:
    ext = path.suffix.lower()
    if ext in TEXT_EXT:
        return load_subtitles(path)
    if ext not in AUDIO_EXT:
        raise ValueError(f"Невідомий формат файлу {ext}. Підтримуються: {sorted(AUDIO_EXT | TEXT_EXT)}")
    backend = backend or default_backend()
    t0 = time.perf_counter()
    if backend == "mlx":
        segments, duration, model = _mlx(path, model, initial_prompt, language)
    elif backend == "faster-whisper":
        segments, duration, model = _faster(path, model, initial_prompt, language)
    else:
        raise ValueError(f"Невідомий бекенд розпізнавання: {backend}")
    return Transcript(segments, duration, backend, model, time.perf_counter() - t0)


def _mlx(path, model, initial_prompt, language):
    try:
        import mlx_whisper  # type: ignore
    except ImportError as e:
        raise RuntimeError("Не встановлено mlx-whisper: pip install -r requirements.txt") from e
    model = model or "mlx-community/whisper-large-v3-turbo"
    res = mlx_whisper.transcribe(
        str(path), path_or_hf_repo=model, language=language,
        initial_prompt=initial_prompt, condition_on_previous_text=False, verbose=None,
    )
    segs = [
        Segment(s["start"], s["end"], s["text"].strip(),
                _is_low_conf(s.get("avg_logprob"), s.get("compression_ratio")))
        for s in res["segments"] if s["text"].strip()
    ]
    duration = segs[-1].end if segs else 0.0
    return segs, duration, model


def _faster(path, model, initial_prompt, language):
    try:
        from faster_whisper import WhisperModel  # type: ignore
    except ImportError as e:
        raise RuntimeError("Не встановлено faster-whisper: pip install -r requirements.txt") from e
    model = model or "large-v3-turbo"
    wm = WhisperModel(model, device="auto", compute_type="int8")
    it, info = wm.transcribe(
        str(path), language=language, initial_prompt=initial_prompt,
        vad_filter=True, condition_on_previous_text=False,
    )
    segs = [Segment(s.start, s.end, s.text.strip(), _is_low_conf(s.avg_logprob, s.compression_ratio))
            for s in it if s.text.strip()]
    return segs, float(info.duration), model


_TS = re.compile(r"(?:(\d+):)?(\d{1,2}):(\d{2})[.,](\d{1,3})")


def _ts_to_sec(m: re.Match) -> float:
    h, mi, s, ms = m.groups()
    return int(h or 0) * 3600 + int(mi) * 60 + int(s) + int(ms.ljust(3, "0")) / 1000


def load_subtitles(path: Path) -> Transcript:
    """Розбирає .vtt/.srt (з таймкодами) або простий .txt (таймкоди оцінюємо за 140 слів/хв)."""
    raw = path.read_text(encoding="utf-8-sig")
    segs: list[Segment] = []
    if path.suffix.lower() == ".txt":
        t = 0.0
        for para in [p.strip() for p in re.split(r"\n\s*\n|\n", raw) if p.strip()]:
            dur = len(para.split()) / 140 * 60
            segs.append(Segment(t, t + dur, para))
            t += dur
    else:
        for block in re.split(r"\n\s*\n", raw.replace("\r\n", "\n")):
            lines = [l for l in block.strip().split("\n") if l.strip()]
            for i, line in enumerate(lines):
                if "-->" in line:
                    a, b = line.split("-->")[:2]
                    ma, mb = _TS.search(a), _TS.search(b)
                    if not (ma and mb):
                        break
                    text = " ".join(lines[i + 1:])
                    text = re.sub(r"<[^>]+>", "", text).strip()  # теги WebVTT
                    if text:
                        segs.append(Segment(_ts_to_sec(ma), _ts_to_sec(mb), text))
                    break
    if not segs:
        raise ValueError(f"У файлі {path.name} не знайдено тексту субтитрів")
    return Transcript(segs, segs[-1].end, "subtitles", path.suffix.lower().lstrip("."), 0.0)
