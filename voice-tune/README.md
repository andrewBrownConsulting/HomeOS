# Voice tune

Teaches whisper Andy's voice for PhoneOS's Alfred. On the phone, Settings › Train my voice records Andy reading
lines (~/Voice/NNN.wav + NNN.txt). On ubuntu-server this fine-tunes whisper tiny.en and base.en on those clips
(CPU, an hour or two), checks each round against every 8th clip held back, and keeps a tuned model only if it
gets fewer words wrong than stock whisper. The result (ggml-<size>.en-andy.bin) goes to the phone's
~/.local/share/alfred/models, which Alfred prefers over the stock models.

Run from the Mac: PhoneOS-v2/scripts/voice-tune.sh
