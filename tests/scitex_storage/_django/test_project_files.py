#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Tests for the project-scoped file API (List + Read + Download).

compass \u00a714 Storage: the storage surface is scoped to the requester's ACTIVE
PROJECT via the hub's ``get_current_project`` (which enforces ``can_view``),
rooted at ``project.get_local_path()``, and built on the ``scitex_sdk.app`` SDK
file primitives. These tests exercise that contract WITHOUT a database or the
hub repo: a fake ``get_current_project`` is injected through the module-level
seam ``project_files._GET_CURRENT_PROJECT`` and returns a fake project whose
``get_local_path()`` points at a real temp directory.

What the tests prove (the cross-user story):
  * user A resolves to project A; user B resolves to project B.
  * B asking for a path that lives in A's project gets ``not_found`` (the path
    doesn't exist under B's root) or B's OWN content if the same relative path
    exists in B -- never A's bytes.
  * Anonymous / no-project / traversal / directory-read all fail CLOSED to a
    typed 4xx, never a bare 500.

Test discipline (PA-307 STX-TQ002/TQ007): every test carries the three AAA
markers and exactly ONE top-level assertion; compound checks are built into a
value first, then asserted once.
"""

from __future__ import annotations

import json
import os
import errno

import pytest


def _boot_django_for_storage_gui():
    """Shared helper -- NOT a test, does not itself need AAA markers."""
    os.environ.setdefault(
        "DJANGO_SETTINGS_MODULE", "scitex_storage._django.settings"
    )
    import django

    django.setup()


def _j(response):
    """Parse a JSON response's body (Django 6's JsonResponse has no .json())."""
    return json.loads(response.content)


# --------------------------------------------------------------------------- #
# Fakes: user, project, and the injected get_current_project
# --------------------------------------------------------------------------- #
class _User:
    def __init__(self, username):
        self.username = username
        self.is_authenticated = True


class _Project:
    def __init__(self, project_id, slug, name, root):
        self.id = project_id
        self.slug = slug
        self.name = name
        self._root = root

    def get_local_path(self):
        return self._root

    def can_edit(self, user):
        """This legacy resolver fixture explicitly represents an editable project."""
        return getattr(user, "is_authenticated", False) is True


def _make_project(tmp_path, tag):
    """A project dir with a unique-by-tag layout the assertions can key on."""
    root = tmp_path / f"proj_{tag}"
    root.mkdir(parents=True)
    (root / "shared.txt").write_text("common line\n", encoding="utf-8")
    (root / f"{tag}_secret.txt").write_text(f"TOPSECRET-{tag}\n", encoding="utf-8")
    sub = root / "sub"
    sub.mkdir()
    (sub / "inner.txt").write_text(f"inner-{tag}\n", encoding="utf-8")
    return _Project(f"id-{tag}", tag, f"Project {tag}", root)


def _request_for(user, path=""):
    from django.test import RequestFactory

    request = RequestFactory().get("/storage/api/list", {"path": path})
    request.user = user
    return request


def _post_request_for(user, body):
    """A POST with a JSON body -- for the write endpoint."""
    from django.test import RequestFactory

    data = json.dumps(body)
    request = RequestFactory().post(
        "/storage/api/write", data=data, content_type="application/json"
    )
    request.user = user
    return request


def _post_to(user, url, body):
    """A POST with a JSON body to an arbitrary URL (rename/delete endpoints)."""
    from django.test import RequestFactory

    data = json.dumps(body)
    request = RequestFactory().post(url, data=data, content_type="application/json")
    request.user = user
    return request


@pytest.fixture
def project_pair(tmp_path):
    """Two independent project roots + users + a resolver mapping user->proj."""
    proj_a = _make_project(tmp_path, "A")
    proj_b = _make_project(tmp_path, "B")

    def fake_get_current_project(request, user=None):
        user = user or getattr(request, "user", None)
        return {"alice": proj_a, "bob": proj_b}.get(user.username)

    return {
        "proj_a": proj_a,
        "proj_b": proj_b,
        "user_a": _User("alice"),
        "user_b": _User("bob"),
        "resolver": fake_get_current_project,
    }


@pytest.fixture
def _with_resolver(project_pair):
    """Inject the fake resolver and clean up afterwards."""
    from scitex_storage._django import project_files

    original = project_files._GET_CURRENT_PROJECT
    project_files._GET_CURRENT_PROJECT = project_pair["resolver"]
    try:
        yield project_pair
    finally:
        project_files._GET_CURRENT_PROJECT = original


# --------------------------------------------------------------------------- #
# LIST
# --------------------------------------------------------------------------- #
def test_list_types_of_every_entry_are_files_and_dirs(project_pair, _with_resolver):
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django.views import project_list

    # Act
    payload = _j(project_list(_request_for(project_pair["user_a"], "")))
    types = {e["name"]: e["type"] for e in payload["entries"]}

    # Assert -- one-level listing: the root holds the dir + two files; the
    # file nested in sub/ is NOT listed here (it belongs to the "sub" descent).
    assert types == {
        "sub": "dir",
        "shared.txt": "file",
        "A_secret.txt": "file",
    }


def test_list_is_scoped_to_the_requester_project_not_the_other(project_pair, _with_resolver):
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django.views import project_list

    # Act
    payload = _j(project_list(_request_for(project_pair["user_a"], "")))
    names = {e["name"] for e in payload["entries"]}

    # Assert -- A's own secret is listed, B's is not (cross-tenant isolation).
    assert ("A_secret.txt" in names) and ("B_secret.txt" not in names)


def test_list_surfaces_project_identity_not_model_shape(project_pair, _with_resolver):
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django.views import project_list

    # Act
    payload = _j(project_list(_request_for(project_pair["user_a"], "")))
    project = payload["project"]

    # Assert
    assert project == {"id": "id-A", "slug": "A", "name": "Project A"}


def test_list_descends_into_a_subdirectory(project_pair, _with_resolver):
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django.views import project_list

    # Act
    payload = _j(project_list(_request_for(project_pair["user_a"], "sub")))
    names = {e["name"] for e in payload["entries"]}
    requested_path = payload["path"]

    # Assert
    assert names == {"inner.txt"} and requested_path == "sub"


def test_list_of_missing_dir_is_not_found_404(project_pair, _with_resolver):
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django.views import project_list

    # Act
    response = project_list(_request_for(project_pair["user_a"], "does-not-exist"))
    result = (response.status_code, _j(response)["error"])

    # Assert
    assert result == (404, "project_not_found")


def test_list_absolute_path_denied_403(project_pair, _with_resolver):
    """An absolute ``?path=`` escapes the project root -> fail closed."""
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django.views import project_list

    # Act
    response = project_list(_request_for(project_pair["user_a"], "/etc/passwd"))
    result = (response.status_code, _j(response)["error"])

    # Assert
    assert result == (403, "permission_denied")


def test_list_traversal_denied_403(project_pair, _with_resolver):
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django.views import project_list

    # Act
    response = project_list(_request_for(project_pair["user_a"], "../proj_B"))
    result = (response.status_code, _j(response)["error"])

    # Assert
    assert result == (403, "permission_denied")


# --------------------------------------------------------------------------- #
# READ  (+ the cross-user isolation property)
# --------------------------------------------------------------------------- #
def test_read_own_file_returns_content(project_pair, _with_resolver):
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django.views import project_read

    # Act
    payload = _j(project_read(_request_for(project_pair["user_a"], "A_secret.txt")))
    result = (
        payload["project"]["slug"],
        "TOPSECRET-A" in payload["content"],
        payload["path"],
    )

    # Assert
    assert result == ("A", True, "A_secret.txt")


def test_cross_user_denied_cannot_read_other_users_file(
    project_pair, _with_resolver
):
    """Bob resolving to project B cannot read Alice's A_secret.txt.

    The heart of the "no second user/project model" contract: the denial is a
    property of the hub resolver scoping Bob to B's root, so a path that exists
    in A is simply ``not_found`` under B -- never A's bytes.
    """
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django.views import project_read

    # Act
    response = project_read(_request_for(project_pair["user_b"], "A_secret.txt"))
    body = response.content.decode()
    result = (response.status_code, _j(response)["error"], "TOPSECRET-A" in body)

    # Assert
    assert result == (404, "project_not_found", False)


def test_cross_user_same_relative_path_returns_own_content(
    project_pair, _with_resolver
):
    """The same relative path returns each project's bytes across user switches."""
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django.views import project_read

    (project_pair["proj_a"]._root / "shared.txt").write_text(
        "only project A\n", encoding="utf-8"
    )
    (project_pair["proj_b"]._root / "shared.txt").write_text(
        "only project B\n", encoding="utf-8"
    )

    # Act
    result = []
    for user_key in ("user_a", "user_b", "user_a"):
        response = project_read(_request_for(project_pair[user_key], "shared.txt"))
        payload = _j(response)
        result.append(
            (response.status_code, payload["project"]["slug"], payload["content"])
        )

    # Assert
    assert result == [
        (200, "A", "only project A\n"),
        (200, "B", "only project B\n"),
        (200, "A", "only project A\n"),
    ]


