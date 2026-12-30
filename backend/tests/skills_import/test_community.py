import json

from aegisflow.skills_import.community import parse_posts, topic


def test_topic_is_one_masked_bounded_argument():
    result = topic('--";$(touch nope)', "owner/" + "x" * 300)
    assert result.startswith('--";$(touch nope) owner/')
    assert len(result) <= 200


def test_parse_posts_ignores_failed_sources_and_foreign_links():
    raw = json.dumps(
        {
            "errors_by_source": {"reddit": "refused"},
            "items_by_source": {
                "reddit": [],
                "hackernews": [
                    {
                        "title": "<b>News</b>",
                        "url": "https://news.ycombinator.com/item?id=1",
                        "published_at": "2026-12-29",
                        "engagement": {"points": 2},
                    }
                ],
                "github": [{"title": "evil", "url": "https://github.com.evil.test/x"}],
            },
        }
    ).encode()
    posts = parse_posts(raw)
    assert posts is not None
    assert len(posts) == 1
    assert posts[0].title == "News"
    assert posts[0].points == 2


def test_parse_rejects_garbage_and_large_output():
    assert parse_posts(b"garbage") is None
    assert parse_posts(b" " * (1024 * 1024 + 1)) is None


def test_reddit_score_and_comments_are_preserved():
    raw = json.dumps(
        {
            "items_by_source": {
                "reddit": [
                    {
                        "title": "Post",
                        "url": "https://www.reddit.com/r/test/comments/1",
                        "engagement": {"score": 7, "num_comments": 3},
                    }
                ]
            }
        }
    ).encode()
    posts = parse_posts(raw)
    assert posts is not None
    assert posts[0].points == 7
    assert posts[0].comments == 3


def test_hackernews_story_uses_discussion_link():
    raw = json.dumps(
        {
            "items_by_source": {
                "hackernews": [
                    {
                        "title": "Story",
                        "url": "https://elsewhere.example/story",
                        "metadata": {"hn_url": "https://news.ycombinator.com/item?id=2"},
                    }
                ]
            }
        }
    ).encode()
    posts = parse_posts(raw)
    assert posts is not None and len(posts) == 1
    assert posts[0].link == "https://news.ycombinator.com/item?id=2"


def test_bad_url_does_not_discard_other_posts_and_underscores_are_allowed():
    raw = json.dumps(
        {
            "items_by_source": {
                "github": [
                    {"title": "Bad", "url": "https://github.com:bad/owner/repo"},
                    {"title": "Good", "url": "https://github.com/owner/my_repo/issues/2"},
                ]
            }
        }
    ).encode()
    posts = parse_posts(raw)
    assert posts is not None and len(posts) == 1
    assert posts[0].link == "https://github.com/owner/my_repo/issues/2"


def test_limits_posts_and_masks_title():
    credential = "sk-" + "x" * 40
    items = [
        {"title": "Post " + credential, "url": f"https://github.com/owner/repo/issues/{index}"}
        for index in range(12)
    ]
    posts = parse_posts(json.dumps({"items_by_source": {"github": items}}).encode())
    assert posts is not None and len(posts) == 8
    assert credential not in posts[0].title


def test_no_posts_is_a_normal_result():
    assert parse_posts(b'{"items_by_source": {}, "errors_by_source": {"reddit": "refused"}}') == ()
