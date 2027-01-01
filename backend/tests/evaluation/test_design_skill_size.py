"""Phép đo E7 ngoại tuyến phải đếm cả file tham khảo, không gọi model."""


def test_design_size_uses_compiler_and_counts_all_skill_files():
    from aegisflow.context.estimate import estimate
    from aegisflow.evaluation.design_skill_size import measure
    from aegisflow.evaluation.subject import PRODUCT_ROOT

    rows = measure(PRODUCT_ROOT)
    assert len(rows) == 12
    for row in rows:
        assert row["prompt_delta"] > 0
        assert row["file_tokens"] > row["prompt_delta"]
        assert row["total_added"] == row["prompt_delta"] + row["file_tokens"]
        expected = sum(
            estimate(path.read_text())
            for skill in row["skills"]
            for path in (PRODUCT_ROOT / "skills/builtin" / skill).rglob("*")
            if path.is_file()
        )
        assert row["file_tokens"] == expected
        assert row["skipped"] == []

        assert tuple(item["id"] for item in row["per_skill"]) == tuple(row["skills"])
        assert sum(item["file_tokens"] for item in row["per_skill"]) == row["file_tokens"]
        assert all(item["summary_tokens"] > 0 and item["files"] >= 1 for item in row["per_skill"])