def test_read_nonexistent_file_is_404(project_pair, _with_resolver):
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django.views import project_read

    # Act
    response = project_read(_request_for(project_pair["user_a"], "nope.txt"))
    result = (response.status_code, _j(response)["error"])

    # Assert
    assert result == (404, "project_not_found")


def test_read_traversal_denied_403(project_pair, _with_resolver):
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django.views import project_read

    # Act
    response = project_read(
        _request_for(project_pair["user_a"], "../proj_B/B_secret.txt")
    )
    result = (response.status_code, _j(response)["error"])

    # Assert
    assert result == (403, "permission_denied")


def test_read_binary_file_is_not_text_400(project_pair, _with_resolver):
    """A non-UTF-8 artifact is not a text file -> 400, pointing at download."""
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django.views import project_read

    (project_pair["proj_a"]._root / "blob.bin").write_bytes(b"\x00\x01\x02\xff\xfe")

    # Act
    response = project_read(_request_for(project_pair["user_a"], "blob.bin"))
    result = (response.status_code, _j(response)["error"])

    # Assert
    assert result == (400, "invalid_path")


def test_read_on_directory_is_400_not_bare_500(project_pair, _with_resolver):
    """Regression: read of a directory is a typed 400 (NotAFile), never the
    IsADirectoryError -> bare 500 the "no bare 500" rule forbids."""
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django.views import project_read

    # Act
    response = project_read(_request_for(project_pair["user_a"], "sub"))
    result = (response.status_code, _j(response)["error"])

    # Assert
    assert result == (400, "not_a_file")


# --------------------------------------------------------------------------- #
# DOWNLOAD
# --------------------------------------------------------------------------- #
def test_download_streams_exact_bytes(project_pair, _with_resolver):
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django.views import project_download

    (project_pair["proj_a"]._root / "data.csv").write_bytes(b"a,b\n1,2\n")

    # Act
    response = project_download(_request_for(project_pair["user_a"], "data.csv"))
    result = (response.status_code, response.content)

    # Assert
    assert result == (200, b"a,b\n1,2\n")


def test_download_sets_safe_attachment_disposition(project_pair, _with_resolver):
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django.views import project_download

    (project_pair["proj_a"]._root / "data.csv").write_bytes(b"a,b\n1,2\n")

    # Act
    response = project_download(_request_for(project_pair["user_a"], "data.csv"))
    disposition = response["Content-Disposition"]
    is_attachment = disposition.startswith("attachment") and "data.csv" in disposition
    result = (is_attachment, response["Content-Type"])

    # Assert -- an attachment (not inline) with a sniffed, not injected, name.
    assert result == (True, "text/csv")


def test_download_of_missing_is_404(project_pair, _with_resolver):
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django.views import project_download

    # Act
    response = project_download(_request_for(project_pair["user_a"], "ghost.bin"))
    result = (response.status_code, _j(response)["error"])

    # Assert
    assert result == (404, "project_not_found")


# --------------------------------------------------------------------------- #
# NO PROJECT / ANONYMOUS -> typed 404, never 500
# --------------------------------------------------------------------------- #
def test_anonymous_request_is_no_project_404(project_pair, _with_resolver):
    _boot_django_for_storage_gui()
    # Arrange
    from django.test import RequestFactory
    from scitex_storage._django.views import project_list

    request = RequestFactory().get("/storage/api/list", {"path": ""})
    request.user = None  # anonymous

    # Act
    response = project_list(request)
    result = (response.status_code, _j(response)["error"])

    # Assert
    assert result == (404, "no_project")


def test_no_resolved_project_is_404(tmp_path):
    """A hub where get_current_project returns None (user has no project)."""
    _boot_django_for_storage_gui()
    # Arrange
    from django.test import RequestFactory
    from scitex_storage._django import project_files
    from scitex_storage._django.views import project_list

    def fake(request, user=None):
        return None

    original = project_files._GET_CURRENT_PROJECT
    project_files._GET_CURRENT_PROJECT = fake

    # Act
    try:
        request = RequestFactory().get("/storage/api/list", {"path": ""})
        request.user = _User("carol")
        response = project_list(request)
    finally:
        project_files._GET_CURRENT_PROJECT = original
    result = (response.status_code, _j(response)["error"])

    # Assert
    assert result == (404, "no_project")


def test_standalone_no_hub_is_no_project_404():
    """Under the standalone launcher no host provider is registered, so
    the resolver degrades to no_project (404), not a ModuleNotFoundError 500.
    The seam defaults to None (nothing injected) and no hub module imports.
    """
    _boot_django_for_storage_gui()
    # Arrange
    from django.test import RequestFactory
    from scitex_storage._django import project_files
    from scitex_storage._django.views import project_list

    request = RequestFactory().get("/storage/api/list", {"path": ""})
    request.user = _User("dave")

    # Act
    response = project_list(request)
    result = (response.status_code, _j(response)["error"])

    # Assert
    assert result == (404, "no_project")


# --------------------------------------------------------------------------- #
# WRITE  (compass §14 L493 write-half)
# --------------------------------------------------------------------------- #
def test_write_creates_a_nested_file(project_pair, _with_resolver):
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django.views import project_write

    # Act
    response = project_write(_post_request_for(project_pair["user_a"], {
        "path": "newdir/newfile.txt", "content": "hello write\n",
    }))
    written = (project_pair["proj_a"]._root / "newdir" / "newfile.txt")
    result = (
        response.status_code,
        _j(response)["path"],
        _j(response)["project"]["slug"],
        written.read_text(encoding="utf-8"),
    )

    # Assert
    assert result == (200, "newdir/newfile.txt", "A", "hello write\n")


def test_write_overwrites_an_existing_file_atomically(project_pair, _with_resolver):
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django.views import project_write

    # Act
    response = project_write(_post_request_for(project_pair["user_a"], {
        "path": "shared.txt", "content": "replaced\n",
    }))
    after = (project_pair["proj_a"]._root / "shared.txt").read_text(encoding="utf-8")
    leftovers = [
        p.name for p in project_pair["proj_a"]._root.iterdir()
        if p.name.startswith(".tmp_")
    ]
    result = (response.status_code, after, leftovers)

    # Assert -- replaced, and no temp file left behind (atomic replace).
    assert result == (200, "replaced\n", [])


def test_write_under_a_file_is_denied_403(project_pair, _with_resolver):
    """The characterized defect: a path whose ancestor is a FILE would make
    the SDK's mkdir(parents=True) raise FileExistsError -> a bare 500. Now it
    is a typed 403 before any disk access."""
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django.views import project_write

    # "shared.txt" is an existing file in A's root; writing under it is the
    # characterized FileExistsError -> bare-500 defect, now a typed 403.
    # Act
    response = project_write(_post_request_for(project_pair["user_a"], {
        "path": "shared.txt/inner.txt", "content": "x\n",
    }))
    result = (response.status_code, _j(response)["error"])

    # Assert
    assert result == (403, "permission_denied")


def test_write_traversal_denied_403(project_pair, _with_resolver):
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django.views import project_write

    # Act
    response = project_write(_post_request_for(project_pair["user_a"], {
        "path": "../proj_B/evil.txt", "content": "x\n",
    }))
    result = (response.status_code, _j(response)["error"])

    # Assert
    assert result == (403, "permission_denied")


