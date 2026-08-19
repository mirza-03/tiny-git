import argparse
import collections
import hashlib
import os
import stat
import struct
import sys
import time
import zlib
from enum import Enum

try:
    import requests
except ImportError:
    requests = None


IndexEntry = collections.namedtuple(
    "IndexEntry",
    [
        "ctime_s",
        "ctime_n",
        "mtime_s",
        "mtime_n",
        "dev",
        "ino",
        "mode",
        "uid",
        "gid",
        "size",
        "sha1",
        "flags",
        "path",
    ],
)


class ObjectType(Enum):
    commit = 1
    tree = 2
    blob = 3
    tag = 4


def repo_path(*parts):
    return os.path.join(".git", *parts)


def read_file(path):
    with open(path, "rb") as f:
        return f.read()


def write_file(path, data):
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)


def require_repo():
    if not os.path.isdir(".git"):
        raise SystemExit("fatal: not a git repository (or any parent): .git")


def init(repo="."):
    git_dir = os.path.join(repo, ".git")
    os.makedirs(os.path.join(git_dir, "objects"), exist_ok=True)
    os.makedirs(os.path.join(git_dir, "refs", "heads"), exist_ok=True)
    write_file(os.path.join(git_dir, "HEAD"), b"ref: refs/heads/master\n")
    print("initialized empty repository in {}".format(os.path.abspath(git_dir)))


def hash_object(data, obj_type, write=True):
    header = "{} {}".format(obj_type, len(data)).encode()
    full_data = header + b"\x00" + data
    sha1 = hashlib.sha1(full_data).hexdigest()
    if write:
        path = repo_path("objects", sha1[:2], sha1[2:])
        if not os.path.exists(path):
            write_file(path, zlib.compress(full_data))
    return sha1


def read_object(sha1):
    path = repo_path("objects", sha1[:2], sha1[2:])
    full_data = zlib.decompress(read_file(path))
    header, data = full_data.split(b"\x00", 1)
    obj_type, size = header.decode().split()
    if int(size) != len(data):
        raise ValueError("object {} has invalid size".format(sha1))
    return obj_type, data


