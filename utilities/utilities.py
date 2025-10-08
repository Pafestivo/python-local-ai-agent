import os
import re
import winreg
from pathlib import Path
from typing import Iterable, Iterator, List, Optional, Tuple

_TOKEN_SPLIT = re.compile(r"[^A-Za-z0-9]+")


def tokenize(s: str) -> List[str]:
    return [t for t in _TOKEN_SPLIT.split(s.lower()) if t]


def _has_all_tokens(hay: str, tokens: List[str]) -> bool:
    h = hay.lower()
    return all(t in h for t in tokens)


def _score_path(p: Path, tokens: List[str]) -> int:
    """
    Simple heuristics:
    +5 each token match in filename, +2 each in any parent folder name.
    -len(parts) to prefer shorter paths.
    """
    name = p.stem.lower()
    parents = [q.name.lower() for q in p.parents]
    score = 0
    for t in tokens:
        if t in name:
            score += 5
        score += 2 * sum(1 for par in parents if t in par)
    score -= len(p.parts)
    # boost for .lnk (usually curated) and for being under Start Menu
    if p.suffix.lower() == ".lnk":
        score += 3
        if any(seg.lower() == "programs" for seg in p.parts):
            score += 2
    return score


def _walk_limited(root: Path, max_depth: int = 3) -> Iterator[Path]:
    """
    Bounded walk to avoid crawling entire drives. Yields files.
    """
    root = Path(root)
    if not root.exists():
        return
    root_depth = len(root.parts)
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        depth = len(Path(dirpath).parts) - root_depth
        if depth >= max_depth:
            dirnames[:] = []
        for fn in filenames:
            yield Path(dirpath) / fn


def _clean_display_icon(val: str) -> Optional[str]:
    # Handles '"C:\Path\app.exe",0' and quotes
    v = val.strip().strip('"').strip("'")
    if "," in v:
        left, right = v.split(",", 1)
        v = left.strip()
    return v if v else None


def registry_app_paths() -> Iterator[Tuple[str, str]]:
    """
    HKLM/HKCU App Paths: map app.exe -> full path.
    Yields (display_name, exe_path).
    """
    roots = [
        (
            winreg.HKEY_LOCAL_MACHINE,
            r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths",
        ),
        (
            winreg.HKEY_CURRENT_USER,
            r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths",
        ),
    ]
    for hive, subkey in roots:
        try:
            with winreg.OpenKey(hive, subkey) as k:
                idx = 0
                while True:
                    try:
                        name = winreg.EnumKey(k, idx)
                        idx += 1
                    except OSError:
                        break
                    try:
                        with winreg.OpenKey(k, name) as sk:
                            exe_path, _ = winreg.QueryValueEx(sk, None)  # default value
                            if exe_path:
                                yield (name, exe_path)
                    except OSError:
                        continue
        except OSError:
            continue


def registry_uninstall() -> Iterator[Tuple[str, str]]:
    """
    Uninstall keys -> (DisplayName, DisplayIcon or InstallLocation\*.exe best-guess)
    """
    keys = [
        (
            winreg.HKEY_LOCAL_MACHINE,
            r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall",
        ),
        (
            winreg.HKEY_LOCAL_MACHINE,
            r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall",
        ),
        (
            winreg.HKEY_CURRENT_USER,
            r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall",
        ),
    ]
    for hive, subkey in keys:
        try:
            with winreg.OpenKey(hive, subkey) as k:
                i = 0
                while True:
                    try:
                        name = winreg.EnumKey(k, i)
                        i += 1
                    except OSError:
                        break
                    try:
                        with winreg.OpenKey(k, name) as sk:
                            disp_name, disp_icon, inst_loc = None, None, None
                            try:
                                disp_name, _ = winreg.QueryValueEx(sk, "DisplayName")
                            except OSError:
                                pass
                            try:
                                disp_icon, _ = winreg.QueryValueEx(sk, "DisplayIcon")
                            except OSError:
                                pass
                            try:
                                inst_loc, _ = winreg.QueryValueEx(sk, "InstallLocation")
                            except OSError:
                                pass

                            candidate = None
                            if disp_icon:
                                candidate = _clean_display_icon(disp_icon)
                            if not candidate and inst_loc:
                                # pick the first .exe in install folder
                                p = Path(inst_loc)
                                if p.exists():
                                    for f in p.glob("*.exe"):
                                        candidate = str(f)
                                        break
                            if disp_name and candidate:
                                yield (disp_name, candidate)
                    except OSError:
                        continue
        except OSError:
            continue


def env_path_dirs() -> List[Path]:
    out = []
    for d in os.environ.get("PATH", "").split(os.pathsep):
        if d:
            try:
                out.append(Path(d))
            except Exception:
                pass
    return out


def rank_and_dedupe(paths: Iterable[Path], tokens: List[str]) -> List[str]:
    seen = set()
    ranked = []
    for p in paths:
        try:
            s = str(p.resolve() if p.exists() else p)
        except Exception:
            s = str(p)
        key = s.lower()
        if key in seen:
            continue
        seen.add(key)
        ranked.append((_score_path(Path(s), tokens), s))
    ranked.sort(reverse=True, key=lambda x: x[0])
    return [s for _, s in ranked]


def filter_token_matches(paths: Iterable[Path], tokens: List[str]) -> List[Path]:
    out = []
    for p in paths:
        name = p.stem.lower()
        # also include immediate parent folder name in matching
        parent = p.parent.name.lower() if p.parent else ""
        hay = f"{name} {parent}"
        if _has_all_tokens(hay, tokens):
            out.append(p)
    return out
