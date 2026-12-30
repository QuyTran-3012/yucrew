"""Tìm thư mục skill từ tên thành viên archive."""


def locate(names: tuple[str, ...], path: str = "", *, skill_name: bool = False) -> tuple[str, ...]:
    folders = set()
    for name in names:
        parts = name.rstrip("/").split("/")
        if len(parts) >= 2 and parts[-1] == "SKILL.md":
            folders.add("/".join(parts[1:-1]))
    if skill_name:
        return tuple(sorted(folder for folder in folders if folder.split("/")[-1] == path)[:5])

    def priority(folder: str) -> tuple[bool, str]:
        return (not bool(path and (folder == path or folder.startswith(path + "/"))), folder)

    return tuple(sorted(folders, key=priority)[:5])
