import json
import re
import subprocess
import sys
import time
from pathlib import Path

import jiwer
import soundfile
import torch
from transformers import WhisperForConditionalGeneration, WhisperProcessor

DATA, OUT = Path("/data"), Path("/out")
SIZES, EPOCHS, BATCH, LR, HOLD_OUT = sys.argv[1:] or ["tiny", "base"], 12, 8, 1e-5, 8
torch.set_num_threads(6)


def report(text):
    print(text, flush=True)
    with (OUT / "report.txt").open("a") as f:
        f.write(text + "\n")


def plain(text):
    return " ".join(re.sub(r"[^a-z0-9' ]", " ", text.lower()).split())


clips = sorted(DATA.glob("[0-9]*.wav"))
pairs = [(soundfile.read(c, dtype="float32")[0], c.with_suffix(".txt").read_text().strip()) for c in clips if c.with_suffix(".txt").exists()]
held = [p for i, p in enumerate(pairs) if i % HOLD_OUT == 0]
train = [p for i, p in enumerate(pairs) if i % HOLD_OUT]
report(f"{time.ctime()}: {len(train)} clips to learn from, {len(held)} held back to check")

for size in SIZES:
    name = f"openai/whisper-{size}.en"
    processor = WhisperProcessor.from_pretrained(name)
    model = WhisperForConditionalGeneration.from_pretrained(name)

    def features(audio):
        return processor.feature_extractor(audio, sampling_rate=16000, return_tensors="pt").input_features

    def error():
        model.eval()
        with torch.no_grad():
            heard = [processor.batch_decode(model.generate(features([a for a, _ in held[i:i + BATCH]])), skip_special_tokens=True) for i in range(0, len(held), BATCH)]
        return jiwer.wer([plain(t) for _, t in held], [plain(h) for batch in heard for h in batch])

    best = error()
    report(f"{size}: stock whisper gets {best:.1%} of held-back words wrong")
    stock, kept = best, None
    optimiser = torch.optim.AdamW(model.parameters(), lr=LR)
    for epoch in range(EPOCHS):
        model.train()
        order = torch.randperm(len(train)).tolist()
        for i in range(0, len(order), BATCH):
            batch = [train[j] for j in order[i:i + BATCH]]
            tokens = processor.tokenizer([t for _, t in batch], return_tensors="pt", padding=True)
            labels = tokens.input_ids.masked_fill(tokens.attention_mask == 0, -100)
            if (labels[:, 0] == model.config.decoder_start_token_id).all():
                labels = labels[:, 1:]
            loss = model(input_features=features([a for a, _ in batch]), labels=labels).loss
            loss.backward()
            optimiser.step()
            optimiser.zero_grad()
        wrong = error()
        report(f"{size}: after round {epoch + 1}, {wrong:.1%} wrong")
        if wrong < best:
            best, kept = wrong, {k: v.clone() for k, v in model.state_dict().items()}
    if kept is None:
        report(f"{size}: training didn't beat stock whisper, keeping stock")
        continue
    model.load_state_dict(kept)
    tuned = OUT / f"hf-{size}"
    model.save_pretrained(tuned)
    processor.save_pretrained(tuned)
    added = processor.tokenizer.get_added_vocab()
    (tuned / "added_tokens.json").write_text(json.dumps(added))
    (tuned / "vocab.json").write_text(json.dumps({k: v for k, v in processor.tokenizer.get_vocab().items() if k not in added}))
    subprocess.run(["python", "/whisper.cpp/models/convert-h5-to-ggml.py", str(tuned), "/whisper", str(OUT)], check=True)
    (OUT / "ggml-model.bin").replace(OUT / f"ggml-{size}.en-andy.bin")
    report(f"{size}: tuned model gets {best:.1%} wrong (stock {stock:.1%}), saved ggml-{size}.en-andy.bin")
report(f"{time.ctime()}: done")
