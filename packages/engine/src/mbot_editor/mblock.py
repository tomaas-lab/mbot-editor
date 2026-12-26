#!/usr/bin/env python3
"""Unpack, pack, check, and manage mBlock 5 projects holding one CyberPi MicroPython app."""

import argparse
import ast
import json
import os
import shutil
import sqlite3
import sys
import time
import zipfile
import zlib
from collections import defaultdict
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path


def _resolve_asset_root() -> tuple[Path, Path]:
    """Return (workspace_root, cyberpi_assets_root) for both repo checkouts and wheels."""
    here = Path(__file__).resolve()
    bundled = here.parent / "_bundled"
    # Repo checkout layout: <repo>/packages/engine/src/mbot_editor/mblock.py
    if len(here.parents) >= 5:
        repo_root = here.parents[4]
        repo_cyberpi = repo_root / "cyberpi"
        if (repo_cyberpi / "template" / "cyberpi").is_dir():
            return repo_root, repo_cyberpi
    if (bundled / "template" / "cyberpi").is_dir():
        return here.parent, bundled
    return here.parent, bundled


ROOT, CYBERPI_ROOT = _resolve_asset_root()
DEFAULT_APPS_DIR = CYBERPI_ROOT / "apps"
DEFAULT_DIST_DIR = ROOT / "dist"
DEFAULT_SHARED_DIR = CYBERPI_ROOT / "shared"
DEFAULT_TEMPLATE_DIR = CYBERPI_ROOT / "template" / "cyberpi"

TEMPLATE_ENTRY_ORDER: tuple[str, ...] = (
    "project.json",
    "83a9787d4cb6f3b7632b4ddfebf74367.wav",
    "83c36d806dc92327b9e7049a565c6bff.wav",
    "17de46c9724828fbe0c199648cfe8579.svg",
    "fb1d4d05079092f85e037530303e1941.svg",
    "1828582f8a2212f26fa082d46b00714c.svg",
    "2982fc8705b563ff942c3eba3cb6358b.svg",
    "mscratch.json",
    "mblock5",
)
FIXED_ZIP_DATE_TIME = (2026, 1, 1, 0, 0, 0)
ZIP_CREATE_SYSTEM_DOS = 0

SHARED_PACKAGE = "shared"
STARTER_APP_SLUGS: frozenset[str] = frozenset({"arm-diagnostics", "smart-rover"})
DEFAULT_SERVOS_MARKER = "conservative starter defaults"
NESTED_SCOPES = (
    ast.FunctionDef,
    ast.AsyncFunctionDef,
    ast.ClassDef,
    ast.Lambda,
    ast.ListComp,
    ast.SetComp,
    ast.DictComp,
    ast.GeneratorExp,
)


class MblockError(Exception):
    pass


@dataclass(frozen=True)
class ArchiveEntry:
    name: str
    payload: bytes


@dataclass(frozen=True)
class ExtractedApp:
    code: str
    mblock_version: str
    cyberpi_ext_version: str


@dataclass(frozen=True)
class BundledFile:
    path: Path
    label: str
    external_imports: tuple[str, ...]
    shared_imports: dict[str, set[str]]
    origins_by_name: dict[str, set[str]]
    body: str

    def exports(self) -> set[str]:
        defined = {name for name, origins in self.origins_by_name.items() if self.label in origins}
        return defined.union(*self.shared_imports.values())


def user_data_dir() -> Path:
    if home := os.environ.get("MBOT_EDITOR_HOME"):
        return Path(home).expanduser()
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "mbot-editor"
    if xdg := os.environ.get("XDG_DATA_HOME"):
        return Path(xdg).expanduser() / "mbot-editor"
    return Path.home() / ".local" / "share" / "mbot-editor"


def user_apps_dir(data_dir: Path | None = None) -> Path:
    return (data_dir or user_data_dir()) / "apps"


def user_shared_dir(data_dir: Path | None = None) -> Path:
    return (data_dir or user_data_dir()) / "shared"


