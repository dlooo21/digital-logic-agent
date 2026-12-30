#!/usr/bin/env python3
"""Audit public desktop release bundles (Windows & macOS) to block private configs, runtime data, and bundled GPL/unknown binaries."""

from __future__ import annotations

import argparse
import fnmatch
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

BANNED_DIR_NAMES = frozenset({
    "iverilog",
    "outputs",
    "data",
    "sessions",
    ".git",
    "__pycache__",
})

BANNED_FILE_PATTERNS = (
    "desktop_config.json",
    "desktop_config.json.*",
    "settings.json",
    "settings.json.*",
    ".env",
    ".env.*",
    ".strata_lease.json",
    "*.lnk",
    "*.log",
    "*.last_good",
    "iverilog",
    "iverilog.*",
    "iverilog-*",
    "vvp",
    "vvp.*",
    "ivl",
    "ivl.*",
    "ivlpp",
    "ivlpp.*",
    "libreadline*",
    "libtermcap*",
    "libbz2*",
    "libgcc_s_seh*",
    "libstdc++*",
    "libwinpthread*",
    "libgcc_*",
)

# Exact allowlist for Windows PyInstaller bundle binaries under _internal/
ALLOWED_WIN_PYD_EXACT = frozenset({
    "_internal/_asyncio.pyd",
    "_internal/_bz2.pyd",
    "_internal/_ctypes.pyd",
    "_internal/_decimal.pyd",
    "_internal/_elementtree.pyd",
    "_internal/_hashlib.pyd",
    "_internal/_lzma.pyd",
    "_internal/_multiprocessing.pyd",
    "_internal/_overlapped.pyd",
    "_internal/_queue.pyd",
    "_internal/_socket.pyd",
    "_internal/_ssl.pyd",
    "_internal/_uuid.pyd",
    "_internal/_wmi.pyd",
    "_internal/pyexpat.pyd",
    "_internal/select.pyd",
    "_internal/unicodedata.pyd",
})

ALLOWED_WIN_PYD_PATTERNS = (
    "_internal/_cffi_backend.cp3*-win_amd64.pyd",
)

ALLOWED_WIN_DLL_EXACT = frozenset({
    "_internal/clr_loader/ffi/dlls/amd64/ClrLoader.dll",
    "_internal/clr_loader/ffi/dlls/x86/ClrLoader.dll",
    # Windows CPython distributions ship either spelling for OpenSSL 3.
    "_internal/libcrypto-3.dll",
    "_internal/libcrypto-3-x64.dll",
    "_internal/libffi-8.dll",
    "_internal/libssl-3.dll",
    "_internal/libssl-3-x64.dll",
    "_internal/python3.dll",
    "_internal/python312.dll",
    "_internal/pythonnet/runtime/Python.Runtime.dll",
    "_internal/ucrtbase.dll",
    "_internal/VCRUNTIME140.dll",
    "_internal/VCRUNTIME140_1.dll",
    "_internal/webview/lib/Microsoft.Web.WebView2.Core.dll",
    "_internal/webview/lib/Microsoft.Web.WebView2.WinForms.dll",
    "_internal/webview/lib/WebBrowserInterop.x64.dll",
    "_internal/webview/lib/WebBrowserInterop.x86.dll",
    "_internal/webview/lib/runtimes/win-arm64/native/WebView2Loader.dll",
    "_internal/webview/lib/runtimes/win-x64/native/WebView2Loader.dll",
    "_internal/webview/lib/runtimes/win-x86/native/WebView2Loader.dll",
})

ALLOWED_WIN_DLL_PATTERNS = (
    "_internal/api-ms-win-core-*.dll",
    "_internal/api-ms-win-crt-*.dll",
)

_ALLOWED_WIN_PYD_EXACT_LOW = frozenset(p.lower() for p in ALLOWED_WIN_PYD_EXACT)
_ALLOWED_WIN_DLL_EXACT_LOW = frozenset(p.lower() for p in ALLOWED_WIN_DLL_EXACT)