def test_write_symlink_escape_denied_403(project_pair, _with_resolver):
    """A symlink INSIDE the project pointing OUTSIDE it must be denied.

    The target resolves outside the root, so os.replace would land the file
    outside the project. The guard's resolve() catches this.
    """
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django.views import project_write

    escape_target = project_pair["proj_b"]._root / "leaked.txt"
    link = project_pair["proj_a"]._root / "sneaky"
    link.symlink_to(project_pair["proj_b"]._root)

    # Act
    response = project_write(_post_request_for(project_pair["user_a"], {
        "path": "sneaky/leaked.txt", "content": "x\n",
    }))
    result = (response.status_code, _j(response)["error"], escape_target.exists())

    # Assert
    assert result == (403, "permission_denied", False)


def test_cross_user_cannot_write_into_another_project(project_pair, _with_resolver):
    """Bob (project B) writing a path that would land in A is denied by scope;
    A's tree is byte-identical afterwards."""
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django.views import project_write

    a_root = project_pair["proj_a"]._root
    a_before = sorted(str(p.relative_to(a_root)) for p in a_root.rglob("*"))

    # Act
    project_write(_post_request_for(project_pair["user_b"], {
        "path": "A_secret.txt", "content": "I stole this\n",
    }))
    a_after = sorted(str(p.relative_to(a_root)) for p in a_root.rglob("*"))
    result = (
        (a_root / "A_secret.txt").read_text(encoding="utf-8"),
        a_before == a_after,
    )

    # Assert -- A's file untouched and A's tree unchanged.
    assert result == ("TOPSECRET-A\n", True)


def test_write_missing_content_is_400(project_pair, _with_resolver):
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django.views import project_write

    # Act
    response = project_write(_post_request_for(project_pair["user_a"], {
        "path": "x.txt",
    }))
    result = (response.status_code, _j(response)["error"])

    # Assert
    assert result == (400, "invalid_path")


def test_write_invalid_json_is_400(project_pair, _with_resolver):
    _boot_django_for_storage_gui()
    # Arrange
    from django.test import RequestFactory
    from scitex_storage._django.views import project_write

    request = RequestFactory().post(
        "/storage/api/write", data="{not json", content_type="application/json"
    )
    request.user = project_pair["user_a"]

    # Act
    response = project_write(request)
    result = (response.status_code, _j(response)["error"])

    # Assert
    assert result == (400, "invalid_path")


def test_write_disk_full_error_is_typed_507_not_bare(project_pair, _with_resolver):
    """The disk-full failure is TYPED (507 ``disk_full``), not a bare 500.

    The actual ENOSPC trigger is environmental (a genuinely full disk) and
    cannot be honestly forced here -- and PA-306 bans mocking. So this test
    proves the CONTRACT instead: ``DiskFull`` is a ``StorageFileError`` whose
    code/status map to a 507 JSON response (not an unhandled traceback), and
    ``STATUS_BY_CODE`` carries it. The view's ``except OSError: if errno==28:
    raise DiskFull`` is the environmental branch this contract documents.
    """
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django import project_files

    err = project_files.DiskFull("no space left on device")

    # Act
    result = (
        isinstance(err, project_files.StorageFileError),
        err.code,
        err.status,
        project_files.STATUS_BY_CODE["disk_full"],
    )

    # Assert
    assert result == (True, "disk_full", 507, 507)


def test_write_on_anonymous_request_is_no_project_404(project_pair, _with_resolver):
    _boot_django_for_storage_gui()
    # Arrange
    from django.test import RequestFactory
    from scitex_storage._django.views import project_write

    data = json.dumps({"path": "x.txt", "content": "y"})
    request = RequestFactory().post("/storage/api/write", data=data, content_type="application/json")
    request.user = None  # anonymous

    # Act
    response = project_write(request)
    result = (response.status_code, _j(response)["error"])

    # Assert
    assert result == (404, "no_project")


# --------------------------------------------------------------------------- #
# RENAME / MOVE  (compass §14 L494)
# --------------------------------------------------------------------------- #
def test_rename_same_directory(project_pair, _with_resolver):
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django.views import project_rename

    root = project_pair["proj_a"]._root
    (root / "orig.txt").write_text("move me\n", encoding="utf-8")

    # Act
    response = project_rename(_post_to(
        project_pair["user_a"], "/storage/api/rename",
        {"old_path": "orig.txt", "new_path": "renamed.txt"},
    ))
    result = (
        response.status_code,
        (root / "renamed.txt").exists(),
        (root / "orig.txt").exists(),
        _j(response)["from"],
        _j(response)["to"],
    )

    # Assert
    assert result == (200, True, False, "orig.txt", "renamed.txt")


def test_move_cross_directory(project_pair, _with_resolver):
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django.views import project_rename

    root = project_pair["proj_a"]._root
    (root / "orig.txt").write_text("moved\n", encoding="utf-8")

    # Act
    response = project_rename(_post_to(
        project_pair["user_a"], "/storage/api/rename",
        {"old_path": "orig.txt", "new_path": "sub/moved.txt"},
    ))
    result = (
        response.status_code,
        (root / "sub" / "moved.txt").exists(),
        (root / "orig.txt").exists(),
    )

    # Assert
    assert result == (200, True, False)


def test_rename_over_existing_file_is_409(project_pair, _with_resolver):
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django.views import project_rename

    root = project_pair["proj_a"]._root
    (root / "a.txt").write_text("a\n", encoding="utf-8")
    (root / "b.txt").write_text("b\n", encoding="utf-8")

    # Act
    response = project_rename(_post_to(
        project_pair["user_a"], "/storage/api/rename",
        {"old_path": "a.txt", "new_path": "b.txt"},
    ))
    result = (response.status_code, _j(response)["error"])

    # Assert
    assert result == (409, "file_conflict")


def test_rename_missing_source_is_404(project_pair, _with_resolver):
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django.views import project_rename

    # Act
    response = project_rename(_post_to(
        project_pair["user_a"], "/storage/api/rename",
        {"old_path": "ghost.txt", "new_path": "x.txt"},
    ))
    result = (response.status_code, _j(response)["error"])

    # Assert
    assert result == (404, "project_not_found")


def test_rename_source_directory_moves_folder(project_pair, _with_resolver):
    """L495: a directory source is renamed/moved (folder rename, no longer denied)."""
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django.views import project_rename

    root = project_pair["proj_a"]._root
    (root / "sub" / "inner.txt").write_text("i\n", encoding="utf-8")

    # Act
    response = project_rename(_post_to(
        project_pair["user_a"], "/storage/api/rename",
        {"old_path": "sub", "new_path": "sub2"},
    ))
    result = (
        response.status_code,
        (root / "sub2" / "inner.txt").exists(),
        (root / "sub").exists(),
    )

    # Assert
    assert result == (200, True, False)


def test_rename_traversal_source_denied_403(project_pair, _with_resolver):
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django.views import project_rename

    # Act
    response = project_rename(_post_to(
        project_pair["user_a"], "/storage/api/rename",
        {"old_path": "../proj_B/A_secret.txt", "new_path": "stolen.txt"},
    ))
    result = (response.status_code, _j(response)["error"])

    # Assert
    assert result == (403, "permission_denied")


def test_rename_traversal_dest_denied_403(project_pair, _with_resolver):
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django.views import project_rename

    (project_pair["proj_a"]._root / "src.txt").write_text("s\n", encoding="utf-8")

    # Act
    response = project_rename(_post_to(
        project_pair["user_a"], "/storage/api/rename",
        {"old_path": "src.txt", "new_path": "../proj_B/pwned.txt"},
    ))
    result = (response.status_code, _j(response)["error"])

    # Assert
    assert result == (403, "permission_denied")


def test_rename_symlink_escape_denied_403(project_pair, _with_resolver):
    """A symlink source that resolves outside the root is denied."""
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django.views import project_rename

    link = project_pair["proj_a"]._root / "sneaky"
    link.symlink_to(project_pair["proj_b"]._root / "B_secret.txt")

    # Act
    response = project_rename(_post_to(
        project_pair["user_a"], "/storage/api/rename",
        {"old_path": "sneaky", "new_path": "renamed.txt"},
    ))
    result = (response.status_code, _j(response)["error"])

    # Assert
    assert result == (403, "permission_denied")


def test_rename_cross_user_denied(project_pair, _with_resolver):
    """Bob cannot rename a file that lives in Alice's project (scope)."""
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django.views import project_rename

    a_root = project_pair["proj_a"]._root

    # Act
    response = project_rename(_post_to(
        project_pair["user_b"], "/storage/api/rename",
        {"old_path": "A_secret.txt", "new_path": "b_stole.txt"},
    ))
    a_after = (a_root / "A_secret.txt").exists()
    result = (response.status_code, _j(response)["error"], a_after)

    # Assert -- Bob's rename lands in B (not found) or is denied; A untouched.
    assert result[0] in (403, 404) and result[2] is True


