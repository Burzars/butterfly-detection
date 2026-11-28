"""Скачивает выбранные фотографии и проверяет их контрольные суммы."""
import hashlib
import json
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.request import urlopen


def fetch(row, target):
    expected = row["sha256"]
    if target.exists() and hashlib.sha256(target.read_bytes()).hexdigest() == expected:
        return
    with urlopen(row["photo_url"], timeout=60) as response:
        data = response.read()
    if hashlib.sha256(data).hexdigest() != expected:
        raise ValueError(f"SHA-256 файла {target.name} не совпадает с ожидаемым значением")
    with NamedTemporaryFile(dir=target.parent, delete=False) as temp:
        temp.write(data)
    Path(temp.name).replace(target)


def main():
    root = Path(__file__).resolve().parent
    for name in ("photos_400", "examples_66"):
        for line in (root / f"{name}.jsonl").read_text(encoding="utf-8").splitlines():
            row = json.loads(line)
            directory = root / "images" / name / row.get("section", "")
            directory.mkdir(parents=True, exist_ok=True)
            fetch(row, directory / f"{row['photo_id']}.jpg")


if __name__ == "__main__":
    main()
