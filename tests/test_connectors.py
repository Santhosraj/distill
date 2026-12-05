from __future__ import annotations

import base64
import json
import zipfile
from pathlib import Path
from typing import Any

import httpx

from distill.config import SourceConfig
from distill.connectors.folder import FolderConnector, split_front_matter
from distill.connectors.github import GitHubConnector
from distill.connectors.slack_export import SlackExportConnector
from distill.serve.answer import Answer, Citation
from distill.serve.slackbot import format_answer, thread_to_document


def _slack_export(root: Path) -> None:
    (root / "general").mkdir(parents=True)
    (root / "secret-proj").mkdir()
    (root / "users.json").write_text(json.dumps([
        {"id": "U1", "name": "ana", "profile": {"real_name": "Ana Lima"}},
        {"id": "U2", "name": "bo", "profile": {"real_name": "Bo Chen"}},
    ]))
    (root / "channels.json").write_text(json.dumps([{"id": "C1", "name": "general"}]))
    (root / "groups.json").write_text(json.dumps([{"id": "G1", "name": "secret-proj"}]))
    (root / "general" / "2026-05-01.json").write_text(json.dumps([
        {"type": "message", "user": "U1", "text": "Which region do we deploy to?",
         "ts": "1777600000.000100", "thread_ts": "1777600000.000100", "reply_count": 1},
        {"type": "message", "user": "U2", "text": "Always eu-west-1, decided by <@U1> last week",
         "ts": "1777600100.000200", "thread_ts": "1777600000.000100"},
        {"type": "message", "subtype": "channel_join", "user": "U2", "text": "joined",
         "ts": "1777600200.000300"},
        {"type": "message", "user": "U1", "text": "lunch?", "ts": "1777600300.000400"},
    ]))
    (root / "secret-proj" / "2026-05-02.json").write_text(json.dumps([
        {"type": "message", "user": "U1", "text": "Launch date is June 9", "ts": "1777700000.0"},
    ]))


def test_slack_export_threads_and_acl(tmp_path: Path) -> None:
    _slack_export(tmp_path / "exp")
    src = SourceConfig(name="slack", type="slack_export", path=tmp_path / "exp")
    docs = list(SlackExportConnector(src).sync(None).documents)
    by_uri = {d.uri: d for d in docs}
    thread = next(d for d in docs if "/thread/" in d.uri)
    assert "Ana Lima: Which region" in thread.text
    assert "Bo Chen: Always eu-west-1, decided by @Ana Lima" in thread.text
    assert thread.acl == ["everyone"]
    loose = by_uri["slack://general/day/2026-05-01"]
    assert "lunch?" in loose.text and "joined" not in loose.text
    private = next(d for d in docs if d.uri.startswith("slack://secret-proj"))
    assert private.acl == ["slack:secret-proj"]


def test_slack_export_zip_and_channel_mapping(tmp_path: Path) -> None:
    _slack_export(tmp_path / "exp")
    z = tmp_path / "export.zip"
    with zipfile.ZipFile(z, "w") as zf:
        for p in (tmp_path / "exp").rglob("*"):
            if p.is_file():
                zf.write(p, p.relative_to(tmp_path / "exp").as_posix())
    src = SourceConfig(name="slack", type="slack_export", path=z,
                       options={"channel_acls": {"secret-proj": ["product"]}})
    docs = list(SlackExportConnector(src).sync(None).documents)
    assert next(d for d in docs if "secret-proj" in d.uri).acl == ["product"]


def test_folder_front_matter_and_formats(tmp_path: Path) -> None:
    (tmp_path / "a.md").write_text("---\ntitle: Hello\ndate: 2026-01-02\nacl: [everyone]\n---\n"
                                   "Body text here.", encoding="utf-8")
    (tmp_path / "b.html").write_text("<h1>Page</h1><script>x()</script><p>Para &amp; more</p>")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "skip.md").write_text("no")
    src = SourceConfig(name="f", path=tmp_path, acl=["team"])
    docs = {d.uri: d for d in FolderConnector(src).sync(None).documents}
    assert set(docs) == {"a.md", "b.html"}
    assert docs["a.md"].title == "Hello" and docs["a.md"].text.strip() == "Body text here."
    assert docs["a.md"].acl == ["team"]  # front matter cannot widen access
    assert "x()" not in docs["b.html"].text and "Para & more" in docs["b.html"].text
    meta, _ = split_front_matter("---\nbad: [\n---\nx")
    assert meta == {}


