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



def test_folder_title_is_not_a_table_row(tmp_path: Path) -> None:
    # A .docx table whose first column is headed "#" reads as "# | Change | Rationale".
    (tmp_path / "pricing-notes.md").write_text(
        "# | Change | Rationale\n1 | Raise list price | Steel cost\n", encoding="utf-8")
    (tmp_path / "plan.md").write_text("Intro\n\n# Launch plan\nText.", encoding="utf-8")
    src = SourceConfig(name="f", path=tmp_path)
    docs = {d.uri: d for d in FolderConnector(src).sync(None).documents}
    assert docs["pricing-notes.md"].title == "pricing notes"
    assert docs["plan.md"].title == "Launch plan"


def _docx(path: Path, *, title_style: str | None = None, core_title: str | None = None,
          headings: tuple[str, ...] = (), table: list[list[str]] | None = None) -> None:
    import docx

    d = docx.Document()
    if core_title is not None:
        d.core_properties.title = core_title
    if title_style:
        d.add_paragraph(title_style, style="Title")
    for h in headings:
        d.add_heading(h, level=1)
        d.add_paragraph("Body text for this part.")
    if table:
        t = d.add_table(rows=len(table), cols=len(table[0]))
        for r, row in enumerate(table):
            for c, cell in enumerate(row):
                t.cell(r, c).text = cell
    d.save(str(path))


def test_folder_titles_prefer_what_the_document_declares(tmp_path: Path) -> None:
    _docx(tmp_path / "review.docx", title_style="Quarterly pricing review",
          headings=("1. Background", "2. Proposal"))
    _docx(tmp_path / "guide.docx", core_title="Supplier onboarding guide",
          headings=("Contents",))
    _docx(tmp_path / "notes_2026.docx", core_title="Microsoft Word - notes_2026.docx",
          headings=("1. Customer context",))
    _docx(tmp_path / "changes.docx", core_title="Proposal template",
          table=[["#", "Change", "Rationale"], ["1", "Raise price", "Steel cost"]])
    _docx(tmp_path / "plan.docx", headings=("Launch plan", "Risks"))
    (tmp_path / "overview.md").write_text("# 1. Overview\nText.", encoding="utf-8")
    (tmp_path / "index.html").write_text("<title>Shipping rates</title><h1>Contents</h1>",
                                         encoding="utf-8")
    (tmp_path / "chat.html").write_text("<title>Shipping rates</title>Ask here.",
                                        encoding="utf-8")
    docs = {d.uri: d.title for d in FolderConnector(
        SourceConfig(name="f", path=tmp_path)).sync(None).documents}
    assert docs == {
        "review.docx": "Quarterly pricing review",    # Title style beats numbered sections
        "guide.docx": "Supplier onboarding guide",    # the file's title property
        "notes_2026.docx": "notes 2026",              # editor placeholder, numbered section
        "changes.docx": "changes",                    # template title, table row
        "plan.docx": "Launch plan",                   # first heading still works
        "overview.md": "overview",
        "index.html": "Shipping rates",
        "chat.html": "Shipping rates (chat)",         # pages of one site share a <title>
    }


def test_usable_title() -> None:
    from distill.connectors.folder import usable_title

    assert usable_title("  Supplier   onboarding guide ") == "Supplier onboarding guide"
    for junk in ["", "Contents", "Table of Contents", "Untitled", "Document1", "Word Document",
                 "Microsoft Word - x.docx", "report.pdf", "Board deck template"]:
        assert usable_title(junk) is None, junk
    for section in ["1. Customer context", "1  Purpose and scope", "2.3) Scope",
                    "IV. Results", "Chapter 3: Costs", "Both readers run concurrently.",
                    "| Change | Rationale"]:
        assert usable_title(section, heading=True) is None, section
    assert usable_title("1. Customer context") == "1. Customer context"  # a declared title


def _pdf(path: Path, title: str) -> None:
    from pypdf import PdfWriter

    w = PdfWriter()
    w.add_blank_page(width=200, height=200)
    w.add_metadata({"/Title": title})
    with path.open("wb") as f:
        w.write(f)


def test_pdf_title_property_only_when_the_name_says_nothing(tmp_path: Path) -> None:
    from distill.connectors.folder import read_document

    _pdf(tmp_path / "P107 F02 BOTTOM COLUMN.pdf", "BOTTOM COLUMN Model")
    _pdf(tmp_path / "scan_0042.pdf", "Supplier audit checklist")
    assert read_document(tmp_path / "P107 F02 BOTTOM COLUMN.pdf")[1] is None
    assert read_document(tmp_path / "scan_0042.pdf")[1] == "Supplier audit checklist"

