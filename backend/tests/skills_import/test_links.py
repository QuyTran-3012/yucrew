import pytest

from aegisflow.skills_import.links import ImportFailure, parse_link


@pytest.mark.parametrize(
    ("url", "ref", "path"),
    [
        ("https://github.com/team/repo", None, ""),
        ("https://github.com/team/repo.git/", None, ""),
        ("https://github.com/team/repo/tree/main/skills/demo", "main", "skills/demo"),
        ("https://github.com/team/repo/blob/v1/skills/demo/SKILL.md", "v1", "skills/demo"),
        ("https://skills.sh/team/repo/demo", None, "demo"),
    ],
)
def test_supported_links(url, ref, path):
    link = parse_link(url)
    assert (link.owner, link.repo, link.ref, link.path) == ("team", "repo", ref, path)


@pytest.mark.parametrize(
    "url",
    [
        "http://github.com/team/repo",
        "https://github.com.evil.test/team/repo",
        "https://user@github.com/team/repo",
        "https://github.com:444/team/repo",
        "https://github.com/team/repo/issues",
        "https://github.com/team/repo/blob/main/readme.md",
        "https://github.com/team/repo/tree/main/%2e%2e/demo",
        "https://skills.sh/team/repo",
        "https://github.com/team/repo?token=x",
        "https://github.com/team/repo#x",
        "https://github.com/team/repo/tree/main/a%2fb",
        "https://github.com/team/repo\n",
        "https://github.com/team/repo/tree/main/a%00b",
        "https://github.com/team/repo/tree/main/a%5cb",
    ],
)
def test_unsupported_links(url):
    with pytest.raises(ImportFailure) as caught:
        parse_link(url)
    assert str(caught.value) == "link_not_supported"
