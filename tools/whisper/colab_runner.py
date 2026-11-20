"""Colab で動かす処理（run.py）を マイドライブ/azkims_whisper に置く。

Colab のセルには次の 2 行だけを書く（パソコン版ドライブで置いた .ipynb は Colab の「開く」に出てこなかった）:
    from google.colab import drive; drive.mount("/content/drive")
    %run /content/drive/MyDrive/azkims_whisper/run.py
run.py は マイドライブ/azkims_whisper/in の音声をすべて文字にして out に JSON を書き、音声を消す。
- Whisper は transformers の large-v3-turbo を前から順に（長い音声の本来のやり方で）使う。
  30 秒ずつ並列に切る方法（chunk_length_s）は、時刻が数分ずれた（2026-11-19）。
  faster-whisper は、Colab の PyAV 19 と CUDA 13 に合わず動かなかった（2026-11-19）。
- 無音での作り話の対策:
  1. Silero VAD で話している所だけをつないで Whisper に渡し、時刻を元の音声の時刻に戻す。
  2. no_speech・logprob・圧縮率のしきい値で、自信の無い区切りを捨てる（Whisper の標準のしきい値）。
  3. よく知られた作り話の文（ご視聴ありがとうございました など）だけの区切りを捨て、捨てた分も JSON に残す。
使い方: colab_notebook.py
"""

import sys

from drive import work_dir

sys.stdout.reconfigure(encoding="utf-8")

RUN = r"""# in の音声をすべて文字にする（終わった音声は消す）。tools/whisper/colab_notebook.py が書いたもの。手で直さない
import glob, json, os, re, subprocess, sys, time
subprocess.run([sys.executable, "-m", "pip", "-q", "install", "silero-vad"], check=True)
import numpy as np, torch
from transformers import pipeline
from silero_vad import load_silero_vad, get_speech_timestamps

BASE = "/content/drive/MyDrive/azkims_whisper"
MODEL = "large-v3-turbo"
SR = 16000
# 話していない所で Whisper が作る、よく知られた文。この文だけの区切りは捨てる
HALLUCINATIONS = {"ご視聴ありがとうございました", "ご視聴ありがとうございます", "チャンネル登録よろしくお願いします",
                  "チャンネル登録お願いします", "最後までご視聴いただきありがとうございました"}
# 配信の終わりに本当に言った「ご視聴ありがとうございました」も捨ててしまう。捨てた分は JSON の dropped に残す

def norm(t):
    return re.sub(r"[\s。、!?！？.…・]", "", t)

vad = load_silero_vad()
asr = pipeline("automatic-speech-recognition", model="openai/whisper-" + MODEL, torch_dtype=torch.float16, device="cuda")
GEN = {"language": "ja", "task": "transcribe", "condition_on_prev_tokens": False, "compression_ratio_threshold": 1.35,
       "logprob_threshold": -1.0, "no_speech_threshold": 0.6, "temperature": (0.0, 0.2, 0.4, 0.6, 0.8, 1.0)}

for path in sorted(glob.glob(BASE + "/in/*.m4a")):
    vid = os.path.splitext(os.path.basename(path))[0]
    t0 = time.time()
    pcm = subprocess.run(["ffmpeg", "-nostdin", "-i", path, "-f", "s16le", "-ac", "1", "-ar", str(SR), "-"],
                         capture_output=True, check=True).stdout
    arr = np.frombuffer(pcm, np.int16).astype(np.float32) / 32768
    # 話している所（0.2 秒の余白つき）。0.5 秒より短い切れ目はつなぐ
    speech = get_speech_timestamps(torch.from_numpy(arr), vad, sampling_rate=SR, min_silence_duration_ms=500, speech_pad_ms=200)
    pieces, table, pos = [], [], 0
    gap = np.zeros(int(0.3 * SR), np.float32)  # 区切りの間に短い無音を挟む（前後の発言がくっつかないように）
    for s in speech:
        a = arr[s["start"]:s["end"]]
        table.append((pos, s["start"], len(a)))
        pieces += [a, gap]
        pos += len(a) + len(gap)
    joined = np.concatenate(pieces) if pieces else np.zeros(SR, np.float32)

    def back(t, start=False):  # つないだ音声の秒 → 元の音声のミリ秒
        x = int(t * SR)
        for i in range(len(table) - 1, -1, -1):
            cs, os_, n = table[i]
            if x >= cs:
                # 始まりが区切りの終わり際か間の無音にあるときは、次の話している所の始まりにする
                # （前の区切りの終わりに寄せると、無音の分だけ早くなった。無音テストで約 30 秒。2026-11-19）
                if start and x >= cs + n - int(0.15 * SR) and i + 1 < len(table):
                    return int(table[i + 1][1] * 1000 / SR)
                return int((os_ + min(x - cs, n)) * 1000 / SR)
        return 0

    out = asr({"raw": joined, "sampling_rate": SR}, return_timestamps=True, generate_kwargs=GEN)
    rows, dropped = [], []
    for c in out["chunks"]:
        s, e = c["timestamp"]
        e = s if e is None else e
        r = {"start_ms": back(s or 0, start=True), "end_ms": back(e or 0), "text": c["text"].strip()}
        if not norm(r["text"]):
            continue
        (dropped if norm(r["text"]) in {norm(h) for h in HALLUCINATIONS} else rows).append(r)
    sec = round(time.time() - t0)
    speech_sec = sum(n for _, _, n in table) / SR
    res = {"video_id": vid, "model": MODEL, "engine": "transformers-sequential+silero-vad", "sec": sec,
           "audio_sec": len(arr) / SR, "speech_sec": speech_sec, "segments": rows, "dropped": dropped}
    with open(f"{BASE}/out/{vid}.json", "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=0)
    os.remove(path)
    print(vid, "区切り", len(rows), "捨てた", len(dropped), "秒", sec, "音声", round(len(arr) / SR), "話している", round(speech_sec))
print("おわり。in に残っている音声:", os.listdir(BASE + "/in"))"""


if __name__ == "__main__":
    dest = work_dir() / "run.py"
    dest.write_text(RUN + "\n", encoding="utf-8")
    print(dest)
