import os
from pathlib import Path
from shlex import quote
import shutil
import stat
import subprocess
import unittest
import uuid


REPO = Path(__file__).resolve().parents[2]
PUBLISH_SCRIPT = REPO / ".github" / "scripts" / "publish-data.sh"
SILVER = "datalake/silver/partidas.parquet"
EXPORT = "dashboard/public/data/json/partidas_resumo.json"


def remove_readonly(function, path, error):
    if not isinstance(error, PermissionError):
        raise error
    os.chmod(path, stat.S_IWRITE)
    function(path)


@unittest.skipUnless(shutil.which("git") and shutil.which("bash"), "Requer Git e Bash (Git Bash no Windows)")
class PublishDataTest(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(__file__).parent / ".tmp" / uuid.uuid4().hex
        self.root.mkdir()
        self.addCleanup(shutil.rmtree, self.root, onexc=remove_readonly)
        self.env = {
            **os.environ,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_ALLOW_PROTOCOL": "file",
        }
        self.remote = self.root / "remote.git"
        self.source = self.root / "source"
        self.publisher = self.root / "publisher"
        self.git(self.root, "init", "--bare", "--initial-branch=main", str(self.remote))
        self.git(self.root, "init", "--initial-branch=main", str(self.source))
        self.put(self.source, SILVER, b"PAR1\0initial fixture")
        self.put(self.source, EXPORT, b"[]")
        self.put(self.source, "README.md", b"baseline\n")
        self.git(self.source, "add", ".")
        self.git(self.source, "commit", "-m", "base")
        self.git(self.source, "remote", "add", "origin", str(self.remote))
        self.git(self.source, "push", "origin", "HEAD:refs/heads/main")
        self.base = self.git(self.source, "rev-parse", "HEAD")
        self.git(self.root, "clone", str(self.remote), str(self.publisher))
        self.patch = self.root / "data.patch"

    @staticmethod
    def put(directory: Path, name: str, content: bytes) -> None:
        file = directory / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(content)

    def git(self, cwd: Path, *args: str) -> str:
        result = subprocess.run([
            "git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
            "-c", "core.autocrlf=false", *args,
        ], cwd=cwd, env=self.env, capture_output=True, timeout=20)
        if result.returncode != 0:
            raise AssertionError(result.stderr.decode("utf-8", errors="replace"))
        return result.stdout.decode("utf-8").strip()

    def package(self, *, extra_file: bool = False) -> None:
        self.put(self.source, SILVER, b"PAR1\0updated fixture")
        self.put(self.source, EXPORT, b'[{"partida_id":1}]')
        self.git(self.source, "add", "--", SILVER, EXPORT)
        if extra_file:
            self.put(self.source, "README.md", b"unexpected change\n")
            self.git(self.source, "add", "--", "README.md")
        self.git(self.source, "diff", "--cached", "--binary", "--full-index", f"--output={self.patch}")

    def publish(self):
        return subprocess.run(
            ["bash", PUBLISH_SCRIPT.as_posix(), self.base, self.patch.as_posix()],
            cwd=self.publisher, env=self.env, capture_output=True, timeout=30,
            encoding="utf-8", errors="replace",
        )

    def test_validated_data_advances_main_with_one_commit(self):
        self.package()
        result = self.publish()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.git(self.remote, "rev-parse", "main^"), self.base)
        self.assertEqual(self.git(self.remote, "show", f"main:{EXPORT}"), '[{"partida_id":1}]')
        self.assertEqual((self.publisher / SILVER).read_bytes(), b"PAR1\0updated fixture")
        self.assertEqual(
            set(self.git(self.remote, "diff", "--name-only", self.base, "main").splitlines()),
            {SILVER, EXPORT},
        )

    def test_different_main_discards_patch_instead_of_merging(self):
        self.package()
        self.put(self.source, SILVER, b"PAR1\0newer published fixture")
        self.git(self.source, "add", "--", SILVER)
        self.git(self.source, "commit", "-m", "concurrent update")
        self.git(self.source, "push", "origin", "HEAD:refs/heads/main")
        newer = self.git(self.remote, "rev-parse", "main")
        result = self.publish()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("A main avançou", result.stderr)
        self.assertEqual(self.git(self.remote, "rev-parse", "main"), newer)
        self.assertEqual(self.git(self.publisher, "rev-parse", "HEAD"), self.base)
        self.assertEqual(self.git(self.publisher, "status", "--porcelain"), "")

    def test_patch_with_out_of_scope_file_never_reaches_main(self):
        self.package(extra_file=True)
        result = self.publish()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("fora do escopo", result.stderr)
        self.assertEqual(self.git(self.remote, "rev-parse", "main"), self.base)
        self.assertEqual(self.git(self.publisher, "rev-parse", "HEAD"), self.base)
        self.assertEqual(self.git(self.publisher, "status", "--porcelain"), "")

    def test_push_is_rejected_if_main_advances_after_the_fetch(self):
        self.package()
        self.git(self.source, "commit", "-m", "competing update")
        newer = self.git(self.source, "rev-parse", "HEAD")
        # The hook runs after git push has resolved the destination, so the
        # competing commit reaches the remote after the publisher's fetch.
        hook = self.publisher / ".git/hooks/pre-push"
        hook.write_bytes((
            "#!/bin/sh\n"
            "unset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE\n"
            f"git -C {quote(self.source.as_posix())} push origin HEAD:refs/heads/main\n"
        ).encode("utf-8"))
        hook.chmod(0o755)
        result = self.publish()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("O push foi recusado", result.stderr)
        self.assertEqual(self.git(self.remote, "rev-parse", "main"), newer)
        self.assertNotEqual(self.git(self.publisher, "rev-parse", "HEAD"), newer)