def test_rename_missing_paths_is_400(project_pair, _with_resolver):
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django.views import project_rename

    # Act
    response = project_rename(_post_to(
        project_pair["user_a"], "/storage/api/rename",
        {"old_path": "x.txt"},
    ))
    result = (response.status_code, _j(response)["error"])

    # Assert
    assert result == (400, "invalid_path")


# --------------------------------------------------------------------------- #
# DELETE  (compass §14 L494)
# --------------------------------------------------------------------------- #
def test_delete_removes_the_file(project_pair, _with_resolver):
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django.views import project_delete

    root = project_pair["proj_a"]._root
    (root / "doomed.txt").write_text("bye\n", encoding="utf-8")

    # Act
    response = project_delete(_post_to(
        project_pair["user_a"], "/storage/api/delete",
        {"path": "doomed.txt"},
    ))
    result = (response.status_code, (root / "doomed.txt").exists())

    # Assert
    assert result == (200, False)


def test_delete_missing_is_404(project_pair, _with_resolver):
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django.views import project_delete

    # Act
    response = project_delete(_post_to(
        project_pair["user_a"], "/storage/api/delete",
        {"path": "ghost.txt"},
    ))
    result = (response.status_code, _j(response)["error"])

    # Assert
    assert result == (404, "project_not_found")


def test_delete_directory_removes_folder_recursively(project_pair, _with_resolver):
    """L495: deleting a directory removes it recursively (no longer denied)."""
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django.views import project_delete

    root = project_pair["proj_a"]._root

    # Act
    response = project_delete(_post_to(
        project_pair["user_a"], "/storage/api/delete",
        {"path": "sub"},
    ))
    result = (response.status_code, (root / "sub").exists())

    # Assert
    assert result == (200, False)


def test_delete_traversal_denied_403(project_pair, _with_resolver):
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django.views import project_delete

    # Act
    response = project_delete(_post_to(
        project_pair["user_a"], "/storage/api/delete",
        {"path": "../proj_B/B_secret.txt"},
    ))
    result = (response.status_code, _j(response)["error"])

    # Assert
    assert result == (403, "permission_denied")


def test_delete_symlink_to_outside_file_unlinks_only_link(project_pair, _with_resolver):
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django.views import project_delete

    outside = project_pair["proj_b"]._root / "B_secret.txt"
    link = project_pair["proj_a"]._root / "sneaky"
    link.symlink_to(outside)

    # Act
    response = project_delete(_post_to(
        project_pair["user_a"], "/storage/api/delete",
        {"path": "sneaky"},
    ))
    result = (response.status_code, os.path.lexists(link), outside.read_text())

    # Assert
    assert result == (200, False, "TOPSECRET-B\n")


def test_delete_cross_user_cannot_touch_other_project(project_pair, _with_resolver):
    """Bob deleting a path that lives in A's project leaves A untouched."""
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django.views import project_delete

    a_root = project_pair["proj_a"]._root

    # Act
    project_delete(_post_to(
        project_pair["user_b"], "/storage/api/delete",
        {"path": "A_secret.txt"},
    ))
    result = (a_root / "A_secret.txt").exists()

    # Assert
    assert result is True


def test_delete_missing_path_is_400(project_pair, _with_resolver):
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django.views import project_delete

    # Act
    response = project_delete(_post_to(
        project_pair["user_a"], "/storage/api/delete",
        {},
    ))
    result = (response.status_code, _j(response)["error"])

    # Assert
    assert result == (400, "invalid_path")


def test_rename_on_anonymous_request_is_no_project_404(project_pair, _with_resolver):
    _boot_django_for_storage_gui()
    # Arrange
    from django.test import RequestFactory
    from scitex_storage._django.views import project_rename

    data = json.dumps({"old_path": "a", "new_path": "b"})
    request = RequestFactory().post("/storage/api/rename", data=data, content_type="application/json")
    request.user = None

    # Act
    response = project_rename(request)
    result = (response.status_code, _j(response)["error"])

    # Assert
    assert result == (404, "no_project")


# --------------------------------------------------------------------------- #
# FOLDER OPERATIONS  (compass line 495 / card "L496")
# mkdir (create) + folder rename/move + folder delete
# --------------------------------------------------------------------------- #
def test_mkdir_creates_a_nested_directory(project_pair, _with_resolver):
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django.views import project_mkdir

    root = project_pair["proj_a"]._root

    # Act
    response = project_mkdir(_post_to(
        project_pair["user_a"], "/storage/api/mkdir",
        {"path": "data/raw/nested"},
    ))
    result = (
        response.status_code,
        (root / "data" / "raw" / "nested").is_dir(),
        _j(response)["path"],
        _j(response)["project"]["slug"],
    )

    # Assert
    assert result == (200, True, "data/raw/nested", "A")


def test_mkdir_existing_directory_is_409(project_pair, _with_resolver):
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django.views import project_mkdir

    # "sub" already exists in A's project.
    # Act
    response = project_mkdir(_post_to(
        project_pair["user_a"], "/storage/api/mkdir",
        {"path": "sub"},
    ))
    result = (response.status_code, _j(response)["error"])

    # Assert
    assert result == (409, "file_conflict")


def test_mkdir_over_a_file_is_400(project_pair, _with_resolver):
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django.views import project_mkdir

    # "shared.txt" is an existing file in A's root.
    # Act
    response = project_mkdir(_post_to(
        project_pair["user_a"], "/storage/api/mkdir",
        {"path": "shared.txt"},
    ))
    result = (response.status_code, _j(response)["error"])

    # Assert
    assert result == (400, "not_a_file")


def test_mkdir_traversal_denied_403(project_pair, _with_resolver):
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django.views import project_mkdir

    # Act
    response = project_mkdir(_post_to(
        project_pair["user_a"], "/storage/api/mkdir",
        {"path": "../proj_B/evil"},
    ))
    result = (response.status_code, _j(response)["error"])

    # Assert
    assert result == (403, "permission_denied")


def test_mkdir_absolute_path_denied_403(project_pair, _with_resolver):
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django.views import project_mkdir

    # Act
    response = project_mkdir(_post_to(
        project_pair["user_a"], "/storage/api/mkdir",
        {"path": "/etc/evil"},
    ))
    result = (response.status_code, _j(response)["error"])

    # Assert
    assert result == (403, "permission_denied")


def test_mkdir_symlink_escape_denied_403(project_pair, _with_resolver):
    """mkdir under a symlink that resolves outside the project is denied."""
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django.views import project_mkdir

    link = project_pair["proj_a"]._root / "sneaky"
    link.symlink_to(project_pair["proj_b"]._root)

    # Act
    response = project_mkdir(_post_to(
        project_pair["user_a"], "/storage/api/mkdir",
        {"path": "sneaky/newdir"},
    ))
    result = (response.status_code, _j(response)["error"])

    # Assert
    assert result == (403, "permission_denied")


def test_mkdir_under_file_denied_403(project_pair, _with_resolver):
    """mkdir whose ancestor is a file (shared.txt) -> the characterized
    FileExistsError class, now a typed 403 before any disk access."""
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django.views import project_mkdir

    # Act
    response = project_mkdir(_post_to(
        project_pair["user_a"], "/storage/api/mkdir",
        {"path": "shared.txt/newdir"},
    ))
    result = (response.status_code, _j(response)["error"])

    # Assert
    assert result == (403, "permission_denied")


def test_mkdir_missing_path_is_400(project_pair, _with_resolver):
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django.views import project_mkdir

    # Act
    response = project_mkdir(_post_to(
        project_pair["user_a"], "/storage/api/mkdir",
        {},
    ))
    result = (response.status_code, _j(response)["error"])

    # Assert
    assert result == (400, "invalid_path")


def test_mkdir_cross_user_scoped_to_own_project(project_pair, _with_resolver):
    """Bob's mkdir lands in B's project; A's tree is byte-identical."""
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django.views import project_mkdir

    a_root = project_pair["proj_a"]._root
    a_before = sorted(str(p.relative_to(a_root)) for p in a_root.rglob("*"))

    # Act
    response = project_mkdir(_post_to(
        project_pair["user_b"], "/storage/api/mkdir",
        {"path": "B_newdir"},
    ))
    a_after = sorted(str(p.relative_to(a_root)) for p in a_root.rglob("*"))
    b_dir = (project_pair["proj_b"]._root / "B_newdir")
    result = (response.status_code, b_dir.is_dir(), a_before == a_after)

    # Assert
    assert result == (200, True, True)


