import json
from pathlib import Path
from tempfile import NamedTemporaryFile


def read_json_object(path: Path, *, encoding: str = "utf-8") -> dict:
    try:
        value = json.loads(path.read_text(encoding=encoding))
    except (FileNotFoundError, UnicodeDecodeError, json.JSONDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


def write_json_object(path: Path, value: dict, *, encoding: str = "utf-8") -> None:
    with NamedTemporaryFile(
        mode="w", encoding=encoding, dir=path.parent, delete=False
    ) as temp:
        temp_path = Path(temp.name)
        try:
            json.dump(value, temp, ensure_ascii=False, indent=2)
            temp.close()
            temp_path.replace(path)
        finally:
            temp.close()
            temp_path.unlink(missing_ok=True)
