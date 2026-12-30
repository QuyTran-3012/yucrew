"""Chuẩn bị đường dẫn skill trong repository."""

from aegisflow.skills_import.links import ImportFailure
from aegisflow.skills_import.unpack import SourceFile, _path


def destination_files(
    folder: str, skill_id: str, files: tuple[SourceFile, ...], existing: tuple[str, ...]
) -> tuple[SourceFile, ...]:
    prefix = (*(_path(folder) if folder else ()), ".claude", "skills", *_path(skill_id))
    if len(_path(skill_id)) != 1:
        raise ImportFailure("unsafe_archive")
    destination = "/".join(prefix)
    folded = destination.casefold()
    if any(path.casefold() == folded or path.casefold().startswith(folded + "/") for path in existing):
        raise ImportFailure("same_name")
    return tuple(SourceFile(path="/".join((*prefix, *_path(file.path))), data=file.data) for file in files)