def shared_search_dirs(
    shared_dir: Path | None = None,
    *,
    include_user: bool = True,
    data_dir: Path | None = None,
) -> tuple[Path, ...]:
    if shared_dir is not None:
        return (shared_dir,)
    dirs: list[Path] = []
    if include_user:
        dirs.append(user_shared_dir(data_dir))
    dirs.append(DEFAULT_SHARED_DIR)
    return tuple(dirs)


def validate_slug(slug: str) -> str:
    if not slug or slug == "." or ".." in slug or "/" in slug or "\\" in slug:
        raise MblockError(f"invalid app slug: {slug!r}")
    return slug


def app_display_name(slug: str) -> str:
    return slug.replace("-", " ").replace("_", " ").title()


def validate_python_source(code: str, filename: str) -> None:
    try:
        ast.parse(code, filename=filename)
    except SyntaxError as error:
        raise MblockError(f"{filename}:{error.lineno}: {error.msg}") from error


def _parse_json_object(payload: bytes, name: str) -> dict:
    try:
        document = json.loads(payload)
    except ValueError as error:
        raise MblockError(f"{name}: invalid JSON: {error}") from error
    if not isinstance(document, dict):
        raise MblockError(f"{name}: expected a JSON object")
    return document


def _unique_cyberpi(candidates: Iterable[object], name: str) -> dict:
    matches = [
        candidate
        for candidate in candidates
        if isinstance(candidate, dict) and candidate.get("deviceId") == "cyberpi"
    ]
    if len(matches) != 1:
        raise MblockError(f"{name}: expected one cyberpi device, found {len(matches)}")
    return matches[0]


def _project_cyberpi(project: dict) -> dict:
    targets = project.get("targets")
    if not isinstance(targets, list):
        raise MblockError("project.json: targets must be a list")
    return _unique_cyberpi(targets, "project.json")


def _mscratch_cyberpi(mscratch: dict) -> dict:
    sprites = mscratch.get("spritesState")
    if not isinstance(sprites, dict):
        raise MblockError("mscratch.json: spritesState must be an object")
    return _unique_cyberpi(sprites.values(), "mscratch.json")


CYBERPI_LOCATORS = {
    "project.json": _project_cyberpi,
    "mscratch.json": _mscratch_cyberpi,
}


def _python_codes(device: dict, name: str) -> dict:
    if device.get("editorMode") != "python":
        raise MblockError(f"{name}: the cyberpi device is not in Python mode")
    codes = device.get("codes")
    if not isinstance(codes, dict) or not isinstance(codes.get("python"), str):
        raise MblockError(f"{name}: the cyberpi device has no Python code")
    return codes


def parse_cyberpi_code(project: dict, mscratch: dict) -> str:
    project_code = _python_codes(_project_cyberpi(project), "project.json")["python"]
    mscratch_code = _python_codes(_mscratch_cyberpi(mscratch), "mscratch.json")["python"]
    if project_code != mscratch_code:
        raise MblockError("project.json and mscratch.json hold different Python code")
    return project_code


def _parse_version(holder: object, name: str) -> str:
    version = holder.get("version") if isinstance(holder, dict) else None
    if not isinstance(version, str):
        raise MblockError(f"{name}: missing version")
    return version


def extract_mblock_bytes(archive_bytes: bytes) -> ExtractedApp:
    try:
        with zipfile.ZipFile(BytesIO(archive_bytes)) as archive:
            payloads = {
                name: archive.read(name)
                for name in ("project.json", "mscratch.json", "mblock5")
            }
    except KeyError as error:
        raise MblockError(f"incomplete .mblock archive: {error.args[0]}") from error
    except (zipfile.BadZipFile, zlib.error, EOFError, RuntimeError) as error:
        raise MblockError(f"unreadable .mblock archive: {error}") from error

    documents = {name: _parse_json_object(data, name) for name, data in payloads.items()}
    extensions = documents["mscratch.json"].get("extensions")
    cyberpi_ext = extensions.get("cyberpi") if isinstance(extensions, dict) else None
    return ExtractedApp(
        code=parse_cyberpi_code(documents["project.json"], documents["mscratch.json"]),
        mblock_version=_parse_version(documents["mblock5"], "mblock5"),
        cyberpi_ext_version=_parse_version(cyberpi_ext, "mscratch.json cyberpi extension"),
    )


