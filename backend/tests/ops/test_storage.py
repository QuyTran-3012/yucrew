from aegisflow.ops.storage import DataSizeCache


def test_data_size_cached_and_ignores_symlinks(tmp_path):
    blobs = tmp_path / "blobs"
    blobs.mkdir()
    (blobs / "file").write_bytes(b"1234")
    (blobs / "link").symlink_to(tmp_path, target_is_directory=True)
    calls = []

    def database_size():
        calls.append(1)
        return 10

    cache = DataSizeCache(blobs, database_size)
    assert cache.get(0) == 14
    (blobs / "file").write_bytes(b"123456")
    assert cache.get(599) == 14
    assert cache.get(600) == 16
    assert len(calls) == 2
