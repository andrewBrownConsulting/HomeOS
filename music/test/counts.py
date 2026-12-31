"""What a Navidrome database holds, to compare the home and server copies: python3 counts.py navidrome.db"""
import sqlite3
import sys

db = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True)
for what, query in (
        ("songs", "select count(*) from media_file where not missing"),
        ("songs whose file is missing", "select count(*) from media_file where missing"),
        ("albums", "select count(*) from album where not missing"),
        ("playlists", "select count(*) from playlist"),
        ("songs in playlists", "select count(*) from playlist_tracks"),
        ("plays", "select coalesce(sum(play_count), 0) from annotation where item_type = 'media_file'"),
        ("favourites", "select count(*) from annotation where starred"),
        ("damage", "pragma quick_check")):
    print(f"{what}: {db.execute(query).fetchone()[0]}")