def _read_bytes(path: Path) -> bytes:
    try:
        return path.read_bytes()
    except OSError as error:
        raise MblockError(f"cannot read {path}: {error.strerror}") from error


def _read_source(path: Path) -> str:
    try:
        code = _read_bytes(path).decode("utf-8")
    except UnicodeDecodeError as error:
        raise MblockError(f"{path}: not valid UTF-8: {error}") from error
    validate_python_source(code, str(path))
    return code


def _is_shared_import(node: ast.AST) -> bool:
    match node:
        case ast.Import(names=aliases):
            return any(alias.name.split(".")[0] == SHARED_PACKAGE for alias in aliases)
        case ast.ImportFrom(module=module, level=level):
            return level > 0 or (module is not None and module.split(".")[0] == SHARED_PACKAGE)
    return False


def _parse_shared_imports(tree: ast.Module, path: Path) -> dict[str, set[str]]:
    symbols_by_module = defaultdict(set)
    for node in filter(_is_shared_import, ast.walk(tree)):
        match node:
            case ast.ImportFrom(module=str(module), names=aliases, level=0) if (
                node in tree.body
                and module.count(".") == 1
                and all(alias.name != "*" and alias.asname is None for alias in aliases)
            ):
                name = validate_slug(module.removeprefix(f"{SHARED_PACKAGE}."))
                symbols_by_module[name].update(alias.name for alias in aliases)
            case _:
                raise MblockError(
                    f"{path}:{node.lineno}: unsupported import, use a top-level "
                    f"'from {SHARED_PACKAGE}.<module> import <name>, ...'"
                )
    return dict(symbols_by_module)


def _module_scope_nodes(node: ast.AST) -> Iterator[ast.AST]:
    for child in ast.iter_child_nodes(node):
        yield child
        if not isinstance(child, NESTED_SCOPES):
            yield from _module_scope_nodes(child)


def _find_origins(tree: ast.Module, label: str) -> dict[str, set[str]]:
    origins_by_name = defaultdict(set)
    for node in _module_scope_nodes(tree):
        match node:
            case (
                ast.FunctionDef(name=name)
                | ast.AsyncFunctionDef(name=name)
                | ast.ClassDef(name=name)
                | ast.ExceptHandler(name=str(name))
                | ast.Name(id=name, ctx=ast.Store())
            ):
                origins_by_name[name].add(label)
            case ast.Import(names=aliases):
                for alias in aliases:
                    package = alias.name.split(".")[0]
                    origin = alias.name if alias.asname else package
                    origins_by_name[alias.asname or package].add(origin)
            case ast.ImportFrom(module=module, names=aliases) if not _is_shared_import(node):
                for alias in aliases:
                    origins_by_name[alias.asname or alias.name].add(f"{module}.{alias.name}")
    for node in ast.walk(tree):
        if isinstance(node, ast.Global):
            for name in node.names:
                origins_by_name[name].add(label)
    return dict(origins_by_name)


def _split_imports(code: str, tree: ast.Module, path: Path) -> tuple[tuple[str, ...], str]:
    imports = [node for node in tree.body if isinstance(node, (ast.Import, ast.ImportFrom))]
    import_lines = {
        line for node in imports for line in range(node.lineno, node.end_lineno + 1)
    }
    for node in tree.body:
        if node not in imports and import_lines & {node.lineno, node.end_lineno}:
            raise MblockError(f"{path}:{node.lineno}: put the import on its own line")
    external_imports = tuple(
        ast.get_source_segment(code, node) for node in imports if not _is_shared_import(node)
    )
    body = "\n".join(
        line for number, line in enumerate(code.split("\n"), 1) if number not in import_lines
    )
    return external_imports, body.strip()


