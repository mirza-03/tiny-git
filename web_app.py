import contextlib
import io
import json
import os
import posixpath
import stat
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

import git as tinygit


ROOT = os.path.abspath(os.path.dirname(__file__))
STATIC_DIR = os.path.join(ROOT, "frontend")


def inside_root(path):
    resolved = os.path.abspath(path)
    return resolved == ROOT or resolved.startswith(ROOT + os.sep)


def safe_worktree_path(path):
    normalized = posixpath.normpath(unquote(path or "")).lstrip("/")
    if normalized in ("", "."):
        return ROOT
    resolved = os.path.abspath(os.path.join(ROOT, normalized.replace("/", os.sep)))
    if not inside_root(resolved) or os.path.basename(resolved) == ".git" or ".git" + os.sep in resolved:
        raise ValueError("invalid path")
    return resolved


def capture_output(fn, *args):
    stdout = io.StringIO()
    with contextlib.redirect_stdout(stdout):
        result = fn(*args)
    return {"result": result, "output": stdout.getvalue().strip()}


def parse_commit(sha1):
    obj_type, data = tinygit.read_object(sha1)
    if obj_type != "commit":
        raise ValueError("{} is not a commit".format(sha1))

    lines = data.decode(errors="replace").splitlines()
    blank = lines.index("") if "" in lines else len(lines)
    headers = lines[:blank]
    message = "\n".join(lines[blank + 1 :]).strip()
    commit = {"sha1": sha1, "short": sha1[:7], "message": message, "parents": []}
    for line in headers:
        if line.startswith("tree "):
            commit["tree"] = line.split()[1]
        elif line.startswith("parent "):
            commit["parents"].append(line.split()[1])
        elif line.startswith("author "):
            commit["author"] = line[len("author ") :]
        elif line.startswith("committer "):
            commit["committer"] = line[len("committer ") :]
    return commit


def commit_history():
    history = []
    sha1 = tinygit.get_local_master_hash()
    while sha1:
        commit = parse_commit(sha1)
        history.append(commit)
        sha1 = commit["parents"][0] if commit["parents"] else None
    return history


def tree_entries_recursive(tree_sha1, prefix=""):
    rows = []
    for mode, name, sha1 in tinygit.read_tree(sha1=tree_sha1):
        full_path = prefix + name
        is_dir = stat.S_ISDIR(mode)
        rows.append(
            {
                "mode": "{:o}".format(mode),
                "name": name,
                "path": full_path,
                "sha1": sha1,
                "short": sha1[:7],
                "type": "tree" if is_dir else "blob",
            }
        )
        if is_dir:
            rows.extend(tree_entries_recursive(sha1, full_path + "/"))
    return rows


def working_files():
    files = []
    for root, dirs, names in os.walk(ROOT):
        dirs[:] = [d for d in dirs if d not in (".git", "__pycache__", ".tinygit-test")]
        for name in names:
            rel = os.path.relpath(os.path.join(root, name), ROOT).replace(os.sep, "/")
            if rel.startswith("frontend/") or rel == "web_app.py":
                files.append(rel)
            elif rel != "git.py":
                files.append(rel)
            else:
                files.append(rel)
    return sorted(files)


def repo_snapshot():
    exists = os.path.isdir(os.path.join(ROOT, ".git"))
    snapshot = {
        "repo": os.path.basename(ROOT),
        "root": ROOT,
        "exists": exists,
        "head": None,
        "index": [],
        "commits": [],
        "tree": [],
        "workingFiles": working_files(),
    }
    if not exists:
        return snapshot

    snapshot["head"] = tinygit.get_local_master_hash()
    snapshot["index"] = [
        {
            "path": entry.path,
            "sha1": entry.sha1.hex(),
            "short": entry.sha1.hex()[:7],
            "size": entry.size,
            "mode": "{:o}".format(entry.mode),
        }
        for entry in tinygit.read_index()
    ]
    if snapshot["head"]:
        snapshot["commits"] = commit_history()
        snapshot["tree"] = tree_entries_recursive(snapshot["commits"][0]["tree"])
    return snapshot


class Handler(SimpleHTTPRequestHandler):
    def translate_path(self, path):
        parsed = urlparse(path)
        clean_path = parsed.path
        if clean_path == "/":
            clean_path = "/index.html"
        return os.path.join(STATIC_DIR, clean_path.lstrip("/"))

    def send_json(self, payload, status=200):
        body = json.dumps(payload, indent=2).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def read_json(self):
        length = int(self.headers.get("Content-Length", "0"))
        if not length:
            return {}
        return json.loads(self.rfile.read(length).decode())

    def api_error(self, error, status=400):
        self.send_json({"ok": False, "error": str(error)}, status)

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path == "/api/repo":
            return self.send_json({"ok": True, "data": repo_snapshot()})
        if parsed.path == "/api/file":
            try:
                query = parse_qs(parsed.query)
                path = query.get("path", [""])[0]
                full_path = safe_worktree_path(path)
                if not os.path.isfile(full_path):
                    raise ValueError("file not found")
                data = tinygit.read_file(full_path)
                text = data.decode(errors="replace")
                return self.send_json({"ok": True, "path": path, "content": text, "size": len(data)})
            except Exception as exc:
                return self.api_error(exc, 404)
        return super().do_GET()

    def do_POST(self):
        parsed = urlparse(self.path)
        try:
            payload = self.read_json()
            os.chdir(ROOT)
            if parsed.path == "/api/init":
                result = capture_output(tinygit.init, ".")
            elif parsed.path == "/api/add":
                paths = payload.get("paths") or []
                if not paths:
                    raise ValueError("choose at least one file to add")
                for path in paths:
                    safe_worktree_path(path)
                result = capture_output(tinygit.add, paths)
            elif parsed.path == "/api/commit":
                message = (payload.get("message") or "").strip()
                author = (payload.get("author") or "Tiny Git <tiny-git@example.com>").strip()
                if not message:
                    raise ValueError("commit message is required")
                result = capture_output(tinygit.commit, message, author)
            else:
                return self.api_error("unknown endpoint", 404)
            return self.send_json({"ok": True, **result, "data": repo_snapshot()})
        except Exception as exc:
            return self.api_error(exc)


def main():
    os.chdir(ROOT)
    port = int(os.environ.get("PORT", "8000"))
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    print("Tiny Git web UI running at http://127.0.0.1:{}".format(port))
    server.serve_forever()


if __name__ == "__main__":
    main()
