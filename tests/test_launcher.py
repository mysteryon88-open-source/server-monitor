"""Windows launcher probe, verified bootstrap and existing-cache regressions."""
import os
from pathlib import Path
import hashlib
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest


@unittest.skipUnless(os.name == "nt", "requires Windows PowerShell")
class LauncherPythonTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        environment = dict(os.environ, MONITOR_LAUNCHER_PATH=str(
            Path(__file__).resolve().parents[1] / "start.ps1"))
        script = r"""
$errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile(
    $env:MONITOR_LAUNCHER_PATH, [ref]$null, [ref]$errors)
if ($errors.Count) { throw 'Launcher parse failed' }
$function = $ast.Find({ param($node)
    $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and
    $node.Name -eq 'Test-Python'
}, $true)
Invoke-Expression $function.Extent.Text
function Invoke-QuietProcess {
    param([string] $Executable, [string] $Arguments)
    [Console]::Out.Write($Arguments)
    return $null
}
Test-Python 'unused.exe'
"""
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
            env=environment, capture_output=True, text=True, check=True, timeout=15)
        arguments = shlex.split(result.stdout)
        assert len(arguments) == 5 and arguments[:4] == ["-I", "-X", "utf8", "-c"]
        cls.probe = arguments[-1]

    def probe_version(self, minor, micro, release="final", major=3):
        # Preload real modules before simulating version_info for the probe.
        code = (
            "import sys, http.server, ssl, ctypes, json, webbrowser; "
            "from collections import namedtuple; "
            "Version=namedtuple('Version','major minor micro releaselevel serial'); "
            f"sys.version_info=Version({major},{minor},{micro},{release!r},0); "
            f"exec({self.probe!r})"
        )
        return subprocess.run([sys.executable, "-I", "-X", "utf8", "-c", code],
                              capture_output=True, text=True, timeout=10)

    def test_verified_runtime_move_retries_only_temporary_access_denial(self):
        launcher = Path(__file__).resolve().parents[1] / "start.ps1"
        script = r"""
$ErrorActionPreference = 'Stop'
$ast = [System.Management.Automation.Language.Parser]::ParseFile(
    $env:MONITOR_LAUNCHER_PATH, [ref]$null, [ref]$null)
$function = $ast.Find({ param($node)
    $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and
    $node.Name -eq 'Move-VerifiedRuntime'
}, $true)
Invoke-Expression $function.Extent.Text
$stage = Join-Path $PWD 'stage'
$target = Join-Path $PWD 'runtime'
$script:waits = 0
function Start-Sleep {
    param([int] $Milliseconds)
    $script:waits++
    if ($script:waits -gt 5 -or $Milliseconds -ne 100) { throw 'Unexpected retry' }
    if ($release) { $handle.Dispose() }
}
try { Move-VerifiedRuntime $stage $target; throw 'Missing source accepted' }
catch { if ($_.Exception.GetBaseException() -isnot [IO.DirectoryNotFoundException]) { throw } }
if ($waits) { throw 'Retried missing source' }
[IO.Directory]::CreateDirectory($stage) | Out-Null
$handle = [IO.File]::Open((Join-Path $stage 'held'), 'CreateNew', 'Write', 'None')
try {
    $release = $false
    try { Move-VerifiedRuntime $stage $target; throw 'Persistent denial ignored' }
    catch { if ($_.Exception.GetBaseException().HResult -ne 0x80070005) { throw } }
    if ($waits -ne 5 -or (Test-Path $target)) { throw 'Invalid retry limit' }
    $script:waits = 0
    $release = $true
    Move-VerifiedRuntime $stage $target
    if ($waits -ne 1 -or (Test-Path $stage)) { throw 'Expected one retry' }
} finally { $handle.Dispose() }
[IO.Directory]::CreateDirectory($stage) | Out-Null
$script:waits = 0
try { Move-VerifiedRuntime $stage $target; throw 'Collision ignored' }
catch { if ($_.Exception.GetBaseException() -isnot [IO.IOException]) { throw } }
if ($waits -or !(Test-Path (Join-Path $target 'held'))) { throw 'Destination changed' }
"""
        with tempfile.TemporaryDirectory() as folder:
            result = subprocess.run(
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                env=dict(os.environ, MONITOR_LAUNCHER_PATH=str(launcher)), cwd=folder,
                capture_output=True, text=True, timeout=15)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_security_release_boundaries(self):
        for minor, floor in ((11, 18), (12, 16), (13, 18), (14, 10), (15, 2)):
            for patch, accepted in ((floor - 1, False), (floor, True), (floor + 1, True)):
                with self.subTest(minor=minor, patch=patch):
                    result = self.probe_version(minor, patch)
                    self.assertEqual(result.returncode, 0 if accepted else 1, result.stderr)
                    if accepted:
                        self.assertTrue(Path(result.stdout.strip()).is_file())

    def test_unfixed_unknown_branches_and_prereleases_use_local_runtime(self):
        for major, minor, patch, release in (
                (3, 14, 8, "final"), (3, 10, 99, "final"), (3, 16, 0, "final"),
                (4, 11, 99, "final"), (3, 14, 10, "candidate")):
            with self.subTest(major=major, minor=minor, release=release):
                self.assertEqual(self.probe_version(minor, patch, release, major).returncode, 1)