def test_mkdir_on_anonymous_request_is_no_project_404(project_pair, _with_resolver):
    _boot_django_for_storage_gui()
    # Arrange
    from django.test import RequestFactory
    from scitex_storage._django.views import project_mkdir

    data = json.dumps({"path": "x"})
    request = RequestFactory().post("/storage/api/mkdir", data=data, content_type="application/json")
    request.user = None

    # Act
    response = project_mkdir(request)
    result = (response.status_code, _j(response)["error"])

    # Assert
    assert result == (404, "no_project")


# ---- folder rename/move regression (L494 now operates on dirs) ----
def test_rename_folder_cross_directory(project_pair, _with_resolver):
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django.views import project_rename

    root = project_pair["proj_a"]._root
    (root / "sub" / "inner.txt").write_text("i\n", encoding="utf-8")

    # Act
    response = project_rename(_post_to(
        project_pair["user_a"], "/storage/api/rename",
        {"old_path": "sub", "new_path": "data/sub_moved"},
    ))
    result = (
        response.status_code,
        (root / "data" / "sub_moved" / "inner.txt").exists(),
        (root / "sub").exists(),
    )

    # Assert
    assert result == (200, True, False)


def test_rename_folder_over_existing_dir_is_409(project_pair, _with_resolver):
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django.views import project_rename

    (project_pair["proj_a"]._root / "other").mkdir()

    # Act
    response = project_rename(_post_to(
        project_pair["user_a"], "/storage/api/rename",
        {"old_path": "sub", "new_path": "other"},
    ))
    result = (response.status_code, _j(response)["error"])

    # Assert
    assert result == (409, "file_conflict")


def test_rename_folder_traversal_denied_403(project_pair, _with_resolver):
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django.views import project_rename

    # Act
    response = project_rename(_post_to(
        project_pair["user_a"], "/storage/api/rename",
        {"old_path": "sub", "new_path": "../proj_B/pwned_dir"},
    ))
    result = (response.status_code, _j(response)["error"])

    # Assert
    assert result == (403, "permission_denied")


# ---- folder delete regression (L494 now removes dirs recursively) ----
def test_delete_nested_folder_removes_all_contents(project_pair, _with_resolver):
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django.views import project_delete

    root = project_pair["proj_a"]._root
    (root / "sub" / "inner.txt").write_text("i\n", encoding="utf-8")
    (root / "sub" / "deep").mkdir()
    (root / "sub" / "deep" / "x.txt").write_text("x\n", encoding="utf-8")

    # Act
    response = project_delete(_post_to(
        project_pair["user_a"], "/storage/api/delete",
        {"path": "sub"},
    ))
    result = (
        response.status_code,
        (root / "sub").exists(),
        (root / "sub" / "inner.txt").exists(),
        (root / "sub" / "deep" / "x.txt").exists(),
    )

    # Assert
    assert result == (200, False, False, False)


def test_delete_folder_traversal_denied_403(project_pair, _with_resolver):
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django.views import project_delete

    # Act
    response = project_delete(_post_to(
        project_pair["user_a"], "/storage/api/delete",
        {"path": "../proj_B"},
    ))
    result = (response.status_code, _j(response)["error"])

    # Assert
    assert result == (403, "permission_denied")


def test_delete_symlink_to_outside_directory_unlinks_only_link(
    project_pair, _with_resolver
):
    """A final symlink is an entry, never a recursive-delete traversal."""
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django.views import project_delete

    link = project_pair["proj_a"]._root / "sneaky"
    link.symlink_to(project_pair["proj_b"]._root)

    # Act
    response = project_delete(_post_to(
        project_pair["user_a"], "/storage/api/delete",
        {"path": "sneaky"},
    ))
    b_intact = (project_pair["proj_b"]._root / "B_secret.txt").exists()
    result = (response.status_code, os.path.lexists(link), b_intact)

    # Assert
    assert result == (200, False, True)


@pytest.mark.parametrize("root_alias", [".", "./", "sub/..", "sub/../."])
def test_delete_refuses_every_project_root_alias(
    project_pair, _with_resolver, root_alias
):
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django.views import project_delete

    root = project_pair["proj_a"]._root

    # Act
    response = project_delete(_post_to(
        project_pair["user_a"], "/storage/api/delete", {"path": root_alias}
    ))
    result = (
        response.status_code,
        _j(response)["error"],
        root.exists(),
        (root / "A_secret.txt").exists(),
    )

    # Assert
    assert result == (403, "permission_denied", True, True)


def test_delete_symlink_to_in_project_directory_unlinks_only_link(
    project_pair, _with_resolver
):
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django.views import project_delete

    root = project_pair["proj_a"]._root
    link = root / "sub-link"
    link.symlink_to(root / "sub", target_is_directory=True)

    # Act
    response = project_delete(_post_to(
        project_pair["user_a"], "/storage/api/delete", {"path": "sub-link"}
    ))
    result = (
        response.status_code,
        os.path.lexists(link),
        (root / "sub" / "inner.txt").exists(),
    )

    # Assert
    assert result == (200, False, True)


def test_delete_final_symlink_chain_unlinks_only_named_link(
    project_pair, _with_resolver
):
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django.views import project_delete

    root = project_pair["proj_a"]._root
    first = root / "first-link"
    second = root / "second-link"
    first.symlink_to(root / "sub", target_is_directory=True)
    second.symlink_to(first, target_is_directory=True)

    # Act
    response = project_delete(_post_to(
        project_pair["user_a"], "/storage/api/delete", {"path": "second-link"}
    ))
    result = (
        response.status_code,
        os.path.lexists(second),
        first.is_symlink(),
        (root / "sub" / "inner.txt").exists(),
    )

    # Assert
    assert result == (200, False, True, True)


@pytest.mark.parametrize("outside", [False, True])
def test_delete_refuses_symlink_in_parent_chain(
    project_pair, _with_resolver, outside
):
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django.views import project_delete

    root = project_pair["proj_a"]._root
    target = project_pair["proj_b"]._root if outside else root / "sub"
    link = root / "parent-link"
    link.symlink_to(target, target_is_directory=True)
    protected = target / ("B_secret.txt" if outside else "inner.txt")

    # Act
    response = project_delete(_post_to(
        project_pair["user_a"],
        "/storage/api/delete",
        {"path": f"parent-link/{protected.name}"},
    ))
    result = (response.status_code, _j(response)["error"], protected.exists())

    # Assert
    assert result == (403, "permission_denied", True)


def test_delete_directory_symlink_swap_is_typed_and_never_follows_referent(
    project_pair, _with_resolver
):
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django.project_files import (
        FileConflict,
        _delete_directory_at,
    )

    root = project_pair["proj_a"]._root
    victim = root / "victim"
    victim.mkdir()
    (victim / "local.txt").write_text("local\n", encoding="utf-8")
    outside = project_pair["proj_b"]._root
    stale_stat = victim.stat(follow_symlinks=False)
    victim.rename(root / "moved-victim")
    victim.symlink_to(outside, target_is_directory=True)
    root_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)

    # Act
    try:
        _delete_directory_at(root_fd, "victim", "victim", stale_stat)
    except FileConflict as exc:
        error = (exc.status, exc.code)
    else:
        error = (None, None)
    finally:
        os.close(root_fd)
    result = (
        *error,
        (outside / "B_secret.txt").exists(),
        (root / "moved-victim" / "local.txt").exists(),
    )

    # Assert
    assert result == (409, "file_conflict", True, True)


def test_delete_root_symlink_swap_fails_before_opening_referent(
    project_pair, _with_resolver
):
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django.project_files import (
        StorageFileError,
        _open_verified_project_root,
    )

    root = project_pair["proj_a"]._root
    outside = project_pair["proj_b"]._root
    stale_stat = root.stat(follow_symlinks=False)
    root.rename(root.parent / "moved-project-a")
    root.symlink_to(outside, target_is_directory=True)

    # Act
    try:
        descriptor = _open_verified_project_root(root, stale_stat)
    except StorageFileError as exc:
        error = (exc.status, exc.code)
    else:
        os.close(descriptor)
        error = (None, None)
    result = (
        *error,
        (outside / "B_secret.txt").exists(),
        (root.parent / "moved-project-a" / "A_secret.txt").exists(),
    )

    # Assert
    assert result == (403, "permission_denied", True, True)


