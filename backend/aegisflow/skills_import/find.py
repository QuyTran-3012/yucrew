"""Tìm ứng viên từ các nguồn mạng đã giới hạn."""

import asyncio
import gzip
import io
import tarfile
import unicodedata
import zlib
from urllib.parse import quote, urlsplit

from aegisflow.context.projection import mask_secrets
from aegisflow.contracts.base import Contract
from aegisflow.skills_import.kinds import Candidate, Part, Repository, candidates
from aegisflow.skills_import.links import ImportFailure, SkillLink, parse_link
from aegisflow.skills_import.remote import Remote
from aegisflow.skills_import.scan import Finding, scan
from aegisflow.skills_import.unpack import ARCHIVE_LIMIT, SourceFile, _LimitedReader, _path, unpack

OFFICIAL = frozenset(
    {
        "anthropics",
        "openai",
        "vercel",
        "github",
        "microsoft",
        "google",
        "vercel-labs",
        "google-gemini",
        "modelcontextprotocol",
    }
)


class Result(Contract):
    candidate: Candidate
    archive: bytes
    digest: str
    findings: tuple[Finding, ...]
    parts: tuple[Part, ...]


def _markers(data: bytes) -> tuple[SourceFile, ...]:
    if len(data) > ARCHIVE_LIMIT:
        raise ImportFailure("too_large")
    markers: list[SourceFile] = []
    spelling: dict[str, str] = {}
    seen: set[str] = set()
    root: str | None = None
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(data)) as gz:
            reader = _LimitedReader(gz)
            with tarfile.open(fileobj=reader, mode="r|") as tar:  # type: ignore[arg-type]
                for count, member in enumerate(tar, 1):
                    if count > 20000:
                        raise ImportFailure("too_large")
                    parts = _path(member.name)
                    root = root or parts[0]
                    if root != parts[0] or member.name in seen:
                        raise ImportFailure("unsafe_archive")
                    seen.add(member.name)
                    for end in range(1, len(parts) + 1):
                        prefix = "/".join(parts[:end])
                        folded = unicodedata.normalize("NFC", prefix).casefold()
                        if folded in spelling and spelling[folded] != prefix:
                            raise ImportFailure("unsafe_archive")
                        spelling[folded] = prefix
                    if len(parts) < 2 or not member.isfile():
                        continue
                    if parts[-1] not in {
                        "SKILL.md",
                        "plugin.json",
                        "mcp.json",
                        "server.json",
                        "package.json",
                    }:
                        continue
                    if parts[-1] == "plugin.json" and parts[-2] != ".claude-plugin":
                        continue
                    if member.size > 256 * 1024:
                        continue
                    source = tar.extractfile(member)
                    if source is not None:
                        markers.append(SourceFile(path="/".join(parts[1:]), data=source.read()))
            while reader.read(65536):
                pass
            if reader.total > len(data) * 100:
                raise ImportFailure("too_large")
    except (tarfile.TarError, OSError, EOFError, ValueError, zlib.error):
        raise ImportFailure("unsafe_archive") from None
    return tuple(markers)


def _metadata(link: SkillLink, metadata: dict[str, object], commit: str) -> Repository:
    stars = metadata.get("stargazers_count")
    license_value = metadata.get("license")
    license_id = license_value.get("spdx_id") if isinstance(license_value, dict) else None
    updated = metadata.get("pushed_at")
    return Repository(
        owner=link.owner,
        repo=link.repo,
        commit=commit,
        stars=stars if isinstance(stars, int) and not isinstance(stars, bool) and stars >= 0 else None,
        license=license_id if isinstance(license_id, str) and license_id != "NOASSERTION" else None,
        updated_at=updated if isinstance(updated, str) else None,
        official=link.owner.lower() in OFFICIAL,
    )