_MACHO_ELF_MAGICS = (
    b"\xfe\xed\xfa\xce",
    b"\xfe\xed\xfa\xcf",
    b"\xce\xfa\xed\xfe",
    b"\xcf\xfa\xed\xfe",
    b"\xca\xfe\xba\xbe",
    b"\xbe\xba\xfe\xca",
    b"\x7fELF",
)


def _strip_macos_app_prefix(norm: str) -> str:
    parts = [p for p in norm.split("/") if p]
    if parts and parts[0].lower() == "digitallogicagent.app":
        return "/".join(parts[1:])
    return norm


def _is_native_magic(head: bytes) -> str:
    if not head:
        return ""
    if any(head.startswith(m) for m in _MACHO_ELF_MAGICS):
        return "mach-o/elf"
    if head.startswith(b"MZ"):
        return "pe"
    return ""


def _check_rel_path(
    rel_posix: str,
    platform_name: str,
    is_dir: bool = False,
    head_bytes: bytes | None = None,
) -> list[str]:
    violations: list[str] = []
    norm = rel_posix.replace("\\", "/").lstrip("/")
    if not norm:
        return violations
    parts = [p for p in norm.split("/") if p]
    parts_low = [p.lower() for p in parts]

    # Check every nested directory component for banned directories.
    # Allow ONLY _internal/pythonnet/runtime/ (required by pythonnet/pywebview on Windows).
    dir_parts = parts_low if is_dir else parts_low[:-1]
    for idx, dp in enumerate(dir_parts):
        if dp in BANNED_DIR_NAMES:
            violations.append(f"banned directory component '{dp}' in '{norm}'")
            break
        if dp == "runtime":
            is_pythonnet_rt = (
                platform_name == "windows"
                and idx == 2
                and dir_parts[0] == "_internal"
                and dir_parts[1] == "pythonnet"
            )
            if not is_pythonnet_rt:
                violations.append(f"banned directory component 'runtime' in '{norm}'")
                break

    if is_dir:
        return violations

    norm_low = norm.lower()
    fname = parts_low[-1]
    for pat in BANNED_FILE_PATTERNS:
        if fnmatch.fnmatch(fname, pat):
            violations.append(f"banned file '{norm}' (matched '{pat}')")
            break

    if platform_name == "windows":
        if fname.endswith(".exe"):
            if norm_low != "digitallogicagent.exe":
                violations.append(f"unexpected Windows executable '{norm}'")
        elif fname.endswith(".pyd"):
            if norm_low not in _ALLOWED_WIN_PYD_EXACT_LOW and not any(
                fnmatch.fnmatch(norm_low, pat.lower()) for pat in ALLOWED_WIN_PYD_PATTERNS
            ):
                violations.append(f"unexpected Windows extension module '{norm}'")
        elif fname.endswith(".dll"):
            if norm_low not in _ALLOWED_WIN_DLL_EXACT_LOW and not any(
                fnmatch.fnmatch(norm_low, pat.lower()) for pat in ALLOWED_WIN_DLL_PATTERNS
            ):
                violations.append(f"unexpected Windows DLL '{norm}'")
        elif fname.endswith((".so", ".dylib")):
            violations.append(f"unexpected foreign shared library '{norm}' in Windows bundle")
    elif platform_name == "macos":
        inner = _strip_macos_app_prefix(norm)
        inner_low = inner.lower()
        in_allowed_fw = inner_low.startswith("contents/frameworks/")
        is_main_exe = inner_low == "contents/macos/digitallogicagent"
        if fname.endswith((".exe", ".dll", ".pyd")):
            violations.append(f"unexpected Windows binary '{norm}' in macOS bundle")
        elif fname.endswith((".dylib", ".so")):
            if not in_allowed_fw:
                violations.append(f"unexpected macOS shared library outside Contents/Frameworks: '{norm}'")
        elif head_bytes is not None:
            magic_kind = _is_native_magic(head_bytes)
            if magic_kind and not (is_main_exe or in_allowed_fw):
                violations.append(f"unexpected macOS native binary ({magic_kind}) outside allowed paths: '{norm}'")
    return violations


