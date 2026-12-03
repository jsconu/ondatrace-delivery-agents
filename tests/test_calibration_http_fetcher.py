"""Tests HttpFileFetcher fully offline against a local file:// URL -- urllib.request.urlopen
supports file:// natively, so this proves the chunked-download/write logic without any real
network access.
"""

from __future__ import annotations

from pathlib import Path

from calibration_pipeline.sources.http_fetcher import HttpFileFetcher


def test_http_file_fetcher_downloads_to_dest_dir(tmp_path):
    source_file = tmp_path / "source.csv"
    source_file.write_text("issue_id,title\nA-1,Test issue\n", encoding="utf-8")

    dest_dir = tmp_path / "raw" / "some_source"
    fetcher = HttpFileFetcher([source_file.as_uri()], source_name="some_source")
    result = fetcher.fetch(dest_dir)

    assert result.source_name == "some_source"
    assert result.record_count == 1
    downloaded = dest_dir / "source.csv"
    assert downloaded.exists()
    assert downloaded.read_text(encoding="utf-8") == "issue_id,title\nA-1,Test issue\n"


def test_http_file_fetcher_handles_multiple_urls(tmp_path):
    file_a = tmp_path / "a.csv"
    file_a.write_text("a", encoding="utf-8")
    file_b = tmp_path / "b.csv"
    file_b.write_text("b", encoding="utf-8")

    dest_dir = tmp_path / "raw" / "multi"
    fetcher = HttpFileFetcher([file_a.as_uri(), file_b.as_uri()], source_name="multi")
    result = fetcher.fetch(dest_dir)

    assert result.record_count == 2
    assert (dest_dir / "a.csv").read_text(encoding="utf-8") == "a"
    assert (dest_dir / "b.csv").read_text(encoding="utf-8") == "b"


def test_http_file_fetcher_streams_large_content_correctly(tmp_path):
    # Content larger than one chunk (_CHUNK_SIZE = 1 MiB) to prove the chunked read loop doesn't
    # truncate or corrupt data crossing a chunk boundary.
    source_file = tmp_path / "big.csv"
    content = "x" * (2 * 1024 * 1024 + 137)  # a bit over 2 MiB, not chunk-aligned
    source_file.write_text(content, encoding="utf-8")

    dest_dir = tmp_path / "raw" / "big_source"
    fetcher = HttpFileFetcher([source_file.as_uri()], source_name="big_source")
    fetcher.fetch(dest_dir)

    downloaded = dest_dir / "big.csv"
    assert downloaded.stat().st_size == len(content)
    assert downloaded.read_text(encoding="utf-8") == content
