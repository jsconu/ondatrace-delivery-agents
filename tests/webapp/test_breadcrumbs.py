"""Breadcrumb trail (Projects > project name > page), added to the project-scoped sub-pages that
sit 3+ levels deep, replacing each page's own single "back to X" link with the shared
_macros.html::breadcrumbs macro."""

from tests.fixtures.portfolio_fixtures import seed_project

_PAGES = [
    ("backlog", "Backlog"),
    ("connectors", "Connectors"),
    ("metrics", "Metrics"),
    ("change-requests", "Milestone Change Requests"),
    ("resources", "Resources"),
    ("schedule", "Schedule"),
    ("task-updates", "Task Updates"),
]


def test_breadcrumb_renders_on_every_project_scoped_sub_page(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Breadcrumb Test Project")

    for path, page_label in _PAGES:
        resp = client.get(f"/orgs/{org_id}/projects/{project_id}/{path}")
        assert resp.status_code == 200, f"{path} did not render"
        assert '<nav class="breadcrumbs" aria-label="Breadcrumb">' in resp.text, path
        assert f'<a href="/orgs/{org_id}/projects">Projects</a>' in resp.text, path
        assert (
            f'<a href="/orgs/{org_id}/projects/{project_id}">Breadcrumb Test Project</a>' in resp.text
        ), path
        assert f'<li aria-current="page">{page_label}</li>' in resp.text, path
        assert "&larr; back to" not in resp.text, (
            f"{path}: old single back-link should have been replaced by the breadcrumb, not left alongside it"
        )