def test_delete_public_path_replacement_survives_staged_final_removal(
    project_pair, _with_resolver
):
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django.project_files import (
        _delete_staged_directory,
        _stage_directory_at,
    )

    root = project_pair["proj_a"]._root
    victim = root / "victim"
    victim.mkdir()
    (victim / "old.txt").write_text("old\n", encoding="utf-8")
    expected = victim.stat(follow_symlinks=False)
    parent_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    child_fd = os.open(victim, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    stage_fd, stage_name = _stage_directory_at(
        parent_fd, "victim", "victim", expected
    )
    victim.mkdir()
    (victim / "replacement.txt").write_text("new\n", encoding="utf-8")

    # Act
    try:
        _delete_staged_directory(
            parent_fd,
            child_fd,
            stage_fd,
            stage_name,
            "victim",
            expected,
        )
    finally:
        os.close(stage_fd)
        os.close(child_fd)
        os.close(parent_fd)
    result = (
        (victim / "replacement.txt").read_text(),
        (victim / "old.txt").exists(),
        list(root.glob(".scitex-storage-delete-*")),
    )

    # Assert
    assert result == ("new\n", False, [])


def test_delete_fails_closed_without_required_platform_primitives(
    project_pair, _with_resolver
):
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django.project_files import (
        WriteError,
        _require_safe_delete_primitives,
        _safe_delete_primitives_available,
    )

    available = _safe_delete_primitives_available(
        dir_fd_support=frozenset(),
        fd_support=frozenset(),
        follow_symlinks_support=frozenset(),
        has_flags=False,
    )

    # Act
    try:
        _require_safe_delete_primitives(available)
    except WriteError as exc:
        error = (exc.status, exc.code)
    else:
        error = (None, None)

    # Assert
    assert (available, error) == (False, (500, "write_error"))


def test_delete_folder_cross_user_cannot_touch_other_project(project_pair, _with_resolver):
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django.views import project_delete

    a_root = project_pair["proj_a"]._root

    # Act
    project_delete(_post_to(
        project_pair["user_b"], "/storage/api/delete",
        {"path": "sub"},
    ))
    result = (a_root / "sub").exists()

    # Assert -- A's directory survives Bob's delete (Bob is scoped to B).
    assert result is True


# Native error contracts use the declared resolver and SDK registration ports.
# Kernel quota exhaustion is not created here.  Real owned-directory access
# failures and a real UTF-8 encoding failure exercise write setup and cleanup.
def test_native_edquot_reaches_json_without_disclosing_os_filename(project_pair):
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django.project_files import StorageFileError, _raise_quota_error
    from scitex_storage._django.views import _json_error

    root = project_pair["proj_a"]._root
    native_error = OSError(errno.EDQUOT, "synthetic native quota error", str(root / "private-file"))
    # Act
    try:
        _raise_quota_error(native_error)
    except StorageFileError as exc:
        response = _json_error(exc)
        result = (response.status_code, _j(response)["error"], exc.__cause__ is native_error,
                  str(root) in _j(response)["message"])
    else:
        result = (None, None, False, True)
    # Assert
    assert result == (507, "quota_exceeded", True, False)


@pytest.mark.parametrize("number", [errno.ENOSPC, errno.EIO, errno.EACCES])
def test_native_nonquota_errors_are_not_reclassified(number):
    # Arrange
    from scitex_storage._django.project_files import _raise_quota_error

    native_error = OSError(number, "native non-quota error")
    # Act
    result = _raise_quota_error(native_error)
    # Assert
    assert result is None


def _prepare_write_access_failure(project_pair, phase):
    if os.geteuid() == 0:
        pytest.skip("Root bypasses owned-directory write permission; no identity changes made")
    protected = project_pair["proj_a"]._root / "protected"
    protected.mkdir()
    (protected / "result.txt").write_text("prior valid output", encoding="utf-8")
    relative = {"mkdir": "protected/new-folder/result.txt", "mkstemp": "protected/result.txt"}[phase]
    protected.chmod(0o500)
    return protected, relative


@pytest.mark.parametrize("phase", ["mkdir", "mkstemp"])
def test_real_write_setup_permission_failure_has_typed_api_error_and_no_partial_file(
    project_pair, _with_resolver, phase
):
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django.views import project_write

    protected, relative = _prepare_write_access_failure(project_pair, phase)
    request = _post_request_for(project_pair["user_a"], {"path": relative, "content": "replacement"})
    # Act
    try:
        response = project_write(request)
        result = (response.status_code, _j(response)["error"],
                  (protected / "result.txt").read_text(), sorted(p.name for p in protected.iterdir()))
    finally:
        protected.chmod(0o700)
    # Assert
    assert result == (500, "write_error", "prior valid output", ["result.txt"])


@pytest.mark.parametrize("phase", ["mkdir", "mkstemp"])
def test_real_write_setup_permission_failure_retains_native_errno(project_pair, _with_resolver, phase):
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django.project_files import StorageFileError, write_file

    protected, relative = _prepare_write_access_failure(project_pair, phase)
    request = _post_request_for(project_pair["user_a"], {})
    # Act
    try:
        try:
            write_file(request, relative, "replacement")
        except StorageFileError as exc:
            result = (exc.code, exc.__cause__.errno)
        else:
            result = (None, None)
    finally:
        protected.chmod(0o700)
    # Assert
    assert result == ("write_error", errno.EACCES)


def test_saving_a_file_keeps_its_mode(project_pair, _with_resolver):
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django.project_files import write_file

    target = project_pair["proj_a"]._root / "run.sh"
    target.write_text("#!/bin/sh")
    target.chmod(0o755)
    request = _post_request_for(project_pair["user_a"], {})
    # Act
    write_file(request, "run.sh", "#!/bin/sh\necho saved")
    # Assert
    assert target.stat().st_mode & 0o777 == 0o755


def test_real_midwrite_encoding_error_cleans_temp_and_preserves_prior_output(project_pair, _with_resolver):
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django.project_files import write_file

    root = project_pair["proj_a"]._root
    target = root / "result.txt"
    target.write_text("prior valid output", encoding="utf-8")
    request = _post_request_for(project_pair["user_a"], {})
    # Act
    try:
        write_file(request, "result.txt", "unencodable-\ud800")
    except UnicodeEncodeError as exc:
        kind = type(exc).__name__
    else:
        kind = None
    result = (kind, target.read_text(), list(root.glob(".tmp_*.writing")))
    # Assert
    assert result == ("UnicodeEncodeError", "prior valid output", [])


@pytest.fixture
def _native_capacity_sdk():
    """Register a hand-rolled backend through the existing public SDK port."""
    from scitex_sdk.app import sdk

    previous_backend = sdk._registry.get("cloud")
    previous_token = os.environ.get("SCITEX_API_TOKEN")

    def install(number):
        calls = []

        class NativeFailureBackend:
            def read(self, path, *, binary=False):
                calls.append("read")
                raise OSError(number, "synthetic backend native error")

            def rename(self, source, destination):
                calls.append("rename")
                raise OSError(number, "synthetic backend native error")

        sdk.register_backend("cloud", lambda root, **kwargs: NativeFailureBackend())
        os.environ["SCITEX_API_TOKEN"] = "synthetic-registered-backend"
        return calls

    try:
        yield install
    finally:
        if previous_backend is None:
            sdk._registry.pop("cloud", None)
        else:
            sdk.register_backend("cloud", previous_backend)
        if previous_token is None:
            os.environ.pop("SCITEX_API_TOKEN", None)
        else:
            os.environ["SCITEX_API_TOKEN"] = previous_token


@pytest.mark.parametrize("number,code", [(errno.EDQUOT, "quota_exceeded"), (errno.ENOSPC, "disk_full")])
def test_registered_sdk_read_native_capacity_error_is_typed(
    project_pair, _with_resolver, _native_capacity_sdk, number, code
):
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django.views import project_read

    calls = _native_capacity_sdk(number)
    request = _request_for(project_pair["user_a"], "shared.txt")
    # Act
    response = project_read(request)
    result = (response.status_code, _j(response)["error"], calls)
    # Assert
    assert result == (507, code, ["read"])


@pytest.mark.parametrize("number,code", [(errno.EDQUOT, "quota_exceeded"), (errno.ENOSPC, "disk_full")])
def test_registered_sdk_rename_native_capacity_error_preserves_source(
    project_pair, _with_resolver, _native_capacity_sdk, number, code
):
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django.views import project_rename

    root = project_pair["proj_a"]._root
    calls = _native_capacity_sdk(number)
    request = _post_to(project_pair["user_a"], "/api/rename", {"old_path": "shared.txt", "new_path": "moved.txt"})
    # Act
    response = project_rename(request)
    result = (response.status_code, _j(response)["error"], calls,
              (root / "shared.txt").read_text(), (root / "moved.txt").exists())
    # Assert
    assert result == (507, code, ["rename"], "common line\n", False)


class _PermissionProject(_Project):
    """Fake Hub project with the inspected owner/write/admin edit policy.

    Reference: Hub project_methods.py can_edit, source SHA256 ff5e9ac7d5edc6ba
    343c05191df779d08603d51f6a46221c4eaa6e997dce9992. No real ORM is used.
    """

    def __init__(self, root, owner, permission):
        super().__init__("shared-project", "shared", "Shared project", root)
        self.owner = owner
        self.permission = permission
        self.path_calls = 0
        self.edit_calls = 0

    def get_local_path(self):
        self.path_calls += 1
        return self._root

    def can_edit(self, user):
        self.edit_calls += 1
        if not user or not user.is_authenticated:
            return False
        if user == self.owner:
            return True
        return self.permission in ["write", "admin"]


class _PermissionLookupFailure(_PermissionProject):
    def __getattribute__(self, name):
        if name == "can_edit":
            raise RuntimeError("Permission attribute unavailable")
        return super().__getattribute__(name)


def _unknown_permission(*args):
    raise RuntimeError("Permission service unavailable")


def _permission_case(project_pair, mode):
    from types import SimpleNamespace

    root = project_pair["proj_a"]._root
    owner = project_pair["user_a"]
    user = owner if mode == "owner" else project_pair["user_b"]
    project_type = _PermissionLookupFailure if mode == "lookup_raises" else _PermissionProject
    project = project_type(root, owner, mode)
    traced = project
    if mode == "missing":
        project = SimpleNamespace(id=project.id, slug=project.slug, name=project.name,
                                  get_local_path=project.get_local_path)
    elif mode == "not_callable":
        project.can_edit = True
    elif mode == "none":
        project.can_edit = lambda user: None
    elif mode == "integer":
        project.can_edit = lambda user: 1
    elif mode == "string":
        project.can_edit = lambda user: "write"
    elif mode == "raises":
        project.can_edit = _unknown_permission
    return SimpleNamespace(root=root, project=project, traced=traced, user=user)


@pytest.fixture
def _permission_ports():
    """Use the declared resolver and public backend registration ports."""
    from scitex_sdk.app import sdk
    from scitex_sdk.app.sdk._filesystem import FileSystemBackend
    from scitex_storage._django import project_files

    previous_resolver = project_files._GET_CURRENT_PROJECT
    previous_backend = sdk._registry.get("cloud")
    previous_token = os.environ.get("SCITEX_API_TOKEN")
    calls = {"resolver": [], "backend": []}

    def factory(root, **kwargs):
        calls["backend"].append(str(root))
        return FileSystemBackend(root)

    def install(case):
        def resolve(request, user=None):
            calls["resolver"].append(user)
            return case.project
        project_files._GET_CURRENT_PROJECT = resolve
        sdk.register_backend("cloud", factory)
        os.environ["SCITEX_API_TOKEN"] = "synthetic-registered-filesystem"
        return calls

    try:
        yield install
    finally:
        project_files._GET_CURRENT_PROJECT = previous_resolver
        if previous_backend is None:
            sdk._registry.pop("cloud", None)
        else:
            sdk.register_backend("cloud", previous_backend)
        if previous_token is None:
            os.environ.pop("SCITEX_API_TOKEN", None)
        else:
            os.environ["SCITEX_API_TOKEN"] = previous_token


def _permission_mutation(case, operation):
    from scitex_storage._django import views

    function, body = {
        "write": (views.project_write, {"path": "shared.txt", "content": "edited"}),
        "rename": (views.project_rename, {"old_path": "shared.txt", "new_path": "moved.txt"}),
        "delete": (views.project_delete, {"path": "shared.txt"}),
        "mkdir": (views.project_mkdir, {"path": "new-folder"}),
    }[operation]
    return function(_post_to(case.user, "/api/" + operation, body))


def _permission_snapshot(root):
    return tuple((str(path.relative_to(root)), path.is_dir(),
                  path.read_bytes() if path.is_file() else None)
                 for path in sorted(root.rglob("*")))


@pytest.mark.parametrize("operation", ["write", "rename", "delete", "mkdir"])
@pytest.mark.parametrize("role", ["owner", "write", "admin"])
def test_editable_hub_project_allows_native_mutations(project_pair, _permission_ports, operation, role):
    _boot_django_for_storage_gui()
    # Arrange
    case = _permission_case(project_pair, role)
    _permission_ports(case)
    # Act
    response = _permission_mutation(case, operation)
    observed = {"write": (case.root / "shared.txt").read_text() if (case.root / "shared.txt").exists() else None,
                "rename": (case.root / "moved.txt").exists(),
                "delete": not (case.root / "shared.txt").exists(),
                "mkdir": (case.root / "new-folder").is_dir()}[operation]
    result = (response.status_code, observed, case.traced.edit_calls)
    # Assert
    assert result == (200, {"write": "edited", "rename": True, "delete": True, "mkdir": True}[operation], 1)


@pytest.mark.parametrize("operation", ["write", "rename", "delete", "mkdir"])
@pytest.mark.parametrize("role", ["read", "public", "unknown-role"])
def test_viewable_hub_project_without_edit_permission_cannot_mutate(
    project_pair, _permission_ports, operation, role
):
    _boot_django_for_storage_gui()
    # Arrange
    case = _permission_case(project_pair, role)
    calls = _permission_ports(case)
    before = _permission_snapshot(case.root)
    # Act
    response = _permission_mutation(case, operation)
    result = (response.status_code, _j(response)["error"], case.traced.path_calls,
              calls["backend"], len(calls["resolver"]), _permission_snapshot(case.root) == before)
    # Assert
    assert result == (403, "permission_denied", 0, [], 1, True)


@pytest.mark.parametrize("operation", ["write", "rename", "delete", "mkdir"])
@pytest.mark.parametrize("mode", ["missing", "not_callable", "none", "integer", "string", "raises", "lookup_raises"])
def test_unknown_edit_permission_fails_closed_before_paths_or_backend(
    project_pair, _permission_ports, operation, mode
):
    _boot_django_for_storage_gui()
    # Arrange
    case = _permission_case(project_pair, mode)
    calls = _permission_ports(case)
    before = _permission_snapshot(case.root)
    # Act
    response = _permission_mutation(case, operation)
    result = (response.status_code, _j(response)["error"], case.traced.path_calls,
              calls["backend"], _permission_snapshot(case.root) == before)
    # Assert
    assert result == (403, "permission_denied", 0, [], True)


@pytest.mark.parametrize("operation", ["write", "rename", "delete", "mkdir"])
def test_anonymous_mutations_keep_no_project_response_without_side_effects(project_pair, _permission_ports, operation):
    _boot_django_for_storage_gui()
    # Arrange
    case = _permission_case(project_pair, "read")
    case.user.is_authenticated = False
    calls = _permission_ports(case)
    before = _permission_snapshot(case.root)
    # Act
    response = _permission_mutation(case, operation)
    result = (response.status_code, _j(response)["error"], calls["resolver"], calls["backend"],
              case.traced.path_calls, _permission_snapshot(case.root) == before)
    # Assert
    assert result == (404, "no_project", [], [], 0, True)


@pytest.mark.parametrize("operation", ["write", "rename", "delete", "mkdir"])
def test_absent_project_keeps_standalone_no_project_semantics(project_pair, _permission_ports, operation):
    _boot_django_for_storage_gui()
    # Arrange
    case = _permission_case(project_pair, "read")
    case.project = None
    calls = _permission_ports(case)
    before = _permission_snapshot(case.root)
    # Act
    response = _permission_mutation(case, operation)
    result = (response.status_code, _j(response)["error"], calls["backend"],
              case.traced.path_calls, _permission_snapshot(case.root) == before)
    # Assert
    assert result == (404, "no_project", [], 0, True)


@pytest.mark.parametrize("operation", ["read", "download", "list"])
@pytest.mark.parametrize("role", ["read", "public", "raises"])
def test_read_operations_never_require_edit_permission(project_pair, _permission_ports, operation, role):
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django import views

    case = _permission_case(project_pair, role)
    _permission_ports(case)
    before = _permission_snapshot(case.root)
    functions = {"read": views.project_read, "download": views.project_download, "list": views.project_list}
    paths = {"read": "shared.txt", "download": "shared.txt", "list": ""}
    request = _request_for(case.user, paths[operation])
    # Act
    response = functions[operation](request)
    result = (response.status_code, case.traced.edit_calls, _permission_snapshot(case.root) == before)
    # Assert
    assert result == (200, 0, True)


@pytest.mark.parametrize("operation", ["write", "rename", "delete", "mkdir"])
def test_denied_selected_project_is_not_replaced_with_owned_fallback(project_pair, _permission_ports, operation):
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django import project_files

    case = _permission_case(project_pair, "read")
    calls = _permission_ports(case)
    owned = project_pair["proj_b"]
    before = (_permission_snapshot(case.root), _permission_snapshot(owned._root))

    def resolver(request, user=None):
        calls["resolver"].append(user)
        return case.project if len(calls["resolver"]) == 1 else owned

    project_files._GET_CURRENT_PROJECT = resolver
    # Act
    response = _permission_mutation(case, operation)
    result = (response.status_code, len(calls["resolver"]), case.traced.path_calls, calls["backend"],
              (_permission_snapshot(case.root), _permission_snapshot(owned._root)) == before)
    # Assert
    assert result == (403, 1, 0, [], True)


# --------------------------------------------------------------------------- #
# SDK-REGISTERED HOST CAPABILITIES (production resolver, no seam)
# --------------------------------------------------------------------------- #
# With no injected seam, ``resolve_project_scope`` resolves through the
# SDK-registered host capabilities: the project provider
# (``settings.SCITEX_PROJECT_PROVIDER`` via ``scitex_sdk.ui.project_scope``)
# for the authorized project id, and the storage capability
# (``settings.SCITEX_PROJECT_STORAGE``) for the on-disk root and the write
# permission. These tests prove that contract with fakes -- no database, no
# hub repo -- mirroring the reference bar (scitex-stats ``_projects``).


class _SdkEntry:
    def __init__(self, id, name, detail=""):
        self.id = id
        self.name = name
        self.detail = detail


class _SdkProvider:
    """Request-aware fake: each caller sees only their own entries."""

    def __init__(self, entries, last_visited):
        self._entries = entries
        self._last_visited = last_visited

    def list_projects(self, request):
        return [e for e in self._entries if e.detail == request.user.username]

    def last_visited(self, request):
        return self._last_visited

    def remember(self, request, project_id):
        pass


class _SdkStorage:
    def __init__(self, root, writable=True):
        self._root = root
        self._writable = writable

    def project_path(self, project_id, request):
        return self._root

    def can_write(self, project_id, request):
        return self._writable


def _sdk_host(provider, storage):
    """Register fake host capabilities; remove them afterwards (not a mock)."""
    import contextlib
    import sys
    import types

    from django.test import override_settings

    @contextlib.contextmanager
    def _installed():
        module = types.ModuleType("test_sdk_host_fakes")
        setattr(module, "Provider", provider)
        setattr(module, "Storage", storage)
        previous = sys.modules.get("test_sdk_host_fakes")
        sys.modules["test_sdk_host_fakes"] = module
        with override_settings(
            SCITEX_PROJECT_PROVIDER="test_sdk_host_fakes.Provider",
            SCITEX_PROJECT_STORAGE="test_sdk_host_fakes.Storage",
        ):
            try:
                yield
            finally:
                if previous is None:
                    del sys.modules["test_sdk_host_fakes"]
                else:
                    sys.modules["test_sdk_host_fakes"] = previous

    return _installed()


def _sdk_caps(tmp_path, writable=True, last_visited="alice/shared"):
    """A fake host (provider + storage) both callers can be resolved against."""
    entries = [
        _SdkEntry("alice/shared", "Shared", "alice"),
        _SdkEntry("bob/shared", "Shared", "bob"),
    ]
    root = tmp_path / "sdk_host_root"
    root.mkdir(parents=True, exist_ok=True)
    return _SdkProvider(entries, last_visited), _SdkStorage(str(root), writable)


def _sdk_request(username="alice", params=None):
    """A GET request with an authenticated user (params become ?project=)."""
    from django.test import RequestFactory

    request = RequestFactory().get("/storage/api/list", params or {})
    request.user = _User(username)
    return request


def test_sdk_path_resolves_last_visited_project(tmp_path):
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django import project_files

    provider, storage = _sdk_caps(tmp_path)
    # Act
    with _sdk_host(provider, storage):
        scope = project_files.resolve_project_scope(_sdk_request())
    result = (scope.project_id, scope.slug, scope.name)
    # Assert
    assert result == ("alice/shared", "shared", "Shared")


def test_sdk_path_honours_accessible_explicit_pick(tmp_path):
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django import project_files

    provider, storage = _sdk_caps(tmp_path)
    # Act
    with _sdk_host(provider, storage):
        scope = project_files.resolve_project_scope(
            _sdk_request(params={"project": "alice/shared"})
        )
    result = scope is not None and scope.project_id
    # Assert
    assert result == "alice/shared"


def test_sdk_path_denies_explicit_pick_unlisted_for_caller(tmp_path):
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django import project_files

    provider, storage = _sdk_caps(tmp_path)
    # Act
    with _sdk_host(provider, storage):
        scope = project_files.resolve_project_scope(
            _sdk_request(username="bob", params={"project": "alice/shared"})
        )
    # Assert
    assert scope is None


def test_sdk_path_require_edit_passes_on_literal_true(tmp_path):
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django import project_files

    provider, storage = _sdk_caps(tmp_path, writable=True)
    # Act
    with _sdk_host(provider, storage):
        scope = project_files.resolve_project_scope(_sdk_request(), require_edit=True)
    result = scope is not None and scope.project_id
    # Assert
    assert result == "alice/shared"


def test_sdk_path_require_edit_denies_truthy_non_true(tmp_path):
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django import project_files

    provider, storage = _sdk_caps(tmp_path, writable="false")
    # Act
    with _sdk_host(provider, storage):
        try:
            project_files.resolve_project_scope(_sdk_request(), require_edit=True)
            denied = False
        except project_files.PermissionDenied:
            denied = True
    # Assert
    assert denied is True


def test_sdk_path_require_edit_denies_false(tmp_path):
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django import project_files

    provider, storage = _sdk_caps(tmp_path, writable=False)
    # Act
    with _sdk_host(provider, storage):
        try:
            project_files.resolve_project_scope(_sdk_request(), require_edit=True)
            denied = False
        except project_files.PermissionDenied:
            denied = True
    # Assert
    assert denied is True


def test_sdk_path_reads_stay_open_when_not_writable(tmp_path):
    _boot_django_for_storage_gui()
    # Arrange
    from scitex_storage._django import project_files

    provider, storage = _sdk_caps(tmp_path, writable=False)
    # Act
    with _sdk_host(provider, storage):
        scope = project_files.resolve_project_scope(_sdk_request())
    result = scope is not None and scope.project_id
    # Assert
    assert result == "alice/shared"


def test_sdk_path_closed_without_registered_provider():
    _boot_django_for_storage_gui()
    # Arrange
    from django.test import override_settings

    from scitex_storage._django import project_files

    # Act
    with override_settings(SCITEX_PROJECT_PROVIDER="", SCITEX_PROJECT_STORAGE=""):
        scope = project_files.resolve_project_scope(_sdk_request())
    # Assert
    assert scope is None


def test_sdk_path_anonymous_is_closed(tmp_path):
    _boot_django_for_storage_gui()
    # Arrange
    from django.test import RequestFactory

    from scitex_storage._django import project_files

    provider, storage = _sdk_caps(tmp_path)
    request = RequestFactory().get("/storage/api/list")
    request.user = _User("anon")
    request.user.is_authenticated = False
    # Act
    with _sdk_host(provider, storage):
        scope = project_files.resolve_project_scope(request)
    # Assert
    assert scope is None