def _github_transport(tree_sha: str, files: dict[str, str], *, calls: list[str] | None = None,
                      limit_after: int | None = None) -> httpx.MockTransport:
    """A fake GitHub. Blob SHAs follow the content, as in git. ``calls`` records request paths;
    ``limit_after`` answers like GitHub's rate limit once that many requests were served."""
    served = [0]

    def handler(request: httpx.Request) -> httpx.Response:
        p = request.url.path
        if limit_after is not None and served[0] >= limit_after:
            return httpx.Response(403, headers={"x-ratelimit-remaining": "0",
                                                "x-ratelimit-reset": "1798000000"},
                                  json={"message": "API rate limit exceeded"})
        served[0] += 1
        if calls is not None:
            calls.append(p)
        if p == "/repos/acme/app":
            return httpx.Response(200, json={"default_branch": "main",
                                             "pushed_at": "2026-05-01T00:00:00Z"})
        if p == "/repos/acme/app/git/trees/main":
            return httpx.Response(200, json={"sha": tree_sha, "tree": [
                {"type": "blob", "path": f, "sha": f"sha-{f}-{len(t)}"} for f, t in files.items()]})
        if p.startswith("/repos/acme/app/git/blobs/sha-"):
            f = p.removeprefix("/repos/acme/app/git/blobs/sha-").rsplit("-", 1)[0]
            return httpx.Response(200, json={"content": base64.b64encode(files[f].encode())
                                             .decode()})
        if p == "/repos/acme/app/commits":
            path = request.url.params["path"]
            return httpx.Response(200, json=[{
                "author": {"login": "dev-" + path.split("/")[-1].split(".")[0]},
                "commit": {"author": {"name": "Dev",
                                      "date": f"2025-03-0{1 + len(path) % 9}T00:00:00Z"}}}])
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


def _gh(tree_sha: str, files: dict[str, str], **kw: Any) -> GitHubConnector:
    src = SourceConfig(name="gh", type="github", options={"repos": ["acme/app"]})
    return GitHubConnector(src, client=httpx.Client(
        transport=_github_transport(tree_sha, files, **kw), base_url="https://api.github.com"))


def test_github_incremental(tmp_path: Path) -> None:
    files = {"README.md": "# App\nRuns in eu-west-1.", "docs/ops.md": "Ops guide",
             "src/main.py": "print()"}
    res = _gh("t1", files).sync(None)
    docs = list(res.documents)
    uris = {d.uri for d in docs}
    assert "https://github.com/acme/app/blob/main/README.md" in uris
    assert not any(u.endswith("main.py") for u in uris)
    pr = next(d for d in docs if "/pull/7" in d.uri)
    assert "[closed (merged)]" in pr.text and "bo (2026-04-02): Agreed, merged." in pr.text
    # Docs are dated and attributed by their last commit, not by the latest push.
    readme = next(d for d in docs if d.uri.endswith("README.md"))
    assert readme.author == "dev-README" and readme.updated_at is not None
    assert readme.updated_at.year == 2025
    cursor = res.next_cursor()
    assert cursor is not None and res.notes == []

    # Same tree: no file re-reads. A changed tree that dropped a file reports it deleted.
    del files["docs/ops.md"]
    res2 = _gh("t2", files).sync(cursor)
    assert not [d for d in res2.documents if "/blob/" in d.uri]
    assert res2.deleted_uris == ["https://github.com/acme/app/blob/main/docs/ops.md"]
    calls: list[str] = []
    res3 = _gh("t2", files, calls=calls).sync(res2.next_cursor())
    assert not [d for d in res3.documents if "/blob/" in d.uri]
    assert not [c for c in calls if "/blobs/" in c or "/commits" in c]


def test_github_rereads_only_changed_files() -> None:
    files = {f"docs/{n}.md": f"page {n}" for n in "abcd"}
    res = _gh("t1", files).sync(None)
    list(res.documents)
    # A push that changes one doc (and so the tree) reads that one file, not all four.
    files["docs/b.md"] = "page b, revised"
    calls: list[str] = []
    res2 = _gh("t2", files, calls=calls).sync(res.next_cursor())
    changed = [d.uri for d in res2.documents if "/blob/" in d.uri]
    assert changed == ["https://github.com/acme/app/blob/main/docs/b.md"]
    assert len([c for c in calls if "/blobs/" in c]) == 1


def test_github_resumes_after_rate_limit() -> None:
    files = {f"docs/{n}.md": f"page {n}" for n in "abcdef"}
    # repo + tree + three files (blob + commit each), then GitHub says no.
    res = _gh("t1", files, limit_after=8).sync(None)
    first = [d.uri for d in res.documents]
    assert len(first) == 3
    assert res.notes and "rate limit" in res.notes[0] and "3 files" in res.notes[0]
    assert "token" in res.notes[0]
    # The next run reads only the three it missed, then the issues.
    calls: list[str] = []
    res2 = _gh("t1", files, calls=calls).sync(res.next_cursor())
    rest = [d.uri.rsplit("/", 1)[1] for d in res2.documents if "/blob/" in d.uri]
    assert sorted(rest) == ["d.md", "e.md", "f.md"] and res2.notes == []
    assert len([c for c in calls if "/blobs/" in c]) == 3
    # Now complete: same tree, nothing left to read.
    res3 = _gh("t1", files).sync(res2.next_cursor())
    assert not [d for d in res3.documents if "/blob/" in d.uri]


def test_github_old_cursor_still_works() -> None:
    files = {"README.md": "x", "docs/gone.md": "y"}
    old = json.dumps({"acme/app": {"tree_sha": "t0", "files": ["README.md", "docs/gone.md",
                                                                "docs/older.md"],
                                   "branch": "main", "since": "2026-04-05T00:00:00+00:00"}})
    res = _gh("t1", files).sync(old)
    assert sorted(d.uri.rsplit("/", 1)[1] for d in res.documents if "/blob/" in d.uri) == [
        "README.md", "gone.md"]
    assert res.deleted_uris == ["https://github.com/acme/app/blob/main/docs/older.md"]
    assert "blobs" in json.loads(res.next_cursor() or "{}")["acme/app"]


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