@unittest.skipUnless(os.name == "nt", "requires native Windows embedded Python")
class LauncherRuntimeTests(unittest.TestCase):
    def test_fresh_bootstrap_and_legacy_cache_import_app_in_non_ascii_path(self):
        project = Path(__file__).resolve().parents[1]
        archive = project / ".runtime/python-3.14.10-embed-amd64.zip"
        if not archive.is_file():
            self.skipTest("verified amd64 embedded archive not cached; no network downloads in tests")
        expected = "90905e64a840557d8c1bc4f5b74db3d7ee85e3ffb217611cac1c7813acea4159"
        self.assertEqual(hashlib.sha256(archive.read_bytes()).hexdigest(), expected)
        scratch = project.parent / ".tmp/launcher-native-tests"
        scratch.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="Monitor \u043f\u0443\u0442\u044c ! ", dir=scratch) as folder:
            fixture = Path(folder)
            for name in ("start.ps1", "server.py", ".env.example"):
                shutil.copyfile(project / name, fixture / name)
            for name in ("monitor", "static"):
                shutil.copytree(project / name, fixture / name,
                                ignore=shutil.ignore_patterns("__pycache__"))
            cache = fixture / ".runtime"
            cache.mkdir()
            shutil.copyfile(archive, cache / archive.name)
            runtime = cache / "python-3.14.10-amd64"
            environment = dict(os.environ, PATH=str(Path(os.environ["SystemRoot"]) / "System32"),
                               PSModulePath=str(Path(os.environ["SystemRoot"]) /
                                                "System32/WindowsPowerShell/v1.0/Modules"),
                               PROCESSOR_ARCHITECTURE="AMD64", PROCESSOR_ARCHITEW6432="AMD64",
                               TEMP=str(fixture), TMP=str(fixture), TMPDIR=str(fixture))
            powershell = shutil.which("powershell.exe")

            def launch(expected_code=0):
                process = subprocess.Popen(
                    [powershell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                     str(fixture / "start.ps1"), "--demo", "--check"],
                    cwd=fixture, env=environment, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    text=True, encoding="utf-8", errors="replace")
                try:
                    output, _ = process.communicate(timeout=30)
                except BaseException:
                    subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                                   capture_output=True, check=False)
                    process.wait()
                    raise
                self.assertEqual(process.returncode, expected_code, output)
                if expected_code == 0:
                    self.assertIn("Local setup OK. No SSH connection was made.", output)
                    self.assertIn("Python: 3.14.10", output)

            def check_import():
                result = subprocess.run(
                    [str(runtime / "python.exe"), "-I", "-c",
                     "import monitor,sys; assert 'site' not in sys.modules; print(monitor.__file__)"],
                    cwd=fixture, env=environment, capture_output=True, text=True,
                    encoding="utf-8", errors="replace", timeout=10)
                self.assertEqual(result.returncode, 0, result.stderr)

            launch()
            paths = runtime / "python314._pth"
            self.assertEqual(paths.read_text().splitlines(), ["python314.zip", ".", "../../"])
            check_import()
            # Once installed, both the legacy repair and relaunch must be offline.
            (cache / archive.name).unlink()
            for ending in ("\n", "\r\n"):
                with self.subTest(legacy_ending=repr(ending)):
                    paths.write_bytes(ending.join(("python314.zip", ".", "../..", "")).encode())
                    launch()
                    self.assertEqual(paths.read_bytes(),
                                     ending.join(("python314.zip", ".", "../../", "")).encode())
                    check_import()
            custom = b"python314.zip\n.\n../../\n# custom preserved\n"
            paths.write_bytes(custom)
            launch()
            self.assertEqual(paths.read_bytes(), custom)
            check_import()
            legacy = b"python314.zip\n.\n../..\n"
            paths.write_bytes(legacy)
            (runtime / ".verified-sha256").write_text("0" * 64)
            launch(expected_code=1)
            self.assertEqual(paths.read_bytes(), legacy)