def _github_transport(tree_sha: str, files: dict[str, str]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        p = request.url.path
        if p == "/repos/acme/app":
            return httpx.Response(200, json={"default_branch": "main",
                                             "pushed_at": "2026-05-01T00:00:00Z"})
        if p == "/repos/acme/app/git/trees/main":
            return httpx.Response(200, json={"sha": tree_sha, "tree": [
                {"type": "blob", "path": f, "sha": f"sha-{f}"} for f in files]})
        if p.startswith("/repos/acme/app/git/blobs/sha-"):
            f = p.removeprefix("/repos/acme/app/git/blobs/sha-")
            return httpx.Response(200, json={"content": base64.b64encode(files[f].encode())
                                             .decode()})
        if p == "/repos/acme/app/issues":
            items: list[dict[str, Any]] = []
            if request.url.params.get("page") == "1":
                items = [{"number": 7, "title": "Switch to eu-west-1", "state": "closed",
                          "body": "We should move.", "comments": 1, "user": {"login": "ana"},
                          "created_at": "2026-04-01T00:00:00Z",
                          "updated_at": "2026-04-03T00:00:00Z",
                          "html_url": "https://github.com/acme/app/pull/7",
                          "pull_request": {"merged_at": "2026-04-03T00:00:00Z"}, "labels": []}]
            return httpx.Response(200, json=items)
        if p == "/repos/acme/app/issues/7/comments":
            return httpx.Response(200, json=[{"user": {"login": "bo"}, "body": "Agreed, merged.",
                                              "created_at": "2026-04-02T00:00:00Z"}])
        return httpx.Response(404)
    return httpx.MockTransport(handler)


def test_github_incremental(tmp_path: Path) -> None:
    src = SourceConfig(name="gh", type="github", options={"repos": ["acme/app"]})
    files = {"README.md": "# App\nRuns in eu-west-1.", "docs/ops.md": "Ops guide",
             "src/main.py": "print()"}
    client = httpx.Client(transport=_github_transport("t1", files),
                          base_url="https://api.github.com")
    conn = GitHubConnector(src, client=client)
    res = conn.sync(None)
    docs = list(res.documents)
    uris = {d.uri for d in docs}
    assert "https://github.com/acme/app/blob/main/README.md" in uris
    assert not any(u.endswith("main.py") for u in uris)
    pr = next(d for d in docs if "/pull/7" in d.uri)
    assert "[closed (merged)]" in pr.text and "bo (2026-04-02): Agreed, merged." in pr.text
    cursor = res.next_cursor()
    assert cursor is not None

    # Same tree: no file re-reads. A changed tree that dropped a file reports it deleted.
    del files["docs/ops.md"]
    client2 = httpx.Client(transport=_github_transport("t2", files),
                           base_url="https://api.github.com")
    res2 = GitHubConnector(src, client=client2).sync(cursor)
    list(res2.documents)
    assert res2.deleted_uris == ["https://github.com/acme/app/blob/main/docs/ops.md"]
    res3 = GitHubConnector(src, client=httpx.Client(
        transport=_github_transport("t2", files), base_url="https://api.github.com")
    ).sync(res2.next_cursor())
    assert not [d for d in res3.documents if "/blob/" in d.uri]


def test_slackbot_helpers() -> None:
    doc = thread_to_document("ops", True, [
        {"user": "U1", "text": "root question", "ts": "1777600000.0"},
        {"user": "U2", "text": "the answer", "ts": "1777600060.0"},
        {"user": "U2", "text": "", "ts": "1777600090.0"},
    ], {"U1": "Ana", "U2": "Bo"})
    assert doc.acl == ["slack:ops"] and doc.source == "slack-captures"
    assert doc.text.splitlines()[1].endswith("Bo: the answer")
    a = Answer(question="q", text="Use eu-west-1 [1]", answered=True, citations=[
        Citation(1, "unit", "ku_1", "Deploy region", "https://wiki/x")])
    out = format_answer(a)
    assert "<https://wiki/x|Deploy region>" in out and "_(curated)_" in out


def test_folder_skips_dependencies_and_honours_excludes(tmp_path: Path) -> None:
    from distill.config import SourceConfig
    from distill.connectors.folder import FolderConnector

    for rel in ["notes.md", "team/plan.md", "team/node_modules/pkg/README.md",
                "app/site-packages/lib/README.md", "app/dist/out.txt", "private/offer.md",
                "team/sub/private/x.md", "img/photo.png", "app/.env.txt", "app/.env",
                "app/secrets.md", "keys/server.key", "keys/credentials.json",
                "team/~$plan.docx"]:
        f = tmp_path / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("# Title\nSome knowledge here.", encoding="utf-8")
    src = SourceConfig(name="d", type="folder", path=tmp_path,
                       options={"exclude": ["private", "team/sub"]})
    got = sorted(p.relative_to(tmp_path).as_posix() for p in FolderConnector(src)._files())
    assert got == ["notes.md", "team/plan.md"]


def test_secret_files_are_never_read() -> None:
    from distill.connectors.folder import is_secret_file

    for name in [".env", ".env.txt", ".ENV.local", "prod.env", "id_rsa", "server.pem",
                 "credentials.json", "gcp-service-account-prod.json", "secrets.yaml"]:
        assert is_secret_file(name), name
    for name in ["environment-setup.md", "notes.txt", "key-findings.md", "README.md"]:
        assert not is_secret_file(name), name
