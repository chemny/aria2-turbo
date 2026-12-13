import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "monitor"))
from download_history import complete

gid, file_count, filename = sys.argv[1:]
if file_count == "1":
    path = Path(filename)
    if path.is_file():
        complete(gid, path.name, path.stat().st_size, str(path))
