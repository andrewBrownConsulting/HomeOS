"""Makes up songs for the tests: chords, bass, drums and a singing lead, different for every seed."""
import array
import math
import random
import subprocess
import sys

RATE = 16000
STEP = 2048  # steps in one turn of a wave


def wave(rng, bright):
    parts = [(n, rng.uniform(.3, 1) * bright ** n, rng.random()) for n in range(1, 9)]
    top = sum(p[1] for p in parts)
    return [sum(a * math.sin(2 * math.pi * (n * i / STEP + at)) for n, a, at in parts) / top for i in range(STEP)]


def tune(seed, seconds=40, take=0, voice=True, drift=0.0):
    """One recording as 16-bit mono sound. Another `take` plays the same notes again, as a band would: other instruments,
    slightly other timing. `voice=False` leaves out the lead and keeps everything else exactly the same, and
    `drift` makes the tempo a little faster."""
    score, hand = random.Random(f"score {seed}"), random.Random(f"take {seed} {take}")
    beat = 60 / score.uniform(85, 150) / (1 + drift)
    home, scale = score.randrange(12), score.choice(((0, 2, 4, 5, 7, 9, 11), (0, 2, 3, 5, 7, 8, 10)))
    lines = [[score.randrange(7) for _ in range(4)] for _ in range(3)]
    form = [lines[score.randrange(3)] for _ in range(99)]
    out = array.array("d", bytes(8 * int(RATE * seconds)))
    waves = {k: wave(hand, b) for k, b in (("chord", .5), ("bass", .35), ("voice", .75))}
    noise = [hand.uniform(-1, 1) for _ in range(RATE // 4)]

    def note(kind, at, long, degree, octave, loud, shake=0):
        at, loud = at + (hand.gauss(0, .012) if take else 0), loud * hand.uniform(.8, 1)
        midi = 12 * octave + home + scale[degree % 7] + 12 * (degree // 7) + (hand.gauss(0, .06) if take else 0)
        go, table, turn = 440 * 2 ** ((midi - 69) / 12) * STEP / RATE, waves[kind], hand.random() * STEP
        i0, n = int(at * RATE), int(long * RATE)
        for i in range(max(0, min(n, len(out) - i0))):
            fade = min(1, i / 200, (n - i) / 800) * (1 - .6 * i / n)
            out[i0 + i] += table[int(turn) % STEP] * loud * fade
            turn += go * (1 + shake * math.sin(i / 450))

    def drum(at, loud, rough):
        i0, was = int((at + (hand.gauss(0, .006) if take else 0)) * RATE), 0
        for i in range(max(0, min(RATE // 9, len(out) - i0))):
            was += (noise[i] - was) * rough
            out[i0 + i] += was * loud * (1 - i * 9 / RATE)

    at, bar = 0.0, 0
    while at < seconds:
        root = form[bar // 4][bar % 4]
        for d in (0, 2, 4):
            note("chord", at, 4 * beat, root + d, 5, .16)
        for b in range(4):
            note("bass", at + b * beat, beat * .9, root + score.choice((0, 0, 4)), 3, .3)
            drum(at + b * beat, .5, .1 if b % 2 == 0 else .6)
            for half in (0, .5):
                sung, degree, long = score.random() < .7, root + score.choice((0, 1, 2, 4, 5, 7)), score.choice((.45, .9))
                if sung and bar % 8 > 1:
                    kept = hand.getstate()
                    if voice:
                        note("voice", at + (b + half) * beat, long * beat, degree, 5, .34, .012)
                    hand.setstate(kept)
        at, bar = at + 4 * beat, bar + 1
    top = max(map(abs, out)) or 1
    return array.array("h", (int(v / top * 26000) for v in out))


def save(sound, path, *options):
    """Encodes it by the ending of `path`, with ffmpeg."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if sys.byteorder == "big":
        sound = sound[:]
        sound.byteswap()
    r = subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "s16le", "-ar", str(RATE), "-ac", "1", "-i", "-", *map(str, options), str(path)],
                       input=sound.tobytes(), stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    if r.returncode:
        raise SystemExit(r.stdout.decode())
    return path