def read_index():
    try:
        data = read_file(repo_path("index"))
    except FileNotFoundError:
        return []

    if len(data) < 32:
        raise ValueError("invalid index: file is too small")

    digest = hashlib.sha1(data[:-20]).digest()
    if digest != data[-20:]:
        raise ValueError("invalid index checksum")

    signature, version, num_entries = struct.unpack("!4sLL", data[:12])
    if signature != b"DIRC":
        raise ValueError("invalid index signature {}".format(signature))
    if version != 2:
        raise ValueError("unknown index version {}".format(version))

    entry_data = data[12:-20]
    entries = []
    i = 0
    while i + 62 <= len(entry_data):
        fields_end = i + 62
        fields = struct.unpack("!LLLLLLLLLL20sH", entry_data[i:fields_end])
        path_end = entry_data.index(b"\x00", fields_end)
        path = entry_data[fields_end:path_end]
        entries.append(IndexEntry(*(fields + (path.decode(),))))
        entry_len = ((62 + len(path) + 8) // 8) * 8
        i += entry_len

    if len(entries) != num_entries:
        raise ValueError("index expected {} entries, got {}".format(num_entries, len(entries)))
    return entries


def write_index(entries):
    entries = sorted(entries, key=lambda e: e.path)
    body = []
    for entry in entries:
        path = entry.path.encode()
        flags = len(path) if len(path) < 0xFFF else 0xFFF
        packed = struct.pack(
            "!LLLLLLLLLL20sH",
            entry.ctime_s,
            entry.ctime_n,
            entry.mtime_s,
            entry.mtime_n,
            entry.dev,
            entry.ino,
            entry.mode,
            entry.uid,
            entry.gid,
            entry.size,
            entry.sha1,
            flags,
        )
        raw = packed + path + b"\x00"
        raw += b"\x00" * ((8 - (len(raw) % 8)) % 8)
        body.append(raw)

    contents = struct.pack("!4sLL", b"DIRC", 2, len(entries)) + b"".join(body)
    write_file(repo_path("index"), contents + hashlib.sha1(contents).digest())


def make_index_entry(path, sha1):
    st = os.stat(path)
    mode = stat.S_IFREG | (0o755 if st.st_mode & stat.S_IXUSR else 0o644)
    repo_relative = os.path.relpath(path).replace(os.sep, "/")
    return IndexEntry(
        int(st.st_ctime),
        int((st.st_ctime % 1) * 1_000_000_000),
        int(st.st_mtime),
        int((st.st_mtime % 1) * 1_000_000_000),
        st.st_dev & 0xFFFFFFFF,
        st.st_ino & 0xFFFFFFFF,
        mode,
        getattr(st, "st_uid", 0) & 0xFFFFFFFF,
        getattr(st, "st_gid", 0) & 0xFFFFFFFF,
        st.st_size,
        bytes.fromhex(sha1),
        len(repo_relative.encode()),
        repo_relative,
    )


def add(paths):
    require_repo()
    entries = {entry.path: entry for entry in read_index()}
    for path in paths:
        if os.path.isdir(path):
            for root, dirs, files in os.walk(path):
                dirs[:] = [d for d in dirs if d != ".git"]
                for name in files:
                    add_path(os.path.join(root, name), entries)
        else:
            add_path(path, entries)
    write_index(entries.values())


def add_path(path, entries):
    if not os.path.isfile(path):
        raise SystemExit("fatal: pathspec '{}' did not match any files".format(path))
    repo_relative = os.path.relpath(path).replace(os.sep, "/")
    data = read_file(path)
    sha1 = hash_object(data, "blob")
    entries[repo_relative] = make_index_entry(path, sha1)
    print("added {}".format(repo_relative))


def build_tree(entries, prefix=""):
    files = []
    dirs = collections.defaultdict(list)

    for entry in entries:
        path = entry.path[len(prefix) :]
        if "/" in path:
            dirname = path.split("/", 1)[0]
            dirs[dirname].append(entry)
        else:
            files.append(entry)

    tree_entries = []
    for dirname in sorted(dirs):
        sha1 = build_tree(dirs[dirname], prefix + dirname + "/")
        tree_entries.append(("40000", dirname, bytes.fromhex(sha1)))

    for entry in sorted(files, key=lambda e: e.path):
        mode = "{:o}".format(entry.mode)
        name = entry.path[len(prefix) :]
        tree_entries.append((mode, name, entry.sha1))

    tree_entries.sort(key=lambda item: item[1] + ("/" if item[0] == "40000" else ""))
    data = b"".join(
        "{} {}".format(mode, name).encode() + b"\x00" + sha1
        for mode, name, sha1 in tree_entries
    )
    return hash_object(data, "tree")


def write_tree():
    entries = read_index()
    if not entries:
        raise SystemExit("nothing to commit: index is empty")
    return build_tree(entries)


def read_tree(sha1=None, data=None, prefix=""):
    if data is None:
        obj_type, data = read_object(sha1)
        if obj_type != "tree":
            raise ValueError("{} is a {}, not a tree".format(sha1, obj_type))

    entries = []
    i = 0
    while i < len(data):
        mode_end = data.index(b" ", i)
        path_end = data.index(b"\x00", mode_end)
        mode = int(data[i:mode_end], 8)
        path = data[mode_end + 1 : path_end].decode()
        obj_sha1 = data[path_end + 1 : path_end + 21].hex()
        entries.append((mode, prefix + path, obj_sha1))
        i = path_end + 21
    return entries


def get_local_master_hash():
    try:
        return read_file(repo_path("refs", "heads", "master")).decode().strip() or None
    except FileNotFoundError:
        return None


def commit(message, author):
    require_repo()
    if not message:
        raise SystemExit("fatal: commit message is required")

    tree = write_tree()
    parent = get_local_master_hash()
    timestamp = int(time.time())
    if time.localtime().tm_isdst and time.daylight:
        utc_offset = -time.altzone
    else:
        utc_offset = -time.timezone
    author_time = "{} {}{:02}{:02}".format(
        timestamp,
        "+" if utc_offset >= 0 else "-",
        abs(utc_offset) // 3600,
        (abs(utc_offset) // 60) % 60,
    )
    lines = ["tree " + tree]
    if parent:
        lines.append("parent " + parent)
    lines.append("author {} {}".format(author, author_time))
    lines.append("committer {} {}".format(author, author_time))
    lines.append("")
    lines.append(message)
    lines.append("")
    sha1 = hash_object("\n".join(lines).encode(), "commit")
    write_file(repo_path("refs", "heads", "master"), (sha1 + "\n").encode())
    print("committed to master: {}".format(sha1[:7]))
    return sha1


def status():
    require_repo()
    entries = read_index()
    if not entries:
        print("no files added")
        return
    print("tracked files:")
    for entry in entries:
        print("  {}".format(entry.path))


def log():
    require_repo()
    sha1 = get_local_master_hash()
    if not sha1:
        print("no commits yet")
        return
    while sha1:
        obj_type, data = read_object(sha1)
        if obj_type != "commit":
            raise ValueError("{} is a {}, not a commit".format(sha1, obj_type))
        text = data.decode()
        lines = text.splitlines()
        if "" in lines:
            message_index = lines.index("") + 1
            message = lines[message_index] if message_index < len(lines) else ""
        else:
            message = ""
        print("commit {}".format(sha1))
        print("    {}".format(message))
        print()
        parent_lines = [line for line in lines if line.startswith("parent ")]
        sha1 = parent_lines[0].split()[1] if parent_lines else None


def extract_lines(data):
    lines = []
    i = 0
    while i < len(data):
        line_length = int(data[i : i + 4], 16)
        if line_length == 0:
            lines.append(b"")
            i += 4
            continue
        line = data[i + 4 : i + line_length]
        lines.append(line)
        i += line_length
    return lines


def build_lines_data(lines):
    result = []
    for line in lines:
        result.append("{:04x}".format(len(line) + 5).encode())
        result.append(line)
        result.append(b"\n")
    result.append(b"0000")
    return b"".join(result)


def http_request(url, username, password, data=None):
    if requests is None:
        raise SystemExit("fatal: push requires the 'requests' package")
    if data is None:
        response = requests.get(url, auth=(username, password))
    else:
        response = requests.post(
            url,
            auth=(username, password),
            data=data,
            headers={"Content-Type": "application/x-git-receive-pack-request"},
        )
    response.raise_for_status()
    return response.content


def get_remote_master_hash(git_url, username, password):
    url = git_url.rstrip("/") + "/info/refs?service=git-receive-pack"
    response = http_request(url, username, password)
    lines = extract_lines(response)
    if lines[:2] != [b"# service=git-receive-pack\n", b""]:
        raise ValueError("unexpected git receive-pack advertisement")
    refs = [line.split(b"\x00")[0].split() for line in lines[2:] if line]
    for ref in refs:
        if len(ref) >= 2 and ref[1] == b"refs/heads/master":
            if ref[0] == b"0" * 40:
                return None
            return ref[0].decode()
    return None


def find_tree_objects(tree_sha1):
    objects = {tree_sha1}
    for mode, _path, sha1 in read_tree(sha1=tree_sha1):
        if stat.S_ISDIR(mode):
            objects.update(find_tree_objects(sha1))
        else:
            objects.add(sha1)
    return objects


def find_commit_objects(commit_sha1):
    objects = {commit_sha1}
    obj_type, commit_data = read_object(commit_sha1)
    if obj_type != "commit":
        raise ValueError("{} is a {}, not a commit".format(commit_sha1, obj_type))
    lines = commit_data.decode().splitlines()
    tree = next(line[5:] for line in lines if line.startswith("tree "))
    objects.update(find_tree_objects(tree))
    for parent in (line[7:] for line in lines if line.startswith("parent ")):
        objects.update(find_commit_objects(parent))
    return objects


def find_missing_objects(local_sha1, remote_sha1):
    local_objects = find_commit_objects(local_sha1)
    if remote_sha1 is None:
        return local_objects
    remote_objects = find_commit_objects(remote_sha1)
    return local_objects - remote_objects


def encode_pack_object(obj):
    obj_type, data = read_object(obj)
    type_num = ObjectType[obj_type].value
    size = len(data)
    byte = (type_num << 4) | (size & 0x0F)
    size >>= 4
    header = []
    while size:
        header.append(byte | 0x80)
        byte = size & 0x7F
        size >>= 7
    header.append(byte)
    return bytes(header) + zlib.compress(data)


def create_pack(objects):
    header = struct.pack("!4sLL", b"PACK", 2, len(objects))
    body = b"".join(encode_pack_object(obj) for obj in sorted(objects))
    contents = header + body
    return contents + hashlib.sha1(contents).digest()


def push(git_url, username, password):
    require_repo()
    remote_sha1 = get_remote_master_hash(git_url, username, password)
    local_sha1 = get_local_master_hash()
    if local_sha1 is None:
        raise SystemExit("fatal: no local commits to push")
    missing = find_missing_objects(local_sha1, remote_sha1)
    lines = [
        "{} {} refs/heads/master\x00 report-status".format(
            remote_sha1 or ("0" * 40), local_sha1
        ).encode()
    ]
    data = build_lines_data(lines) + create_pack(missing)
    response = http_request(git_url.rstrip("/") + "/git-receive-pack", username, password, data=data)
    lines = extract_lines(response)
    if not lines or lines[0] != b"unpack ok\n":
        raise ValueError("push failed: {}".format(lines[0] if lines else b"empty response"))
    print("pushed master: {}".format(local_sha1[:7]))


def main(argv=None):
    parser = argparse.ArgumentParser(description="A tiny educational Git implementation.")
    subparsers = parser.add_subparsers(dest="command", required=True)

    init_parser = subparsers.add_parser("init", help="create a repository")
    init_parser.add_argument("repo", nargs="?", default=".")

    hash_parser = subparsers.add_parser("hash-object", help="hash a file as a blob")
    hash_parser.add_argument("-w", "--write", action="store_true", help="write the object")
    hash_parser.add_argument("path")

    cat_parser = subparsers.add_parser("cat-file", help="print an object")
    cat_parser.add_argument("sha1")

    add_parser = subparsers.add_parser("add", help="add files to the index")
    add_parser.add_argument("paths", nargs="+")

    commit_parser = subparsers.add_parser("commit", help="commit the index")
    commit_parser.add_argument("-m", "--message", required=True)
    commit_parser.add_argument(
        "--author",
        default="Tiny Git <tiny-git@example.com>",
        help="author identity, e.g. 'Name <email@example.com>'",
    )

    subparsers.add_parser("status", help="show tracked files")
    subparsers.add_parser("log", help="show commit history")

    push_parser = subparsers.add_parser("push", help="push master over HTTP")
    push_parser.add_argument("url")
    push_parser.add_argument("username")
    push_parser.add_argument("password")

    args = parser.parse_args(argv)
    if args.command == "init":
        init(args.repo)
    elif args.command == "hash-object":
        require_repo()
        print(hash_object(read_file(args.path), "blob", write=args.write))
    elif args.command == "cat-file":
        require_repo()
        _obj_type, data = read_object(args.sha1)
        sys.stdout.buffer.write(data)
    elif args.command == "add":
        add(args.paths)
    elif args.command == "commit":
        commit(args.message, args.author)
    elif args.command == "status":
        status()
    elif args.command == "log":
        log()
    elif args.command == "push":
        push(args.url, args.username, args.password)


if __name__ == "__main__":
    main()