def audit_directory(root: Path, platform_name: str) -> list[str]:
    violations: list[str] = []
    if not root.exists():
        return [f"directory not found: {root}"]
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root).as_posix()
        head = None
        # PyInstaller provides relative aliases for the two CPython OpenSSL libraries.
        # The backing files are audited separately in the same app's Frameworks.
        if (platform_name == "macos" and p.is_symlink()
                and _strip_macos_app_prefix(rel) in (
                    "Contents/Resources/libcrypto.3.dylib", "Contents/Resources/libssl.3.dylib")):
            target = p.parent.parent / "Frameworks" / p.name
            if (p.readlink() == Path("..", "Frameworks", p.name) and target.is_file()
                    and not target.is_symlink() and not target.parent.is_symlink()
                    and target.resolve().is_relative_to(root.resolve())):
                continue
        if platform_name == "macos" and p.is_file() and not p.is_symlink():
            try:
                with p.open("rb") as fh:
                    head = fh.read(8)
            except OSError:
                head = b""
        violations.extend(_check_rel_path(rel, platform_name, is_dir=p.is_dir(), head_bytes=head))
    return violations


def audit_zip(zip_path: Path, platform_name: str) -> list[str]:
    violations: list[str] = []
    if not zip_path.exists():
        return [f"zip not found: {zip_path}"]
    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in zf.infolist():
            head = None
            if platform_name == "macos" and not info.is_dir():
                try:
                    with zf.open(info, "r") as fh:
                        head = fh.read(8)
                except Exception:
                    head = b""
            violations.extend(_check_rel_path(info.filename, platform_name, is_dir=info.is_dir(), head_bytes=head))
    return violations


def audit_dmg(dmg_path: Path, platform_name: str = "macos") -> list[str]:
    if not dmg_path.exists():
        return [f"dmg not found: {dmg_path}"]
    if shutil.which("hdiutil") is None:
        return ["hdiutil is required to audit .dmg images (available on macOS)"]
    mount_dir = Path(tempfile.mkdtemp(prefix="dla_dmg_audit_"))
    attached = False
    try:
        proc = subprocess.run(
            ["hdiutil", "attach", "-readonly", "-nobrowse", "-mountpoint", str(mount_dir), str(dmg_path)],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            return [f"hdiutil attach failed ({proc.returncode}): {proc.stderr.strip() or proc.stdout.strip()}"]
        attached = True
        return audit_directory(mount_dir, platform_name)
    finally:
        if attached:
            subprocess.run(["hdiutil", "detach", str(mount_dir), "-force"], capture_output=True, check=False)
        shutil.rmtree(mount_dir, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Audit DigitalLogicAgent release bundle")
    parser.add_argument("--platform", choices=("windows", "macos"), required=True)
    parser.add_argument("--dir", type=Path, help="Built app directory to inspect")
    parser.add_argument("--zip", type=Path, help="Release zip archive to inspect")
    parser.add_argument("--dmg", type=Path, help="macOS DMG image to inspect")
    args = parser.parse_args(argv)

    if not args.dir and not args.zip and not args.dmg:
        parser.error("Provide at least one of --dir, --zip, or --dmg")

    violations: list[str] = []
    if args.dir:
        violations.extend(audit_directory(args.dir, args.platform))
    if args.zip:
        violations.extend(audit_zip(args.zip, args.platform))
    if args.dmg:
        violations.extend(audit_dmg(args.dmg, args.platform))

    if violations:
        print(f"[FAIL] Release bundle audit found {len(violations)} violation(s):", file=sys.stderr)
        for v in violations[:50]:
            print(f"  - {v}", file=sys.stderr)
        return 1
    print(f"[OK] Release bundle audit clean ({args.platform})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
