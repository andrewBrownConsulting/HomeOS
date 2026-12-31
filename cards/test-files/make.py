"""Made old.apkg and new.apkg here, with Anki's own library: pip install anki, python3 make.py. Only needed to make them again."""
import os
import struct
import tempfile
import wave
import zlib

from anki.collection import Collection, DeckIdLimit, ExportAnkiPackageOptions

here, work = os.path.dirname(os.path.abspath(__file__)), tempfile.mkdtemp()
col = Collection(work + "/c.anki2")
chunk = lambda kind, data: struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 40, 30, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress((b"\0" + b"\x30\x90\xff" * 40) * 30)) + chunk(b"IEND", b"")
picture = col.media.write_data("flag of spain.png", png)
with wave.open(work + "/hola.wav", "wb") as w:
    w.setnchannels(1), w.setsampwidth(2), w.setframerate(8000), w.writeframes(b"\0\0" * 800)
sound = col.media.add_file(work + "/hola.wav")
deck, sub = col.decks.id("Spanish"), col.decks.id("Spanish::Verbs")


def note(kind, *fields, deck=deck):
    n = col.new_note(col.models.by_name(kind))
    for i, f in enumerate(fields):
        n.fields[i] = f
    col.add_note(n, deck)
    return n


learned = note("Basic", f"hello [sound:{sound}]", "hola")
note("Basic (and reversed card)", f'<img src="{picture}">', "Spain")
note("Cloze", "The capital of {{c1::Spain::country}} is {{c2::Madrid}}", "Extra words")
note("Basic", "<script>alert(1)</script><b onclick='alert(2)'>to be</b><img src=x onerror=alert(3)>", "ser &amp; estar", deck=sub)
off = note("Basic", "paused", "yes", deck=sub)
col.sched.suspend_cards([off.cards()[0].id])
card = learned.cards()[0]
col.sched.set_due_date([card.id], "3")
card = col.get_card(card.id)
card.ivl, card.reps, card.factor, card.lapses = 10, 4, 2500, 1
col.update_card(card)
for name, legacy in (("old", True), ("new", False)):
    col.export_anki_package(out_path=f"{here}/{name}.apkg", limit=DeckIdLimit(deck), options=ExportAnkiPackageOptions(with_scheduling=True, with_deck_configs=True, with_media=True, legacy=legacy))
