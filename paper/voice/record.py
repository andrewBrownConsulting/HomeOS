"""Reads a script aloud. The parts come in on stdin; an MP3 goes to the file named, and a line of JSON to stdout after each part. A short program of its own, so that the model only takes memory while it records."""
import json
import sys

import lameenc
import numpy as np
import torch
from pocket_tts import TTSModel

GAP = .7   # seconds of quiet after each part


def level(sound):
    """The same loudness for every part, and never so loud that it cracks."""
    loud = np.sqrt(np.mean(sound[np.abs(sound) > .01] ** 2)) if np.any(np.abs(sound) > .01) else 0
    return sound * min(.17 / loud, .9 / np.abs(sound).max()) if loud else sound


def main(out):
    torch.set_num_threads(1)
    parts, at, starts = json.load(sys.stdin), 0, []
    model = TTSModel.load_model()
    anna, rate = model.get_state_for_audio_prompt("anna"), model.sample_rate
    mp3 = lameenc.Encoder()
    mp3.set_bit_rate(96), mp3.set_in_sample_rate(rate), mp3.set_channels(1), mp3.set_quality(2)
    with open(out, "wb") as f:
        for n, text in enumerate(parts, 1):
            for _ in range(3):   # now and then it swallows words or rambles, and that shows in the pace
                sound = model.generate_audio(anna, text).numpy()
                if 1.5 < len(text.split()) / (len(sound) / rate) < 5:
                    break
            else:
                return print(json.dumps({"error": "pace"}), flush=True)
            sound = np.concatenate([level(sound), np.zeros(int(rate * GAP), np.float32)])
            f.write(mp3.encode((sound * 32767).astype(np.int16).tobytes()))
            starts.append(round(at / rate, 2))
            at += len(sound)
            print(json.dumps({"done": n}), flush=True)
        f.write(mp3.flush())
    print(json.dumps({"starts": starts, "long": round(at / rate, 2)}), flush=True)


main(sys.argv[1])