async def _repository(
    remote: Remote,
    link: SkillLink,
    *,
    from_link: bool,
    named: bool = False,
    metadata: dict[str, object] | None = None,
    names: tuple[str, ...] = (),
) -> tuple[Result, ...]:
    base = f"https://api.github.com/repos/{quote(link.owner, safe='')}/{quote(link.repo, safe='')}"
    if metadata is None:
        metadata = await remote.json(base, from_link=from_link)
    if not from_link:
        stars = metadata.get("stargazers_count")
        if link.owner.lower() not in OFFICIAL and (not isinstance(stars, int) or stars < 10):
            return ()
    # Đã lấy nhánh mặc định cùng metadata.
    fetch_link = link
    if link.ref is None:
        branch = metadata.get("default_branch")
        if not isinstance(branch, str) or not branch:
            raise ImportFailure("network_error")
        fetch_link = link.model_copy(update={"ref": branch, "path": ""})
    fetched = await remote.fetch(fetch_link, from_link=from_link)
    preferred = link.path if link.ref is None else fetched.path
    markers = _markers(fetched.archive)
    if preferred and not named:
        markers = tuple(f for f in markers if f.path.startswith(preferred + "/"))
    if named:
        wanted = names or (preferred,)
        markers = tuple(f for f in markers if any(name in f.path.split("/") for name in wanted))
    repository = _metadata(link, metadata, fetched.commit)
    discovered = candidates(markers, repository, preferred_path=preferred, preferred_names=names)
    result: list[Result] = []
    failure: ImportFailure | None = None
    paths = {item.candidate.source.path for item in discovered}
    for item in discovered:
        folder = item.candidate.source.path
        kind = item.candidate.kind

        def include(path: str, kind: str = kind, folder: str = folder) -> bool:
            first = path.split("/", 1)[0]
            if kind == "plugin":
                return first in {
                    ".claude-plugin",
                    "skills",
                    "hooks",
                    "commands",
                    "agents",
                    ".mcp.json",
                    "mcp.json",
                } or first.lower().startswith(("license", "licence", "readme"))
            if kind == "skill" and not folder:
                return (
                    not first.startswith(".git")
                    and first not in {"tests", "node_modules"}
                    and not any(other and (path == other or path.startswith(other + "/")) for other in paths)
                )
            return True

        try:
            unpacked = unpack(fetched.archive, folder, include=include)
        except ImportFailure as exc:
            failure = exc
            continue
        prefix = folder + "/" if folder else ""
        files = tuple(SourceFile(path=prefix + f.path, data=f.data) for f in unpacked.files)
        found = next(
            (
                f
                for f in candidates(files, repository, preferred_path=folder)
                if f.candidate.id == item.candidate.id
            ),
            None,
        )
        if found is not None:
            result.append(
                Result(
                    candidate=found.candidate,
                    archive=unpacked.archive,
                    digest=unpacked.digest,
                    findings=scan(unpacked.files, license=repository.license),
                    parts=found.parts,
                )
            )
            if len(result) == 5:
                break
    if not result and failure is not None:
        raise failure

    return tuple(result)


async def find_link(remote: Remote, url: str) -> tuple[Result, ...]:
    link = parse_link(url)
    result = await _repository(remote, link, from_link=True, named=urlsplit(url).hostname == "skills.sh")
    if not result:
        raise ImportFailure("nothing_found")
    return result


async def find_need(remote: Remote, text: str) -> tuple[Result, ...]:
    if not 1 <= len(text) <= 300:
        raise ValueError("need length")
    safe = mask_secrets(text.encode()).decode("utf-8", "replace")
    answer = await remote.json(f"https://skills.sh/api/search?q={quote(safe, safe='')}&limit=20")
    entries = answer.get("skills")
    if not isinstance(entries, list):
        raise ImportFailure("network_error")
    groups: dict[tuple[str, str], list[SkillLink]] = {}
    ranking: list[SkillLink] = []
    for entry in entries[:20]:
        if (
            not isinstance(entry, dict)
            or not isinstance(entry.get("source"), str)
            or not isinstance(entry.get("skillId"), str)
        ):
            continue
        try:
            link = parse_link(f"https://skills.sh/{entry['source']}/{entry['skillId']}")
        except ImportFailure:
            continue
        groups.setdefault((link.owner.lower(), link.repo.lower()), []).append(link)
        ranking.append(link)

    ordered = list(groups.values())[:6]
    repositories: list[tuple[list[SkillLink], dict[str, object]]] = []
    failure: str | None = None

    def record(code: str) -> None:
        nonlocal failure
        if code in ("rate_limited", "network_error", "too_large") and failure is None:
            failure = code

    for group in ordered:
        link = group[0]
        base = f"https://api.github.com/repos/{quote(link.owner, safe='')}/{quote(link.repo, safe='')}"
        try:
            metadata = await remote.json(base)
        except ImportFailure as exc:
            record(exc.code)
            if exc.code == "rate_limited" or (
                remote.deadline is not None and asyncio.get_running_loop().time() >= remote.deadline
            ):
                break
            continue
        stars = metadata.get("stargazers_count")
        if link.owner.lower() not in OFFICIAL and (
            not isinstance(stars, int) or isinstance(stars, bool) or stars < 10
        ):
            continue
        repositories.append((group, metadata))

    results: list[Result] = []
    seen: set[str] = set()
    for group, metadata in repositories:
        try:
            found = await _repository(
                remote,
                group[0],
                from_link=False,
                named=True,
                metadata=metadata,
                names=tuple(link.path for link in group),
            )
        except ImportFailure as exc:
            record(exc.code)
            if exc.code == "rate_limited" or (
                remote.deadline is not None and asyncio.get_running_loop().time() >= remote.deadline
            ):
                break
            continue
        for item in found:
            if item.candidate.id not in seen:
                results.append(item)
                seen.add(item.candidate.id)
    if not results:
        raise ImportFailure(failure or "nothing_found")

    def relevance(item: Result) -> int:
        source = item.candidate.source
        return next(
            (
                index
                for index, link in enumerate(ranking)
                if link.owner.lower() == source.owner.lower()
                and link.repo.lower() == source.repo.lower()
                and link.path in source.path.split("/")
            ),
            len(ranking),
        )

    results.sort(key=relevance)
    results = results[:5]
    for index, item in enumerate(results):
        candidate = item.candidate
        if (
            candidate.kind == "skill"
            and not any(f.severity == "danger" for f in item.findings)
            and (candidate.source.official or (candidate.stars is not None and candidate.stars >= 100))
        ):
            results[index] = item.model_copy(
                update={"candidate": candidate.model_copy(update={"recommended": True})}
            )
            break
    return tuple(results)
