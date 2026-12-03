from calibration_pipeline.discovery import (
    discover_all,
    search_github_repos,
    search_huggingface_datasets,
    search_zenodo_records,
)


def test_search_github_repos_parses_permissive_and_missing_license():
    def fake_fetch_json(url, headers=None):
        return {
            "items": [
                {
                    "full_name": "someone/agile-mit-repo",
                    "html_url": "https://github.com/someone/agile-mit-repo",
                    "license": {"spdx_id": "MIT"},
                    "description": "An agile toolkit.",
                },
                {
                    "full_name": "someone/no-license-repo",
                    "html_url": "https://github.com/someone/no-license-repo",
                    "license": None,
                    "description": "No license set.",
                },
            ]
        }

    results = search_github_repos(["agile"], fetch_json=fake_fetch_json)
    assert len(results) == 2

    mit_result = next(r for r in results if r.name == "someone/agile-mit-repo")
    assert mit_result.discovery_source == "github"
    assert mit_result.declared_license == "MIT"
    assert mit_result.likely_permissive is True
    assert mit_result.keyword_matched == "agile"

    no_license_result = next(r for r in results if r.name == "someone/no-license-repo")
    assert no_license_result.declared_license is None
    assert no_license_result.likely_permissive is False


def test_search_github_repos_skips_malformed_items():
    def fake_fetch_json(url, headers=None):
        return {"items": [{"description": "missing full_name and html_url"}]}

    results = search_github_repos(["agile"], fetch_json=fake_fetch_json)
    assert results == []


def test_search_huggingface_datasets_parses_carddata_license():
    def fake_fetch_json(url, headers=None):
        return [{"id": "org/agile-dataset", "cardData": {"license": "apache-2.0"}, "description": "d"}]

    results = search_huggingface_datasets(["agile"], fetch_json=fake_fetch_json)
    assert len(results) == 1
    assert results[0].discovery_source == "huggingface"
    assert results[0].declared_license == "apache-2.0"
    assert results[0].likely_permissive is True
    assert results[0].url == "https://huggingface.co/datasets/org/agile-dataset"


def test_search_huggingface_datasets_falls_back_to_tags_for_license():
    def fake_fetch_json(url, headers=None):
        return [{"id": "org/tagged-dataset", "tags": ["task:classification", "license:cc0-1.0"]}]

    results = search_huggingface_datasets(["kanban"], fetch_json=fake_fetch_json)
    assert results[0].declared_license == "cc0-1.0"
    assert results[0].likely_permissive is True


def test_search_zenodo_records_parses_license_id():
    def fake_fetch_json(url, headers=None):
        return {
            "hits": {
                "hits": [
                    {
                        "metadata": {
                            "title": "Waterfall project dataset",
                            "license": {"id": "cc-by-4.0"},
                            "description": "A dataset.",
                        },
                        "links": {"html": "https://zenodo.org/record/12345"},
                    }
                ]
            }
        }

    results = search_zenodo_records(["waterfall"], fetch_json=fake_fetch_json)
    assert len(results) == 1
    assert results[0].discovery_source == "zenodo"
    assert results[0].name == "Waterfall project dataset"
    assert results[0].declared_license == "cc-by-4.0"
    assert results[0].likely_permissive is True


def test_discover_all_isolates_one_source_failure():
    def fake_fetch_json(url, headers=None):
        if "github.com" in url:
            raise RuntimeError("github api down")
        if "huggingface.co" in url:
            return [{"id": "org/hf-dataset", "cardData": {"license": "mit"}}]
        if "zenodo.org" in url:
            return {"hits": {"hits": []}}
        raise AssertionError(f"unexpected url {url}")

    result = discover_all(keywords=["agile"], fetch_json=fake_fetch_json)

    assert "github" in result.errors
    assert result.errors["github"] == "github api down"
    assert len(result.candidates) == 1
    assert result.candidates[0].discovery_source == "huggingface"
    assert result.queried_keywords == ["agile"]