def _parse_bundled_file(path: Path, label: str, code: str) -> BundledFile:
    code = code.replace("\r\n", "\n").replace("\r", "\n")
    tree = ast.parse(code)
    shared_imports = _parse_shared_imports(tree, path)
    external_imports, body = _split_imports(code, tree, path)
    return BundledFile(
        path=path,
        label=label,
        external_imports=external_imports,
        shared_imports=shared_imports,
        origins_by_name=_find_origins(tree, label),
        body=body,
    )


def _locate_shared_module(name: str, shared_dirs: Sequence[Path]) -> Path:
    for directory in shared_dirs:
        candidate = directory / f"{name}.py"
        if candidate.is_file():
            return candidate
    return shared_dirs[-1] / f"{name}.py"


def _resolve_shared_files(entry: BundledFile, shared_dirs: Sequence[Path]) -> list[BundledFile]:
    resolved: dict[str, BundledFile] = {}

    def visit(importer: BundledFile, chain: tuple[str, ...]) -> None:
        for name, symbols in importer.shared_imports.items():
            if name in chain:
                cycle = " -> ".join((*chain, name))
                raise MblockError(f"{importer.path}: circular shared import: {cycle}")
            if name not in resolved:
                path = _locate_shared_module(name, shared_dirs)
                label = f"{SHARED_PACKAGE}/{name}.py"
                shared_file = _parse_bundled_file(path, label, _read_source(path))
                visit(shared_file, (*chain, name))
                resolved[name] = shared_file
            missing = symbols - resolved[name].exports()
            if missing:
                names = ", ".join(sorted(missing))
                raise MblockError(f"{importer.path}: {resolved[name].path} does not define {names}")

    visit(entry, ())
    return list(resolved.values())


def _reject_name_collisions(files: list[BundledFile]) -> None:
    owners: dict[str, BundledFile] = {}
    for file in files:
        for name, origins in file.origins_by_name.items():
            owner = owners.setdefault(name, file)
            if owner.origins_by_name[name] != origins:
                raise MblockError(f"{name!r} is defined in both {owner.path} and {file.path}")


def bundle_source(
    source_path: Path,
    shared_dir: Path | None = None,
    *,
    include_user_shared: bool = True,
    data_dir: Path | None = None,
) -> str:
    code = _read_source(source_path)
    if not any(map(_is_shared_import, ast.walk(ast.parse(code)))):
        return code

    label = f"{source_path.parent.name}/{source_path.name}"
    entry = _parse_bundled_file(source_path, label, code)
    search_dirs = shared_search_dirs(
        shared_dir, include_user=include_user_shared, data_dir=data_dir
    )
    files = [*_resolve_shared_files(entry, search_dirs), entry]
    _reject_name_collisions(files)

    external_imports = dict.fromkeys(line for file in files for line in file.external_imports)
    sections = [f"# --- {file.label} ---\n{file.body}" for file in files]
    bundle = "\n\n".join(["\n".join(external_imports), *sections]).strip() + "\n"
    validate_python_source(bundle, f"{source_path} (bundled)")
    return bundle


def extract_mblock(archive_path: Path) -> ExtractedApp:
    return extract_mblock_bytes(_read_bytes(archive_path))


