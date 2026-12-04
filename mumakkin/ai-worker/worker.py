# Mumakkin transcription worker (decision 793), the same code on the manager's computer and on the meetings server
# (decision 938). It asks the platform for a recording with this device's key, transcribes it here (silence filter,
# speakers, Cohere, tidy text) with the settings the platform sends for that organization, and returns the draft.
# It only calls out; nothing is opened to the network.
#   key              AI_WORKER_KEY_FILE, or worker-key.txt next to this file (the key the platform showed once)
#   LAB_WORKER_URL   the platform's device door
#   on the meetings server (BBB_API_FILE set): no job is taken while a meeting is running there (decision 939)
import hashlib, json, os, sys, tempfile, time, traceback, urllib.request
from pathlib import Path

import measure as m

HERE = Path(__file__).resolve().parent


def call(url, key, body):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"})
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.loads(r.read().decode())


def server_busy():
    """True while a meeting runs on this meetings server (or when that cannot be told): live meetings come first."""
    api = os.environ.get("BBB_API_FILE", "").strip()
    if not api:
        return False  # not on a meetings server
    try:
        env = dict(l.split("=", 1) for l in Path(api).read_text(encoding="utf-8").splitlines() if "=" in l)
        base = env["BBB_URL"].strip().rstrip("/") + "/"
        checksum = hashlib.sha256(("getMeetings" + env["BBB_SECRET"].strip()).encode()).hexdigest()
        with urllib.request.urlopen(f"{base}api/getMeetings?checksum={checksum}", timeout=20) as r:
            return "<meeting>" in r.read().decode()
    except Exception as e:
        print(f"cannot tell whether a meeting is running ({e}); waiting")
        return True


def apply_settings(s):
    """The platform's settings for this job become the lab's settings, so both run the same values."""
    steps, text = s.get("steps") or {}, s.get("text") or {}
    engines = {e.get("engine"): e for e in (s.get("engines") or [])}
    cohere = engines.get("cohere_local")
    if not cohere:
        raise RuntimeError("missing setting one.meetings.asr_engines → cohere_local")
    env = {
        "LAB_COHERE_MODEL": cohere.get("model"), "LAB_COHERE_DTYPE": cohere.get("precision"),
        "LAB_COHERE_MAX_TOKENS": cohere.get("max_tokens"), "LAB_COHERE_BATCH": cohere.get("batch"),
        "LAB_VAD_THRESHOLD": steps.get("vad_threshold"), "LAB_VAD_MIN_SILENCE_MS": steps.get("vad_min_silence_ms"),
        "LAB_VAD_PAD_MS": steps.get("vad_pad_ms"), "LAB_TURN_MIN_SEC": steps.get("turn_min_sec"),
        "LAB_TURN_MERGE_GAP_SEC": steps.get("turn_merge_gap_sec"),
        "LAB_DIAR_MODEL": steps.get("diarization_model") or "",
        "LAB_DIAR_MIN_SPEAKERS": steps.get("min_speakers") or "", "LAB_DIAR_MAX_SPEAKERS": steps.get("max_speakers") or "",
        "LAB_HESITATIONS": ",".join(text.get("hesitations") or []),
        "LAB_SPEAKER_LABEL": (text.get("speaker_label") or {}).get("ar"),
        "LAB_DROP_TAGS": text.get("drop_tags"), "LAB_DROP_LINKS": text.get("drop_links"),
        "LAB_DROP_REPEATS": text.get("drop_repeats"),
    }
    if steps.get("diarization") == "pyannote_local" and not env["LAB_DIAR_MODEL"]:
        raise RuntimeError("missing setting one.meetings.asr_steps → diarization_model")
    for k, v in env.items():
        if v is None and k not in ("LAB_DIAR_MIN_SPEAKERS", "LAB_DIAR_MAX_SPEAKERS", "LAB_DIAR_MODEL"):
            raise RuntimeError(f"missing setting for {k}")
        os.environ[k] = str(v).lower() if isinstance(v, bool) else str(v)
    return steps, text


def transcribe(wav, steps, text):
    audio = m.read_wav(wav)
    spans = m.speech_spans(audio) if steps.get("vad") else [(0.0, len(audio) / 16000)]
    if steps.get("diarization") == "pyannote_local":
        turns = m.turns_with_speech(m.speaker_turns(audio), spans)
    else:
        turns = [[a, b, "one"] for a, b in spans]
    texts = m.cohere_texts([audio[int(a * 16000):int(b * 16000)] for a, b, _ in turns])
    names, rows, segments = {}, [], []
    for (a, b, spk), t in zip(turns, texts):
        t = m.tidy(t) if steps.get("tidy") else t.strip()
        if not t:
            continue
        who = names.setdefault(spk, f"{os.environ['LAB_SPEAKER_LABEL']} {len(names) + 1}")
        segments.append({"start": round(a, 2), "end": round(b, 2), "speaker": who, "text": t})
        if rows and rows[-1][1] == who:
            rows[-1][2] += " " + t
        else:
            rows.append([a, who, t])
    title = (text.get("draft_title") or {}).get("ar") or ""
    body = "\n\n".join(f"[{m.clock(a)}] {who}: {t}" for a, who, t in rows)
    return (title + "\n\n" + body).strip(), segments


def main():
    url = m.text_setting("LAB_WORKER_URL")
    # Windows hides «.txt», so a file saved as «worker-key.txt» in Notepad may really be «worker-key.txt.txt»
    named = os.environ.get("AI_WORKER_KEY_FILE", "").strip()
    key_file = next((f for f in ([Path(named)] if named else []) + [HERE / "worker-key.txt", HERE / "worker-key.txt.txt"]
                     if f.exists()), None)
    if not key_file:
        sys.exit(f"Put the device key in {HERE / 'worker-key.txt'} (one line), then run this again.")
    key = key_file.read_text(encoding="utf-8-sig").strip()
    if not key:
        sys.exit(f"{key_file.name} is empty: paste the device key into it and save, then run this again.")
    m.SetLogLevel(-1)
    print("Worker started. Leave this window open; close it to stop.")
    busy_wait = int(os.environ.get("AI_WORKER_BUSY_WAIT_S") or 0)
    while True:
        wait = 30
        if busy_wait and server_busy():
            time.sleep(busy_wait)
            continue
        try:
            r = call(url, key, {"action": "take"})
            wait = int(r.get("poll_seconds") or wait)
            if r.get("job"):
                print(f"== {r.get('title')} ...")
                job = r["job"]
                try:
                    steps, text = apply_settings(r.get("settings") or {})
                    with tempfile.TemporaryDirectory() as d:
                        src, wav = Path(d) / "audio", Path(d) / "audio16k.wav"
                        urllib.request.urlretrieve(r["audio_url"], src)
                        m.to_wav(src, wav)
                        t0 = time.time()
                        transcript, segments = transcribe(wav, steps, text)
                    call(url, key, {"action": "finish", "job": job, "ok": True, "transcript": transcript, "segments": segments})
                    print(f"   done in {(time.time() - t0) / 60:.1f} min")
                except Exception as e:  # the job returns to the queue with the reason; the worker keeps going
                    traceback.print_exc()
                    call(url, key, {"action": "finish", "job": job, "ok": False, "reason": f"{type(e).__name__}: {e}"[:1900]})
                continue
        except urllib.error.HTTPError as e:
            print(f"platform answered {e.code}; check the key in worker-key.txt")
        except Exception as e:
            print(f"cannot reach the platform: {e}")
        time.sleep(wait)


if __name__ == "__main__":
    main()
