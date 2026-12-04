# Mumakkin meetings lab: measure local Arabic transcription engines (Vosk, Whisper, Cohere) on your own computer.
# The recordings never leave it; only the engines' models are downloaded once.
#
# Two passes over the "samples" folder:
#  1. A recording WITHOUT a same-name .txt: a clip is cut from it (LAB_CLIP_START minutes in, LAB_CLIP_MINUTES long,
#     both given by run.bat), saved as "<name>.clip.wav" so you can listen to it, and Vosk's draft is written to
#     "<name>.clip.vosk.txt", one line per phrase. Listen to the clip, correct the draft into exactly what was said,
#     and save it as "<name>.clip.txt" (UTF-8). Correct by listening, not by reading: a draft left as is scores 0%.
#     Every engine in LAB_ENGINES writes its own draft of the same clip: "<name>.clip.<engine>.txt".
#     The "minutes" engine filters silence, tells speakers apart and orders the text: "<name>.clip.minutes.txt".
#  2. A recording WITH a same-name .txt (a clip you corrected, or a recording you transcribed yourself): transcribed
#     again and its word error rate saved to results.txt, with how fast this computer transcribes.
import json, os, re, subprocess, sys, time, wave
from pathlib import Path

import imageio_ffmpeg
from vosk import KaldiRecognizer, Model, SetLogLevel

HERE = Path(__file__).resolve().parent
SAMPLES = HERE / "samples"
MODEL = HERE / "model"
AUDIO = {".wav", ".m4a", ".mp3", ".ogg", ".aac", ".opus", ".mp4", ".webm", ".mkv"}
FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()


def text_setting(name):
    v = os.environ.get(name, "").strip()
    if not v:
        sys.exit(f"Missing setting {name} (set it in run.bat).")
    return v


def setting(name):
    return float(text_setting(name))


TIMES = HERE / "lab-timings.json"