def _inject_code(template: bytes, name: str, code: str) -> bytes:
    document = _parse_json_object(template, name)
    _python_codes(CYBERPI_LOCATORS[name](document), name)["python"] = code
    return json.dumps(document, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def build_mblock_entries(
    code: str, template_dir: Path = DEFAULT_TEMPLATE_DIR
) -> tuple[ArchiveEntry, ...]:
    entries = []
    for name in TEMPLATE_ENTRY_ORDER:
        payload = _read_bytes(template_dir / name)
        if name in CYBERPI_LOCATORS:
            payload = _inject_code(payload, name, code)
        entries.append(ArchiveEntry(name, payload))
    return tuple(entries)


def serialize_mblock(entries: tuple[ArchiveEntry, ...]) -> bytes:
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for entry in entries:
            info = zipfile.ZipInfo(entry.name, date_time=FIXED_ZIP_DATE_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.create_system = ZIP_CREATE_SYSTEM_DOS
            archive.writestr(info, entry.payload)
    return buffer.getvalue()


def write_bytes_atomic(path: Path, data: bytes) -> Path:
    temporary = path.parent / f".{path.name}.tmp"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with temporary.open("wb") as file:
                file.write(data)
                file.flush()
                os.fsync(file.fileno())
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
    except OSError as error:
        raise MblockError(f"cannot write {path}: {error.strerror}") from error
    return path


def unpack_mblock(archive_path: Path, output_source: Path) -> ExtractedApp:
    app = extract_mblock(archive_path)
    write_bytes_atomic(output_source, app.code.encode("utf-8"))
    return app


def pack_source(
    source_path: Path,
    output_archive: Path,
    template_dir: Path = DEFAULT_TEMPLATE_DIR,
    shared_dir: Path | None = None,
    *,
    include_user_shared: bool = True,
    data_dir: Path | None = None,
) -> Path:
    bundled = bundle_source(
        source_path, shared_dir, include_user_shared=include_user_shared, data_dir=data_dir
    )
    entries = build_mblock_entries(bundled, template_dir)
    return write_bytes_atomic(output_archive, serialize_mblock(entries))


def check_source(
    source_path: Path,
    template_dir: Path = DEFAULT_TEMPLATE_DIR,
    shared_dir: Path | None = None,
    *,
    include_user_shared: bool = True,
    data_dir: Path | None = None,
) -> None:
    code = bundle_source(
        source_path, shared_dir, include_user_shared=include_user_shared, data_dir=data_dir
    )
    archive = serialize_mblock(build_mblock_entries(code, template_dir))
    if extract_mblock_bytes(archive).code != code:
        raise MblockError(f"{source_path}: the code changed in the pack round trip")


def discover_apps(
    apps_dir: Path | None = None,
    *,
    include_user: bool = True,
    data_dir: Path | None = None,
) -> list[Path]:
    if apps_dir is not None:
        return sorted(apps_dir.glob("*/main.py"))
    by_slug: dict[str, Path] = {}
    if DEFAULT_APPS_DIR.is_dir():
        for path in sorted(DEFAULT_APPS_DIR.glob("*/main.py")):
            by_slug[path.parent.name] = path
    if include_user:
        local_apps = user_apps_dir(data_dir)
        if local_apps.is_dir():
            for path in sorted(local_apps.glob("*/main.py")):
                by_slug[path.parent.name] = path
    return [by_slug[slug] for slug in sorted(by_slug)]


def _source_path(
    apps_dir: Path | None,
    slug: str,
    *,
    include_user: bool = True,
    data_dir: Path | None = None,
) -> Path:
    clean = validate_slug(slug)
    if apps_dir is not None:
        return apps_dir / clean / "main.py"
    if include_user:
        local = user_apps_dir(data_dir) / clean / "main.py"
        if local.is_file():
            return local
    return DEFAULT_APPS_DIR / clean / "main.py"


def _select_sources(
    apps_dir: Path | None,
    slug: str | None,
    *,
    include_user: bool = True,
    data_dir: Path | None = None,
) -> list[Path]:
    if slug is not None:
        return [_source_path(apps_dir, slug, include_user=include_user, data_dir=data_dir)]
    sources = discover_apps(apps_dir, include_user=include_user, data_dir=data_dir)
    if not sources:
        target = apps_dir or DEFAULT_APPS_DIR
        raise MblockError(f"no app found in {target}")
    return sources


def migrate_local_data(
    *,
    apps_source: Path = DEFAULT_APPS_DIR,
    shared_source: Path = DEFAULT_SHARED_DIR,
    data_dir: Path | None = None,
    app_slugs: Sequence[str] = (),
    shared_modules: Sequence[str] | None = None,
    include_defaults: bool = False,
    remap_orphans: bool = True,
) -> dict[str, object]:
    """Idempotently copy personal apps/shared overrides into the user data directory
    and safely migrate any orphaned `app:<slug>` SQLite rows without overwriting user edits.
    """
    target_dir = data_dir or user_data_dir()
    target_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
    target_apps = user_apps_dir(target_dir)
    target_shared = user_shared_dir(target_dir)

    copied_apps: list[str] = []
    explicit_apps = bool(app_slugs)
    slugs = list(app_slugs) if explicit_apps else [p.parent.name for p in sorted(apps_source.glob("*/main.py"))]
    skip_starters = not explicit_apps and not include_defaults and apps_source.resolve() == DEFAULT_APPS_DIR.resolve()
    for slug in slugs:
        clean = validate_slug(slug)
        if skip_starters and clean in STARTER_APP_SLUGS:
            continue
        src = apps_source / clean / "main.py"
        dst = target_apps / clean / "main.py"
        if src.is_file() and not dst.exists():
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            copied_apps.append(clean)

    copied_shared: list[str] = []
    explicit_shared = shared_modules is not None
    modules = list(shared_modules) if explicit_shared else ["servos.py"]
    skip_default_servos = (
        not explicit_shared and not include_defaults and shared_source.resolve() == DEFAULT_SHARED_DIR.resolve()
    )
    for filename in modules:
        src = shared_source / filename
        dst = target_shared / filename
        if not src.is_file() or dst.exists():
            continue
        if skip_default_servos and filename == "servos.py":
            if DEFAULT_SERVOS_MARKER in src.read_text(encoding="utf-8", errors="ignore"):
                continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        copied_shared.append(filename)

    backup_path: str | None = None
    remapped: list[tuple[str, str]] = []
    db_path = target_dir / "library.sqlite3"
    if remap_orphans and db_path.is_file():
        available = {p.parent.name for p in discover_apps(include_user=True, data_dir=target_dir)}
        with sqlite3.connect(db_path) as db:
            db.row_factory = sqlite3.Row
            plan_apps = {
                row["program"][4:]
                for row in db.execute("SELECT program FROM plan WHERE program LIKE 'app:%'")
            }
            model_apps = {
                row["id"][4:]
                for row in db.execute("SELECT id FROM models WHERE id LIKE 'app:%'")
            }
            orphans = sorted((plan_apps | model_apps) - available)
            if orphans:
                backup_dir = target_dir / "backups"
                backup_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
                stamp = time.strftime("%Y%m%d-%H%M%S")
                backup = backup_dir / f"library-{stamp}.sqlite3"
                shutil.copy2(db_path, backup)
                backup_path = str(backup)
                now = round(time.time() * 1000)
                for slug in orphans:
                    old_id = f"app:{slug}"
                    model_row = db.execute("SELECT * FROM models WHERE id=?", (old_id,)).fetchone()
                    fallback_src = apps_source / slug / "main.py"
                    if not fallback_src.is_file():
                        continue
                    prog_id = f"migrated-{slug}"
                    if not db.execute("SELECT 1 FROM programs WHERE id=?", (prog_id,)).fetchone():
                        bundled = bundle_source(fallback_src, data_dir=target_dir)
                        base_name = model_row["name"] if model_row else app_display_name(slug)
                        existing_names = {
                            r["name"].casefold() for r in db.execute("SELECT name FROM programs")
                        }
                        name = base_name
                        suffix = 2
                        while name.casefold() in existing_names:
                            name = f"{base_name} ({suffix})"
                            suffix += 1
                        archived = int(model_row["archived"]) if model_row else 0
                        db.execute(
                            "INSERT INTO programs VALUES (?, ?, ?, 1, ?, ?)",
                            (prog_id, name, bundled, now, archived),
                        )
                    db.execute("UPDATE plan SET program=? WHERE program=?", (prog_id, old_id))
                    if model_row:
                        db.execute("DELETE FROM models WHERE id=?", (old_id,))
                    remapped.append((old_id, prog_id))

    return {
        "data_dir": str(target_dir),
        "copied_apps": copied_apps,
        "copied_shared": copied_shared,
        "backup": backup_path,
        "remapped": remapped,
    }


def _run_unpack(args: argparse.Namespace) -> None:
    if args.out:
        output = args.out
    elif args.apps_dir is not None:
        output = args.apps_dir / validate_slug(args.slug) / "main.py"
    else:
        output = user_apps_dir() / validate_slug(args.slug) / "main.py"
    app = unpack_mblock(args.archive, output)
    print(f"{output} (mBlock {app.mblock_version}, cyberpi {app.cyberpi_ext_version})")


def _run_pack(args: argparse.Namespace) -> None:
    if args.all == (args.slug is not None):
        raise MblockError("pack needs either an app slug or --all")
    if args.all and args.out:
        raise MblockError("--out works with one app slug, not with --all")
    include_user = not args.repo_only
    for source in _select_sources(args.apps_dir, args.slug, include_user=include_user):
        output = args.out or args.dist_dir / f"{source.parent.name}.mblock"
        print(
            pack_source(
                source,
                output,
                shared_dir=args.shared_dir,
                include_user_shared=include_user,
            )
        )


def _run_check(args: argparse.Namespace) -> None:
    include_user = not args.repo_only
    for source in _select_sources(args.apps_dir, args.slug, include_user=include_user):
        check_source(source, shared_dir=args.shared_dir, include_user_shared=include_user)
        print(f"OK {source}")


def _run_migrate(args: argparse.Namespace) -> None:
    result = migrate_local_data(
        apps_source=args.apps_dir or DEFAULT_APPS_DIR,
        shared_source=args.shared_dir or DEFAULT_SHARED_DIR,
        app_slugs=args.slug or (),
        shared_modules=args.shared_module,
        include_defaults=args.include_defaults,
    )
    print(json.dumps(result, indent=2))


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(required=True)

    unpack = commands.add_parser("unpack", help="write the Python code of an .mblock file")
    unpack.add_argument("archive", type=Path)
    unpack.add_argument("slug")
    unpack.add_argument("--out", type=Path, help="default: <user-data>/apps/<slug>/main.py")
    unpack.set_defaults(run=_run_unpack)

    pack = commands.add_parser("pack", help="build .mblock files")
    pack.add_argument("slug", nargs="?")
    pack.add_argument("--all", action="store_true", help="pack every discovered app")
    pack.add_argument("--out", type=Path, help="default: dist/<slug>.mblock")
    pack.add_argument("--dist-dir", type=Path, default=DEFAULT_DIST_DIR)
    pack.set_defaults(run=_run_pack)

    check = commands.add_parser("check", help="check syntax and the pack round trip")
    check.add_argument("slug", nargs="?", help="default: every discovered app")
    check.set_defaults(run=_run_check)

    migrate = commands.add_parser(
        "migrate", help="copy local apps and calibration into the user data directory"
    )
    migrate.add_argument("slug", nargs="*", help="specific app slugs to copy (default: all)")
    migrate.add_argument(
        "--shared-module",
        action="append",
        default=None,
        help="shared module filename to copy (default: non-starter servos.py)",
    )
    migrate.add_argument(
        "--include-defaults",
        action="store_true",
        help="also copy built-in starter apps and default servos.py",
    )
    migrate.set_defaults(run=_run_migrate)

    for command in (unpack, pack, check, migrate):
        command.add_argument("--apps-dir", type=Path, default=None)
    for command in (pack, check, migrate):
        command.add_argument("--shared-dir", type=Path, default=None)
    for command in (pack, check):
        command.add_argument(
            "--repo-only",
            action="store_true",
            help="ignore user data directory apps and shared overrides",
        )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        args.run(args)
    except MblockError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
