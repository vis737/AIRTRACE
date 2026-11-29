"""Flash a firmware project from any shell, including Git Bash on Windows.

``idf.py`` refuses to run while ``MSYSTEM`` is set, and Git Bash re-injects it into
every child process, so flashing from that shell is the one thing that always seems
to fail. This wrapper runs ``idf.py`` through the ESP-IDF python environment with
that variable removed and the toolchain on ``PATH``.

    python tasks.py flash-tx --port COM5
    python tasks.py flash-rx --port COM5 --monitor

On the Pi the same command works with ``--port /dev/ttyUSB0``; when ``idf.py`` is
already on ``PATH`` it is used directly.
"""

from __future__ import annotations

import argparse
import glob
import os
import shutil
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
PROJECTS = {"tx": PROJECT_ROOT / "firmware" / "tx", "rx": PROJECT_ROOT / "firmware" / "rx"}

IDF_CANDIDATES = (
    Path("C:/esp/esp-idf-v5.5.6"),
    Path.home() / "esp" / "esp-idf",
    Path("/opt/esp-idf"),
)

TOOL_GLOBS = (
    "xtensa-esp-elf*/xtensa-esp-elf/bin",
    "esp32ulp-elf*/esp32ulp-elf/bin",
    "cmake*/bin",
    "ninja*",
    "ccache*",
    "idf-exe*",
    "openocd-esp32*/openocd-esp32/bin",
)

#: Variables the MSYS runtime injects and ESP-IDF rejects.
MSYS_VARIABLES = ("MSYSTEM", "MSYS", "MINGW_PREFIX", "MSYSTEM_PREFIX", "MSYSTEM_CHOST")


def find_idf() -> Path:
    configured = os.environ.get("IDF_PATH")
    if configured and (Path(configured) / "tools" / "idf.py").is_file():
        return Path(configured)
    for candidate in IDF_CANDIDATES:
        if (candidate / "tools" / "idf.py").is_file():
            return candidate
    raise SystemExit(
        "ESP-IDF not found. Set IDF_PATH, or install it and pass --idf-path. "
        "See docs/SETUP.md section 3."
    )


def find_python_env(idf: Path) -> Path | None:
    configured = os.environ.get("IDF_PYTHON_ENV_PATH")
    if configured and Path(configured).is_dir():
        return Path(configured)
    tools_root = Path(os.environ.get("IDF_TOOLS_PATH", Path.home() / ".espressif"))
    found = sorted((tools_root / "python_env").glob("idf*_env"))
    if found:
        return found[-1]
    return None


def build_env(idf: Path, python_env: Path | None) -> dict[str, str]:
    env = dict(os.environ)
    for key in MSYS_VARIABLES:
        env.pop(key, None)

    tools_root = Path(os.environ.get("IDF_TOOLS_PATH", Path.home() / ".espressif")) / "tools"
    paths: list[str] = []
    for pattern in TOOL_GLOBS:
        paths.extend(sorted(glob.glob(str(tools_root / pattern))))
    rom_elfs = sorted(
        path for path in glob.glob(str(tools_root / "esp-rom-elfs" / "*")) if Path(path).is_dir()
    )
    if rom_elfs:
        env["ESP_ROM_ELF_DIR"] = rom_elfs[-1]
    if python_env is not None:
        paths.append(str(python_env / "Scripts"))
        paths.append(str(python_env / "bin"))
    paths.append(str(idf / "tools"))

    env["IDF_PATH"] = str(idf)
    if python_env is not None:
        env["IDF_PYTHON_ENV_PATH"] = str(python_env)
    env["PATH"] = os.pathsep.join(paths + [env.get("PATH", "")])
    return env


def idf_invocation(idf: Path, python_env: Path | None) -> list[str]:
    """Use idf.py from PATH when it exists, otherwise the IDF python env."""
    on_path = shutil.which("idf.py")
    if on_path:
        return [on_path]
    if python_env is not None:
        for name in ("python.exe", "python"):
            interpreter = python_env / "Scripts" / name
            if interpreter.is_file():
                return [str(interpreter), str(idf / "tools" / "idf.py")]
        interpreter = python_env / "bin" / "python"
        if interpreter.is_file():
            return [str(interpreter), str(idf / "tools" / "idf.py")]
    return [sys.executable, str(idf / "tools" / "idf.py")]


def validate_port(port: str) -> str:
    """Accept Windows (COM5) and POSIX (/dev/ttyUSB0) ports, reject nonsense."""
    port = port.strip()
    if not port:
        raise SystemExit("--port is required, e.g. --port COM5 or --port /dev/ttyUSB0")
    if port.upper().startswith("COM") and not port[3:].isdigit():
        raise SystemExit(f"{port!r} does not look like a Windows COM port")
    return port


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", required=True, choices=sorted(PROJECTS))
    parser.add_argument("--port", required=True, help="COM5 or /dev/ttyUSB0")
    parser.add_argument("--baud", type=int, default=None, help="flash baud rate")
    parser.add_argument(
        "--monitor", action="store_true", help="open the serial monitor after flashing"
    )
    parser.add_argument("--idf-path", type=Path, default=None)
    args = parser.parse_args(argv)

    port = validate_port(args.port)
    idf = args.idf_path or find_idf()
    python_env = find_python_env(idf)
    env = build_env(idf, python_env)

    command = [*idf_invocation(idf, python_env), "-p", port]
    if args.baud:
        command += ["-b", str(args.baud)]
    command.append("flash")
    if args.monitor:
        command.append("monitor")

    project = PROJECTS[args.target]
    print(f"$ {' '.join(command)}  (in {project})", flush=True)
    if args.target == "tx":
        print("Note the MAC printed at boot and write it on the tape label.", flush=True)
    return subprocess.run(command, cwd=project, env=env, check=False).returncode


if __name__ == "__main__":
    raise SystemExit(main())