def timings():
    try:
        return json.loads(TIMES.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def note_time(key, secs, took):
    t = timings()
    t[key] = [secs, took]
    TIMES.write_text(json.dumps(t, ensure_ascii=False), encoding="utf-8")


_whisper = None


def whisper_transcribe(wav_path):
    """Phrases, audio seconds and seconds taken, with Whisper (faster-whisper, on this computer's processor)."""
    global _whisper
    from faster_whisper import WhisperModel
    if _whisper is None:
        name = text_setting("LAB_WHISPER_MODEL")
        print(f"   loading Whisper {name} (first time: downloads the model into this folder) ...")
        _whisper = WhisperModel(name, device="cpu", compute_type=text_setting("LAB_WHISPER_COMPUTE"),
                                download_root=str(HERE / "whisper"))
    # hand Whisper the samples (16 kHz mono) instead of the file: its own decoder depends on the PyAV version installed
    import numpy as np
    with wave.open(str(wav_path), "rb") as w:
        audio = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
    t0 = time.time()
    segments, info = _whisper.transcribe(audio, language="ar", vad_filter=True)
    phrases = [s.text.strip() for s in segments if s.text.strip()]
    return phrases, info.duration, time.time() - t0


def norm(t):
    t = re.sub(r"[ً-ْـ]", "", t)  # diacritics and tatweel
    t = re.sub(r"[إأآ]", "ا", t).replace("ى", "ي").replace("ة", "ه")
    # hesitation sounds (LAB_HESITATIONS) are not words of the minutes: dropped on both sides
    return [w for w in re.sub(r"[^\w\s]", " ", t).split() if w not in hesitations(normal=True)]


def wer(ref, hyp):
    r, h = norm(ref), norm(hyp)
    d = list(range(len(h) + 1))
    for i in range(1, len(r) + 1):
        p, d[0] = d[0], i
        for j in range(1, len(h) + 1):
            p, d[j] = d[j], min(d[j] + 1, d[j - 1] + 1, p + (r[i - 1] != h[j - 1]))
    return len(r), 100 * d[len(h)] / max(1, len(r))


def to_wav(src, dst, start=None, minutes=None):
    cmd = [FFMPEG, "-loglevel", "error", "-y"]
    if start is not None:
        cmd += ["-ss", str(start * 60)]
    cmd += ["-i", str(src)]
    if minutes is not None:
        cmd += ["-t", str(minutes * 60)]
    subprocess.run(cmd + ["-vn", "-ar", "16000", "-ac", "1", "-sample_fmt", "s16", str(dst)], check=True)


def level_db(wav_path):
    """Average loudness of a 16-bit wav in dBFS: tells silence apart from speech Vosk did not recognise."""
    import array, math
    with wave.open(str(wav_path), "rb") as w:
        s = array.array("h", w.readframes(w.getnframes()))
    if not s:
        return float("-inf")
    rms = math.sqrt(sum(x * x for x in s[::16]) / len(s[::16]))
    return 20 * math.log10(max(rms, 1) / 32768)


def transcribe(model, wav_path):
    """Phrases, audio seconds, and the seconds this computer took."""
    t0 = time.time()
    with wave.open(str(wav_path), "rb") as w:
        rec = KaldiRecognizer(model, w.getframerate())
        out, seconds = [], w.getnframes() / w.getframerate()
        while True:
            data = w.readframes(8000)
            if not data:
                break
            if rec.AcceptWaveform(data):
                out.append(json.loads(rec.Result()).get("text", ""))
        out.append(json.loads(rec.FinalResult()).get("text", ""))
    return [t for t in out if t], seconds, time.time() - t0


_cohere = None


def read_wav(wav_path):
    import numpy as np
    with wave.open(str(wav_path), "rb") as w:
        return np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0


def cohere_texts(pieces):
    """One text per audio piece (16 kHz mono arrays), with Cohere Transcribe Arabic on this computer's processor."""
    global _cohere
    import torch
    from transformers import AutoProcessor, CohereAsrForConditionalGeneration
    if _cohere is None:
        name = text_setting("LAB_COHERE_MODEL")
        print(f"   loading {name} (first time: downloads the model into this folder) ...")
        cache = str(HERE / "cohere")
        processor = AutoProcessor.from_pretrained(name, cache_dir=cache)
        model = CohereAsrForConditionalGeneration.from_pretrained(
            name, cache_dir=cache, dtype=getattr(torch, text_setting("LAB_COHERE_DTYPE")))
        model.eval()
        _cohere = (processor, model)
    processor, model = _cohere
    size, out_texts = int(setting("LAB_COHERE_BATCH")), []
    for k in range(0, len(pieces), size):
        batch = pieces[k:k + size]
        inputs = processor(audio=batch if len(batch) > 1 else batch[0], sampling_rate=16000,
                           return_tensors="pt", language="ar")
        chunks = inputs.get("audio_chunk_index")
        inputs = inputs.to(model.device, dtype=model.dtype)
        with torch.inference_mode():
            out = model.generate(**inputs, max_new_tokens=int(setting("LAB_COHERE_MAX_TOKENS")))
        texts = processor.decode(out, skip_special_tokens=True, audio_chunk_index=chunks, language="ar")
        out_texts += texts if isinstance(texts, list) else [texts]
    return out_texts


def phrases_of(text):
    return [p.strip() for p in re.split(r"(?<=[.؟?!،])\s+", text) if p.strip()]


def cohere_transcribe(wav_path):
    """Phrases, audio seconds and seconds taken, Cohere on the whole clip (no silence filter)."""
    audio = read_wav(wav_path)
    t0 = time.time()
    text = cohere_texts([audio])[0]
    return phrases_of(text), len(audio) / 16000, time.time() - t0


# ---- silence filter + speakers + ordered text ("minutes" draft) -------------------------------------------------

def opt_int(name):
    v = os.environ.get(name, "").strip()
    return int(v) if v else None


def speech_spans(audio):
    """Seconds (start, end) that hold speech, by the Silero voice-activity model shipped with faster-whisper."""
    from faster_whisper.vad import VadOptions, get_speech_timestamps
    opts = VadOptions(threshold=setting("LAB_VAD_THRESHOLD"),
                      min_silence_duration_ms=int(setting("LAB_VAD_MIN_SILENCE_MS")),
                      speech_pad_ms=int(setting("LAB_VAD_PAD_MS")))
    return [(t["start"] / 16000, t["end"] / 16000) for t in get_speech_timestamps(audio, opts)]


_diar = None


def speaker_turns(audio):
    """(start, end, speaker) in seconds, one speaker at a time, by pyannote (on this computer)."""
    global _diar
    import torch
    from pyannote.audio import Pipeline
    if _diar is None:
        name = text_setting("LAB_DIAR_MODEL")
        print(f"   loading {name} (first time: downloads the model) ...")
        _diar = Pipeline.from_pretrained(name, cache_dir=str(HERE / "pyannote"))
    kw = {k: v for k, v in (("min_speakers", opt_int("LAB_DIAR_MIN_SPEAKERS")),
                            ("max_speakers", opt_int("LAB_DIAR_MAX_SPEAKERS"))) if v}
    out = _diar({"waveform": torch.from_numpy(audio)[None], "sample_rate": 16000}, **kw)
    ann = getattr(out, "exclusive_speaker_diarization", None) or getattr(out, "speaker_diarization", out)
    return sorted((seg.start, seg.end, spk) for seg, _, spk in ann.itertracks(yield_label=True))


def turns_with_speech(turns, spans):
    """Speaker turns cut to the speech the silence filter kept; short bits dropped, same-speaker neighbours joined."""
    least, gap = setting("LAB_TURN_MIN_SEC"), setting("LAB_TURN_MERGE_GAP_SEC")
    cut = []
    for a, b, spk in turns:
        for s, e in spans:
            lo, hi = max(a, s), min(b, e)
            if hi - lo >= least:
                cut.append([lo, hi, spk])
    cut.sort()
    joined = []
    for t in cut:
        if joined and joined[-1][2] == t[2] and t[0] - joined[-1][1] <= gap:
            joined[-1][1] = max(joined[-1][1], t[1])
        else:
            joined.append(t)
    return joined


def flag(name):
    return text_setting(name).lower() in ("1", "true", "yes")


def hesitations(normal=False):
    words = [w.strip() for w in text_setting("LAB_HESITATIONS").split(",") if w.strip()]
    if not normal:
        return set(words)
    out = set()
    for w in words:
        w = re.sub(r"[ً-ْـ]", "", w)
        w = re.sub(r"[إأآ]", "ا", w).replace("ى", "ي").replace("ة", "ه")
        out.update(re.sub(r"[^\w\s]", " ", w).split())
    return out


def tidy(text):
    """Ordered text by the LAB_DROP_* switches and LAB_HESITATIONS; nothing is reworded."""
    if flag("LAB_DROP_TAGS"):
        text = re.sub(r"\[[^\]]*\]", " ", text)
    if flag("LAB_DROP_LINKS"):
        text = re.sub(r"\S*(www\.|https?://)\S*|\S+\.[a-z]{2,}(\.[a-z]{2,})*\S*", " ", text)
    drop = hesitations()
    words = [w for w in text.split() if w.strip("،,.؟?!") not in drop]
    kept = []
    for w in words:
        if not (flag("LAB_DROP_REPEATS") and kept and w.strip("،,.") == kept[-1].strip("،,.")):
            kept.append(w)
    return re.sub(r"\s+([،,.؟?!])", r"\1", " ".join(kept)).strip()


def clock(sec):
    sec = int(sec)
    return f"{sec // 3600:02d}:{sec // 60 % 60:02d}:{sec % 60:02d}" if sec >= 3600 else f"{sec // 60:02d}:{sec % 60:02d}"


def minutes_draft(wav_path):
    """Phrases, audio seconds and seconds taken; also writes "<clip>.minutes.txt": who spoke when, in order."""
    audio = read_wav(wav_path)
    t0 = time.time()
    spans = speech_spans(audio)
    turns = turns_with_speech(speaker_turns(audio), spans)
    texts = cohere_texts([audio[int(a * 16000):int(b * 16000)] for a, b, _ in turns])
    names, rows, plain = {}, [], []
    start = timings().get(f"{Path(wav_path).name}#start", [0])[0] * 60
    for (a, b, spk), text in zip(turns, texts):
        text = tidy(text)
        if not text:
            continue
        who = names.setdefault(spk, f"{text_setting('LAB_SPEAKER_LABEL')} {len(names) + 1}")
        if rows and rows[-1][1] == who:
            rows[-1][2] += " " + text
        else:
            rows.append([a, who, text])
        plain.append(text)
    if is_clip(Path(wav_path)):
        out = Path(wav_path).with_suffix(".speakers.txt")
        head = [f"{text_setting('LAB_DRAFT_TITLE')} — {Path(wav_path).name}", ", ".join(names.values()),
                f"{sum(b - a for a, b in spans) / 60:.1f} / {len(audio) / 16000 / 60:.1f} min", ""]
        out.write_text("\n".join(head + [f"[{clock(start + a)}] {who}: {text}\n" for a, who, text in rows]),
                       encoding="utf-8")
        print(f"   {len(names)} speaker(s), {len(rows)} turn(s) -> {out.name}")
    return phrases_of(" ".join(plain)), len(audio) / 16000, time.time() - t0


def engine_transcribe(engine, model, wav_path):
    if engine == "vosk":
        return transcribe(model, wav_path)
    if engine == "whisper":
        return whisper_transcribe(wav_path)
    if engine == "cohere":
        return cohere_transcribe(wav_path)
    if engine == "minutes":
        return minutes_draft(wav_path)
    sys.exit(f"Unknown engine {engine} in LAB_ENGINES (vosk, whisper, cohere, minutes).")


def is_clip(p):
    return p.stem.endswith(".clip")


def main():
    SetLogLevel(-1)
    SAMPLES.mkdir(exist_ok=True)
    audio = [a for a in sorted(SAMPLES.iterdir()) if a.suffix.lower() in AUDIO]
    if not audio:
        print(f"Put recordings in: {SAMPLES}")
        return 1
    model = Model(str(MODEL))

    # pass 1: drafts to correct
    start, minutes = setting("LAB_CLIP_START"), setting("LAB_CLIP_MINUTES")
    tries = int(setting("LAB_CLIP_TRIES"))
    for a in audio:
        if is_clip(a) or a.with_suffix(".txt").exists():
            continue
        clip = SAMPLES / f"{a.stem}.clip.wav"
        draft = SAMPLES / f"{a.stem}.clip.vosk.txt"
        if draft.exists() and draft.stat().st_size > 0:
            continue
        # a window where nothing was recognised (silence, a break) is replaced by the next one
        draft.unlink(missing_ok=True)
        clip.unlink(missing_ok=True)
        for k in range(tries):
            at = start + k * minutes
            print(f"== cutting {minutes:g} min from minute {at:g} of {a.name} ...")
            to_wav(a, clip, at, minutes)
            lv = level_db(clip)
            phrases, secs, took = transcribe(model, clip)
            print(f"   audio level {lv:.0f} dBFS, {len(phrases)} phrase(s), {secs / 60:.1f} min of audio in {took / 60:.1f} min")
            if phrases:
                part = draft.with_suffix(".part")
                part.write_text("\n".join(phrases), encoding="utf-8")
                part.replace(draft)
                note_time(draft.name, secs, took)
                note_time(f"{clip.name}#start", at, 0)
                print(f"   draft: {draft.name}")
                print(f"   listen to {clip.name}, correct the draft, save it as {a.stem}.clip.txt, then run again.")
                break
            clip.unlink(missing_ok=True)
        else:
            print(f"   nothing recognised in {tries} window(s) of {a.name}: check the recording has sound.")

    # pass 1b: the other engines draft the same clips, so they are compared on exactly the same audio
    engines = [e.strip() for e in text_setting("LAB_ENGINES").split(",") if e.strip()]
    for clip in sorted(SAMPLES.glob("*.clip.wav")):
        for engine in engines:
            if engine == "vosk":
                continue
            draft = SAMPLES / f"{clip.stem}.{engine}.txt"
            if draft.exists():
                continue
            print(f"== {engine}: {clip.name} ...")
            phrases, secs, took = engine_transcribe(engine, model, clip)
            part = draft.with_suffix(".part")
            part.write_text("\n".join(phrases), encoding="utf-8")
            part.replace(draft)
            note_time(draft.name, secs, took)
            print(f"   {len(phrases)} phrase(s), {secs / 60:.1f} min of audio in {took / 60:.1f} min -> {draft.name}")

    # pass 2: measure every recording that has a human transcript
    pairs = [(a, a.with_suffix(".txt")) for a in sorted(SAMPLES.iterdir())
             if a.suffix.lower() in AUDIO and a.with_suffix(".txt").exists()]
    if not pairs:
        print("Nothing to measure yet: no corrected transcript (.clip.txt) in samples.")
        return 0
    lines, tmp, t = [], HERE / "lab16k.wav", timings()
    acc = {e: [0, 0.0, 0.0, 0.0] for e in engines}  # words, errors, audio seconds, seconds taken
    for a, ref_file in pairs:
        ref = ref_file.read_text(encoding="utf-8")
        lines.append(f"== {a.name}")
        for engine in engines:
            draft = SAMPLES / f"{a.stem}.{engine}.txt"
            if is_clip(a) and draft.exists():
                hyp = " ".join(draft.read_text(encoding="utf-8").split("\n"))
                secs, took = t.get(draft.name, [0, 0])
            else:
                try:
                    to_wav(a, tmp)
                    phrases, secs, took = engine_transcribe(engine, model, tmp)
                finally:
                    tmp.unlink(missing_ok=True)
                hyp = " ".join(phrases)
            n, e = wer(ref, hyp)
            x = acc[engine]
            x[0], x[1], x[2], x[3] = x[0] + n, x[1] + e * n / 100, x[2] + secs, x[3] + took
            lines += [f"   {engine}: word error rate {e:.1f}% on {n} words", f"   {engine} text: {hyp}"]
            print(lines[-2])
        lines.append("")
    for engine, (n, err, secs, took) in acc.items():
        speed = f", speed {took / secs:.2f}x real time" if secs else ""
        summary = f"ALL {engine}: {len(pairs)} recording(s), {n} words, word error rate {100 * err / max(1, n):.1f}%{speed}"
        lines.append(summary)
        print(summary)
    (HERE / "results.txt").write_text("\n".join(lines), encoding="utf-8")
    print(f"Saved: {HERE / 'results.txt'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
